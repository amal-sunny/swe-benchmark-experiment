"""Pure, auditable plans. No Mini imports, command execution, or live adapter.

Every command below is DATA for a future trusted driver. It must provision a
fresh environment, verify the base and patch before inference, and classify
source paths. Offline native artifacts cannot establish those runtime facts.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import PurePosixPath
from collections.abc import Sequence

from .common import (ADDITIONAL_QUERY_LIMIT, EXPERIMENTS, REVIEW_QUERY_LIMIT, RESTORATION_NOTICE,
                     ROOT, baseline, digest, read_json, reject_secret_config, require)

RUNTIME_VERIFICATION = (
    "fresh environment and clean worktree/index, including untracked files",
    "git HEAD equals the safe prepared base_commit before applying A",
    "git apply --check succeeds before applying nonempty A; empty A needs no apply",
    "applied worktree is exactly base plus immutable A",
    "no historical commands, scratch files, processes, or terminal observations restored",
)


def restoration_plan(base_commit: str, patch: str, *, patch_path: str = "/research/A.patch") -> dict:
    require(isinstance(base_commit, str) and baseline.SHA.fullmatch(base_commit), "invalid pinned base commit")
    require(isinstance(patch, str), "A patch must be a string, including legitimate empty patch")
    require(isinstance(patch_path, str) and PurePosixPath(patch_path).is_absolute(), "patch path must be absolute")
    git = ["git", "-C", "/testbed"]
    commands = [
        {"argv": git + ["rev-parse", "HEAD"], "require_stdout_stripped": base_commit, "require_returncode": 0},
        {"argv": git + ["status", "--porcelain=v1", "--untracked-files=all"],
         "require_stdout": "", "require_returncode": 0},
    ]
    if patch:
        commands.extend([
            {"argv": git + ["apply", "--check", "--", patch_path], "require_returncode": 0},
            {"argv": git + ["apply", "--", patch_path], "require_returncode": 0},
        ])
    return {
        "mode": "plan_only", "requires_fresh_environment": True,
        "base_commit": base_commit, "patch_sha256": digest(patch.encode("utf-8")),
        "verify_mounted_patch_sha256_before_commands": True,
        "empty_patch": patch == "", "commands": commands,
        "on_any_failed_precondition": "stop; retain A; no inference or automatic retry",
        "runtime_verified": False, "runtime_verification_needed": list(RUNTIME_VERIFICATION),
    }


def source_diff_plan(source_paths: Sequence[str], new_source_paths: Sequence[str] = (), *,
                     base_commit: str) -> dict:
    """Explicit source manifest, including new files without modifying the index.

    This lexical guard is NOT a semantic source classifier. A future trusted
    driver must reject test/reproduction/helper/config/binary paths even if their
    names evade this guard, and verify new-vs-tracked status before diffing.
    Compare against the fixed base, never the mutable index or a changed HEAD.
    """
    require(isinstance(base_commit, str) and baseline.SHA.fullmatch(base_commit), "invalid pinned base commit")
    paths, new_paths = tuple(source_paths), tuple(new_source_paths)
    require(not isinstance(source_paths, str) and not isinstance(new_source_paths, str), "paths need sequences")
    require(paths or new_paths, "explicit source file selection is required")
    require(len(set(paths + new_paths)) == len(paths + new_paths), "duplicate source paths")
    forbidden = {"test", "tests", "testing", "helpers", "helper", "tools", "repro", "reproduction",
                 ".git", "__pycache__", "node_modules"}
    for path in paths + new_paths:
        require(isinstance(path, str) and path and "\x00" not in path, "invalid source path")
        parsed = PurePosixPath(path)
        parts = tuple(part.lower() for part in parsed.parts)
        name = parsed.name.lower()
        require(not parsed.is_absolute() and ".." not in parts and not path.startswith("-")
                and "\\" not in path and not any(part in forbidden for part in parts), "non-source path forbidden")
        require(not name.startswith(("test_", "repro", "helper", "conftest"))
                and not name.endswith(("_test.py", ".pyc", ".so", ".png", ".jpg"))
                and name not in {"pyproject.toml", "setup.cfg", "setup.py", "tox.ini", "pytest.ini"},
                "test/reproduction/helper/config/binary path forbidden")
    git = ["git", "--literal-pathspecs", "-C", "/testbed", "diff", "--no-ext-diff", "--no-textconv"]
    commands = ([{"argv": git + [base_commit, "--", *paths], "acceptable_returncodes": [0]}] if paths else [])
    commands.extend({"argv": git + ["--no-index", "--", "/dev/null", path], "acceptable_returncodes": [1]}
                    for path in new_paths)
    return {"commands": commands, "base_commit": base_commit,
            "source_paths": list(paths), "new_source_paths": list(new_paths),
            "trusted_source_classification_required": True, "runtime_verified": False}


def _phase_config(config: dict) -> dict:
    result = deepcopy(config)
    reject_secret_config(result["model"])
    reject_secret_config(result["environment"].get("env", {}))
    require(result["environment"].get("cwd") == "/testbed"
            and result["environment"].get("forward_env") == [], "unsafe restoration environment")
    # The bounded loop binds the absolute native step_limit to historical calls
    # plus the approved additional allowance. Never reuse the old output path.
    result["agent"].update(step_limit=0, cost_limit=0, wall_time_limit_seconds=0, output_path=None)
    return result


def _candidate_capture(base_commit: str) -> dict:
    return {
        "base_commit": base_commit,
        "tracked_discovery_argv": ["git", "-C", "/testbed", "diff", "--name-only", "--no-ext-diff",
                                   base_commit, "--"],
        "untracked_discovery_argv": ["git", "-C", "/testbed", "ls-files", "--others", "--exclude-standard"],
        "policy": "explicit trusted source manifest; include new source files, exclude tests/reproductions/helpers",
        "implementation_boundary": "source_diff_plan requires future trusted source classification",
    }


def _pair_header(seed: dict, experiment: str) -> dict:
    return {
        "schema": 1, "mode": "prepare_only", "experiment": experiment, "seed_id": seed.get("seed_id"),
        "instance_id": seed["instance_id"], "live_driver_implemented": False,
        "eligible": seed["eligible"], "runtime_verified": False,
        "unchanged_baseline_reference": {"artifact": "A.patch" if seed["eligible"] else None,
                                         "additional_logical_queries": 0,
                                         "description": "frozen Submitted A, not the continuation control",
                                         "available": seed["eligible"]},
        "semantic_runtime_evidence_verifier_implemented": False,
        "repair_context_handoff": "unresolved live integration decision; injected driver must declare it",
    }


def build_pair_plan(seed: dict, native_config: dict | None = None) -> dict:
    """Build matched plans using the seed's frozen experiment (legacy: review-repair)."""
    experiment = seed.get("experiment", "review-repair")
    require(type(experiment) is str and experiment in EXPERIMENTS,
            "unsupported experiment for seeds; full-solve budget awareness uses baseline.py run --budget-aware")
    defaults = read_json(ROOT / "arms.json")
    require(defaults["additional_logical_queries_per_arm"] == ADDITIONAL_QUERY_LIMIT
            and defaults["treatment_review_subcap"] == REVIEW_QUERY_LIMIT
            and defaults["agent_cost_limit"] == defaults["agent_wall_time_limit_seconds"] == 0,
            "frozen research arm defaults differ")
    plan = _pair_header(seed, experiment)
    if not seed["eligible"]:
        plan.update(arms={}, new_calls_scheduled=0, fallback_reason=seed["fallback_reason"])
        return plan
    require(isinstance(native_config, dict), "eligible plan needs validated native configuration")
    shared = {
        "config": _phase_config(native_config), "A_sha256": seed["hashes"]["A.patch"],
        "public_checks_artifact": "public-checks.json", "public_checks_origin": "operator_declared",
        "additional_logical_query_ceiling": ADDITIONAL_QUERY_LIMIT,
        "restoration": restoration_plan(seed["task"]["base_commit"], seed["a_patch"]),
        "restoration_notice": RESTORATION_NOTICE,
        "native_step_limit_binding": "phase_start_n_calls + approved additional allowance",
        "phase_output_path": None, "requires_new_phase_output_path": True,
        "candidate_capture": _candidate_capture(seed["task"]["base_commit"]),
    }
    control, treatment = deepcopy(shared), deepcopy(shared)
    control.update(intervention="intentional post-submission continuation, not unchanged Mini",
                   history_artifact="working-history.json", context="normalized_full_A_plus_restoration_notice",
                   promotion_requires=["operator public checks"])
    treatment.update(context="fresh_public_task_and_A_source_only", history_artifact="review-history.json",
                     review_query_subcap=REVIEW_QUERY_LIMIT, review_inside_total_ceiling=True,
                     repair_gate="trusted public contract + immutable reproduction + same assertion failure twice on restored A",
                     promotion_requires=["operator public checks", "unchanged frozen reproduction"],
                     repair_context_handoff=plan["repair_context_handoff"])
    plan.update(arms={"control": control, "treatment": treatment}, new_calls_scheduled=0,
                runtime_verification_needed=list(RUNTIME_VERIFICATION), hashes=deepcopy(seed["hashes"]))
    return plan
