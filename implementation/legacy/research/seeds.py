"""Freeze exact safe prepared tasks and eligible native Submitted A artifacts.

``prepare_seed`` performs filesystem/JSON preparation only. Unsupported seeds
produce ineligible rows, never a replacement A or a model call. Invalid operator
inputs (prepared cohort, checks, destination) fail before creating a bundle.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .common import (BASE, EXPERIMENTS, RESTORATION_NOTICE, ResearchError, baseline, digest, fingerprint,
                     json_bytes, outside_prepared, parse_json, public_checks, read_json,
                     read_regular, reject_hidden_fields, reject_secret_config, require, runtime_path)
from .history import normalize_history, validate_initial_task
from .metrics import trajectory_metrics
from .native_adapter import RUNTIME_VERIFICATION, build_pair_plan

MODEL_TYPES = frozenset({"minisweagent.models.litellm_model.LitellmModel", "free_tier_model.FreeTierModel"})
AGENT_TYPES = frozenset({"minisweagent.agents.default.DefaultAgent",
                         "minisweagent.run.benchmarks.utils.common.ProgressTrackingAgent"})
ENVIRONMENT_TYPE = "minisweagent.environments.docker.DockerEnvironment"


def _safe_task(instance_id: str, prepared: Path) -> tuple[dict, dict, dict]:
    cohort = read_json(BASE / "cohort.json")
    expected = baseline.validate_cohort(cohort)
    require(instance_id in expected, "instance must belong to the exact pinned Lite cohort")
    manifest = baseline.validate_prepared(prepared, cohort)
    shard = next(s for s in baseline.SHARDS if instance_id in cohort["shards"][s])
    rows = [parse_json(line) for line in (prepared / shard / "test.jsonl").read_bytes().splitlines()]
    task = next(row for row in rows if row["instance_id"] == instance_id)
    return task, manifest, cohort


def _prediction(predictions: object, instance_id: str) -> dict:
    require(isinstance(predictions, dict) and instance_id in predictions, "missing native prediction")
    reject_hidden_fields(predictions)
    fields = {"instance_id", "model_name_or_path", "model_patch"}
    for iid, row in predictions.items():
        require(isinstance(row, dict) and set(row) == fields and row["instance_id"] == iid,
                "preds.json must be a native prediction map, not an export/evaluation bundle")
        require(isinstance(row["model_patch"], str) and isinstance(row["model_name_or_path"], str)
                and row["model_name_or_path"], "native prediction patch/model must be strings")
    return predictions[instance_id]


def _validate_config(config: object, prediction: dict, task: dict) -> dict:
    require(isinstance(config, dict) and set(config) == {
        "agent", "model", "environment", "agent_type", "model_type", "environment_type"
    }, "unsupported native config layout")
    require(config["agent_type"] in AGENT_TYPES and config["model_type"] in MODEL_TYPES
            and config["environment_type"] == ENVIRONMENT_TYPE, "unsupported native agent/model/environment identity")
    require(all(isinstance(config[k], dict) for k in ("agent", "model", "environment")),
            "native configuration sections must be mappings")
    reject_secret_config(config["model"])
    require(config["model"].get("model_name") == prediction["model_name_or_path"],
            "trajectory model differs from prediction model")
    env = config["environment"]
    reject_secret_config(env.get("env", {}))
    image = ("docker.io/swebench/sweb.eval.x86_64."
             + task["instance_id"].replace("__", "_1776_") + ":latest").lower()
    require(env.get("cwd") == "/testbed" and env.get("forward_env") == [],
            "native Docker cwd/forward_env differs from safe settings")
    require(env.get("image") == image, "native Docker image does not match safe task identity")
    if "base_commit" in env:
        require(env["base_commit"] == task["base_commit"], "declared environment base differs from pinned base")
    return config


def validate_native_seed(trajectory: object, prediction: dict, task: dict) -> dict:
    """Validate static consistency only; does NOT prove HEAD or applicability."""
    _prediction({task["instance_id"]: prediction}, task["instance_id"])
    require(isinstance(trajectory, dict) and set(trajectory) == {
        "trajectory_format", "instance_id", "info", "messages"
    }, "expected native trajectory, not grader/export metadata")
    reject_hidden_fields(trajectory)
    require(trajectory["trajectory_format"] == "mini-swe-agent-1.1"
            and trajectory["instance_id"] == task["instance_id"], "native trajectory format/instance mismatch")
    info = trajectory["info"]
    require(isinstance(info, dict) and set(info) <= {
        "mini_version", "config", "model_stats", "exit_status", "submission"
    }, "unsupported native trajectory info")
    require(info.get("mini_version") == "2.4.6", "only pinned Mini 2.4.6 seeds are supported")
    require(info.get("exit_status") == "Submitted" and isinstance(info.get("submission"), str),
            "seed did not natively submit")
    require(info["submission"] == prediction["model_patch"], "prediction and native submission differ")
    _validate_config(info.get("config"), prediction, task)
    normalized = normalize_history(trajectory, prediction["model_patch"])
    task_verification = validate_initial_task(trajectory, task)
    accounting = trajectory_metrics(trajectory)
    calls = accounting["logical_model_queries"]
    require(calls is None or calls >= accounting["provider_responses_recorded"],
            "native logical calls are smaller than saved responses")
    return {"normalized": normalized, "task_verification": task_verification, "prefix_accounting": accounting}


def _source_payloads(source: Path, instance_id: str) -> tuple[dict[str, bytes], dict]:
    payloads: dict[str, bytes] = {}
    paths = {"preds.json": source / "preds.json",
             "original.traj.json": source / instance_id / f"{instance_id}.traj.json"}
    for name, path in paths.items():
        require(not path.parent.is_symlink(), "native artifact parent must not be a symlink")
        payloads[name] = read_regular(path)
    return payloads, {name: digest(raw) for name, raw in payloads.items()}


def _eligible_payloads(task: dict, checks: tuple, raw: dict[str, bytes], seed: dict) -> tuple[dict, dict]:
    prediction = _prediction(parse_json(raw["preds.json"]), task["instance_id"])
    trajectory = parse_json(raw["original.traj.json"])
    checked = validate_native_seed(trajectory, prediction, task)
    normalized = checked["normalized"]
    history = normalized.pop("messages")
    working = history + [{"role": "user", "content": RESTORATION_NOTICE}]
    # Fresh review sees the task and A source, never A's reasoning/tool history.
    review = deepcopy(history[:2]) + [{"role": "user", "content": (
        RESTORATION_NOTICE + "\n\nReview frozen A against a cited unambiguous public contract. "
        "Abstain if uncertain. A model claim cannot authorize repair. Propose an immutable "
        "reproduction for trusted replay, not a confirmed=true verdict.\n\nFrozen A source patch:\n"
        + prediction["model_patch"]
    )}]
    payloads = {"A.patch": prediction["model_patch"].encode("utf-8"),
                "original.traj.json": raw["original.traj.json"],
                "working-history.json": json_bytes(working), "review-history.json": json_bytes(review),
                "prediction.json": json_bytes(prediction)}
    seed.update(eligible=True, fallback_reason=None, a_patch=prediction["model_patch"],
                model_name=prediction["model_name_or_path"], native_agent_type=trajectory["info"]["config"]["agent_type"],
                native_model_type=trajectory["info"]["config"]["model_type"],
                native_config_sha256=fingerprint(trajectory["info"]["config"]),
                history_normalization=normalized, task_verification=checked["task_verification"],
                prefix_accounting=checked["prefix_accounting"])
    return payloads, trajectory["info"]["config"]


def _best_effort_readonly(path: Path, mode: int) -> None:
    """Hashes enforce integrity; Windows-backed WSL mounts may reject chmod."""
    try:
        path.chmod(mode)
    except OSError:
        pass


def _write_bundle(destination: Path, payloads: dict[str, bytes], seed: dict, config: dict | None) -> dict:
    seed["hashes"] = {name: digest(data) for name, data in payloads.items()}
    seed["seed_id"] = fingerprint({"instance_id": seed["instance_id"], "hashes": seed["hashes"],
                                    "source_hashes": seed["source_hashes"], "eligible": seed["eligible"]})
    payloads["seed.json"] = json_bytes(seed)
    payloads["eligibility.json"] = json_bytes({
        "schema": 1, "instance_id": seed["instance_id"], "eligible": seed["eligible"],
        "fallback_reason": seed["fallback_reason"], "automatic_rerun": False, "new_calls_scheduled": 0,
    })
    payloads["pair-plan.json"] = json_bytes(build_pair_plan(seed, config))
    manifest = {"schema": 1, "seed_id": seed["seed_id"], "instance_id": seed["instance_id"],
                "eligible": seed["eligible"], "runtime_verified": False,
                "permission_hardening": "best_effort; integrity is hash-validated",
                "artifacts": {name: {"sha256": digest(data), "bytes": len(data)} for name, data in payloads.items()}}
    payloads["manifest.json"] = json_bytes(manifest)
    destination.mkdir(parents=True, exist_ok=False)
    for name, data in payloads.items():
        baseline.write_new(destination / name, data)
        _best_effort_readonly(destination / name, 0o444)
    _best_effort_readonly(destination, 0o555)
    return {"output": str(destination), "eligible": seed["eligible"], "seed_id": seed["seed_id"],
            "fallback_reason": seed["fallback_reason"], "mode": "prepare_only", "new_calls_scheduled": 0}


def prepare_seed(seed_run: str | Path, instance_id: str, public_checks_path: str | Path,
                 output: str | Path, prepared_dir: str | Path = ".runtime/prepared", *,
                 experiment: str = "review-repair") -> dict:
    """Create a new read-only research bundle; never overwrite or execute.

    Relative run/prepared/output paths resolve against the baseline directory.
    Relative public-check paths also resolve there. Bad native seeds are recorded
    without copying potentially secret-bearing or hidden-metadata raw content.
    """
    require(type(experiment) is str and experiment in EXPERIMENTS,
            "unsupported experiment for seeds; full-solve budget awareness uses baseline.py run --budget-aware")
    prepared, source, destination = map(runtime_path, (prepared_dir, seed_run, output))
    outside_prepared(destination, prepared)
    outside_prepared(source, prepared)
    require(not destination.exists(), "output already exists; no overwrite or implicit resume")
    require(not destination.is_relative_to(source) and not source.is_relative_to(destination),
            "source run and research bundle must be disjoint")
    task, prepared_manifest, cohort = _safe_task(instance_id, prepared)
    check_path = Path(public_checks_path)
    if not check_path.is_absolute():
        check_path = BASE / check_path
    checks = public_checks(parse_json(read_regular(check_path)), instance_id)
    payloads = {"task.json": json_bytes(task), "public-checks.json": json_bytes({instance_id: checks})}
    seed = {"schema": 1, "experiment": experiment, "instance_id": instance_id, "task": task, "eligible": False,
            "fallback_reason": "unsupported_or_inconsistent_native_seed", "source_run": str(source),
            "source_hashes": {}, "prepared_manifest_sha256": fingerprint(prepared_manifest),
            "cohort_sha256": fingerprint(cohort), "public_checks_origin": "operator_declared",
            "runtime_verified": False, "runtime_verification_needed": list(RUNTIME_VERIFICATION),
            "historical_container_HEAD": "unknown; not recorded by native trajectory",
            "historical_scratch_state": "not recoverable from native artifacts"}
    config = None
    try:
        raw, seed["source_hashes"] = _source_payloads(source, instance_id)
        eligible_payloads, config = _eligible_payloads(task, checks, raw, seed)
        payloads.update(eligible_payloads)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, UnicodeError) as error:
        seed.update(eligible=False, fallback_reason="unsupported_or_inconsistent_native_seed")
        seed["ineligibility_detail"] = (str(error) if isinstance(error, (ResearchError, baseline.BaselineError))
                                        else type(error).__name__)
    return _write_bundle(destination, payloads, seed, config)


def _read_bundle(bundle: Path) -> tuple[dict, dict[str, bytes]]:
    manifest = parse_json(read_regular(bundle / "manifest.json"))
    require(isinstance(manifest, dict) and manifest.get("schema") == 1
            and type(manifest.get("eligible")) is bool, "invalid research manifest")
    names = {"task.json", "public-checks.json", "seed.json", "eligibility.json", "pair-plan.json"}
    frozen_names = {"task.json", "public-checks.json"}
    if manifest["eligible"]:
        extra = {"A.patch", "original.traj.json", "working-history.json", "review-history.json", "prediction.json"}
        names.update(extra)
        frozen_names.update(extra)
    require(isinstance(manifest.get("artifacts"), dict) and set(manifest["artifacts"]) == names
            and {p.name for p in bundle.iterdir()} == names | {"manifest.json"}, "unexpected bundle artifacts")
    payloads = {name: read_regular(bundle / name) for name in names}
    for name, raw in payloads.items():
        require(manifest["artifacts"][name] == {"sha256": digest(raw), "bytes": len(raw)}, "bundle artifact hash mismatch")
    seed = parse_json(payloads["seed.json"])
    require(isinstance(seed, dict), "invalid research seed mapping")
    experiment = seed.get("experiment", "review-repair")
    plan = parse_json(payloads["pair-plan.json"])
    require(type(experiment) is str and experiment in EXPERIMENTS and isinstance(plan, dict)
            and plan.get("experiment", "review-repair") == experiment,
            "bundle experiment mismatch or obsolete post-A budget-awareness bundle; "
            "full-solve budget awareness uses baseline.py run --budget-aware")
    arms = plan.get("arms", {})
    require(isinstance(arms, dict) and "budget_notice_policy" not in plan and all(
        isinstance(arm, dict) and "budget_aware" not in arm for arm in arms.values()
    ), "invalid or obsolete post-A budget arms; full-solve budget awareness uses baseline.py run --budget-aware")
    require(seed["eligible"] is manifest["eligible"] and seed["seed_id"] == manifest["seed_id"]
            and seed["instance_id"] == manifest["instance_id"], "bundle seed identity mismatch")
    require(seed["hashes"] == {name: digest(payloads[name]) for name in frozen_names}, "frozen seed hashes differ")
    expected_id = fingerprint({"instance_id": seed["instance_id"], "hashes": seed["hashes"],
                               "source_hashes": seed["source_hashes"], "eligible": seed["eligible"]})
    require(seed["seed_id"] == expected_id, "seed identity hash mismatch")
    return seed, payloads


def load_seed_context(bundle: str | Path, prepared_dir: str | Path = ".runtime/prepared"):
    """Revalidate a frozen bundle and return contracts.SeedContext for an injected driver.

    This is still offline preparation, NOT permission to run a live experiment.
    Exact prepared inputs are rechecked; no source run, grader or evaluator files
    are consulted. All advertised artifacts are hash-checked before use.
    """
    from .contracts import SeedContext
    directory, prepared = runtime_path(bundle), runtime_path(prepared_dir)
    outside_prepared(directory, prepared)
    seed, payloads = _read_bundle(directory)
    task, manifest, cohort = _safe_task(seed["instance_id"], prepared)
    require(seed["task"] == task == parse_json(payloads["task.json"])
            and seed["prepared_manifest_sha256"] == fingerprint(manifest)
            and seed["cohort_sha256"] == fingerprint(cohort), "bundle differs from exact safe prepared inputs")
    checks = public_checks(parse_json(payloads["public-checks.json"]), seed["instance_id"])
    config_json = b"{}"
    if seed["eligible"]:
        prediction = parse_json(payloads["prediction.json"])
        raw = {"preds.json": json_bytes({seed["instance_id"]: prediction}),
               "original.traj.json": payloads["original.traj.json"]}
        expected, config = _eligible_payloads(task, checks, raw, deepcopy(seed))
        require(all(payloads[name] == data for name, data in expected.items()), "bundle history/A normalization changed")
        config_json = json_bytes(build_pair_plan(seed, config)["arms"]["control"]["config"])
    return SeedContext(
        seed_id=seed["seed_id"], instance_id=seed["instance_id"], base_commit=task["base_commit"],
        a_patch=payloads["A.patch"].decode("utf-8") if seed["eligible"] else None,
        task_text=task["problem_statement"], public_checks=checks,
        working_history_json=payloads.get("working-history.json", b"[]"),
        review_history_json=payloads.get("review-history.json", b"[]"),
        native_phase_config_json=config_json, eligible=seed["eligible"],
        experiment=seed.get("experiment", "review-repair"),
    )
