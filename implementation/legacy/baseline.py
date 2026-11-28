#!/usr/bin/env python3
"""Pinned ten-task SWE-bench Lite orchestration; only run --execute starts Mini."""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

BASE = Path(__file__).resolve().parent
SAFE_FIELDS = ("instance_id", "repo", "base_commit", "version", "problem_statement")
SHARDS = tuple("abcde")
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")
KNOWN_KWARGS = {"drop_params": True, "num_retries": 0, "timeout": 300}
SECRET = re.compile(r"api.?key|authorization|headers?|secret|password|credential|access.?token|bearer", re.I)


class BaselineError(ValueError):
    """Fail closed on an invalid or ambiguous experiment input."""


def require(condition, message):
    if not condition:
        raise BaselineError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON object key")
        result[key] = value
    return result


def parse_json(text):
    return json.loads(text, object_pairs_hook=unique_object)


def read_json(path):
    return parse_json(Path(path).read_text(encoding="utf-8"))


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(value):
    return digest(json_bytes(value))


def write_new(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def runtime_path(value):
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = BASE / candidate
    require(not any(p.is_symlink() for p in (candidate, *candidate.parents)),
            "runtime paths must not traverse symlinks")
    path = candidate.resolve()
    require(any(path.is_relative_to(BASE / name) and path != BASE / name
                for name in (".runtime", "runs")),
            "generated paths must be inside this folder's .runtime/ or runs/")
    return path


def load_inputs():
    cohort = read_json(BASE / "cohort.json")
    profile = read_json(BASE / "profile.json")
    validate_cohort(cohort)
    return cohort, profile


def validate_cohort(cohort):
    dataset = cohort["dataset"]
    require(dataset["name"] == "SWE-bench/SWE-bench_Lite" and dataset["split"] == "test",
            "expected the canonical Lite test dataset")
    require(bool(SHA.fullmatch(dataset["revision"])), "dataset revision must be a full commit")
    instances = cohort["instances"]
    require(len(instances) == 10, "cohort must contain exactly ten instances")
    expected = {}
    for row in instances:
        iid = row["instance_id"]
        require(isinstance(iid, str) and bool(re.fullmatch(r"[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+-\d+", iid)),
                "unsafe instance ID")
        require(iid not in expected, "duplicate cohort instance ID")
        require(bool(re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", row["repo"])), "invalid repository")
        require(bool(SHA.fullmatch(row["base_commit"])), "invalid base commit")
        expected[iid] = row
    shards = cohort["shards"]
    require(set(shards) == set(SHARDS) and all(len(shards[s]) == 2 for s in SHARDS),
            "expected five two-task shards a..e")
    ids = [iid for shard in SHARDS for iid in shards[shard]]
    require(len(set(ids)) == 10 and set(ids) == set(expected), "shards must partition the exact cohort")
    return expected


def prepare_rows(rows, cohort):
    """Select the exact pinned cohort and discard every non-allowlisted column."""
    expected = validate_cohort(cohort)
    selected = {}
    for row in rows:
        iid = row.get("instance_id")
        if iid not in expected:
            continue  # The canonical dataset contains the rest of Lite as well.
        require(iid not in selected, "duplicate selected dataset instance")
        require(all(isinstance(row.get(key), str) and row[key] for key in SAFE_FIELDS),
                "selected rows need five nonempty string fields")
        require(all(row[key] == expected[iid][key] for key in ("repo", "base_commit")),
                f"repository/base commit mismatch for {iid}")
        selected[iid] = {key: row[key] for key in SAFE_FIELDS}
    require(set(selected) == set(expected), "dataset is missing one or more of the ten pinned instances")
    return {s: [selected[iid] for iid in cohort["shards"][s]] for s in SHARDS}


def jsonl_bytes(rows):
    return b"".join((json.dumps(row, sort_keys=True, allow_nan=False) + "\n").encode() for row in rows)


def write_prepared(shards, cohort, destination):
    require(not destination.exists(), "prepared directory already exists; never overwrite it")
    # Finish validation before creating any solver input.
    checked = prepare_rows([row for s in SHARDS for row in shards[s]], cohort)
    require(checked == shards, "shards differ from the exact cohort order")
    payloads = {s: jsonl_bytes(shards[s]) for s in SHARDS}
    manifest = {
        "schema": 1, "cohort_sha256": fingerprint(cohort),
        "dataset": {key: cohort["dataset"][key] for key in ("name", "revision", "split")},
        "safe_fields": list(SAFE_FIELDS),
        "shards": {s: {"datafile": "test.jsonl", "instance_ids": cohort["shards"][s],
                       "sha256": digest(payloads[s])} for s in SHARDS},
    }
    destination.mkdir(parents=True, exist_ok=False)
    for shard in SHARDS:
        directory = destination / shard
        directory.mkdir()
        write_new(directory / "test.jsonl", payloads[shard])
        (directory / "test.jsonl").chmod(0o444)
        directory.chmod(0o555)
    write_new(destination / "manifest.json", json_bytes(manifest))
    (destination / "manifest.json").chmod(0o444)
    destination.chmod(0o555)
    return manifest


def validate_prepared(destination, cohort):
    require(not destination.is_symlink() and destination.is_dir(), "missing real prepared directory")
    require({p.name for p in destination.iterdir()} == {*SHARDS, "manifest.json"},
            "unexpected file/directory in prepared dataset root")
    manifest_file = destination / "manifest.json"
    require(not manifest_file.is_symlink(), "manifest must not be a symlink")
    manifest = read_json(manifest_file)
    require(manifest.get("schema") == 1 and manifest.get("cohort_sha256") == fingerprint(cohort),
            "prepared cohort manifest mismatch")
    require(manifest.get("dataset") == {k: cohort["dataset"][k] for k in ("name", "revision", "split")}
            and manifest.get("safe_fields") == list(SAFE_FIELDS)
            and set(manifest.get("shards", {})) == set(SHARDS), "prepared provenance mismatch")
    rows_by_shard = {}
    for shard in SHARDS:
        directory = destination / shard
        require(not directory.is_symlink() and directory.is_dir(), "shards must be real directories")
        require({p.name for p in directory.iterdir()} == {"test.jsonl"},
                "shard must contain only test.jsonl; extra task/data files are forbidden")
        datafile = directory / "test.jsonl"
        require(not datafile.is_symlink() and datafile.is_file(), "datafile must be a regular file")
        data = datafile.read_bytes()
        require(manifest["shards"][shard] == {
            "datafile": "test.jsonl", "instance_ids": cohort["shards"][shard], "sha256": digest(data)
        }, "shard manifest/hash mismatch")
        rows = [parse_json(line) for line in data.decode("utf-8").splitlines()]
        require(all(isinstance(row, dict) and set(row) == set(SAFE_FIELDS) for row in rows),
                "non-safe or missing dataset columns")
        rows_by_shard[shard] = rows
    checked = prepare_rows([r for s in SHARDS for r in rows_by_shard[s]], cohort)
    require(checked == rows_by_shard, "prepared rows do not match the shard manifest")
    return manifest


@contextmanager
def local_environment(overrides):
    """Temporary nonsecret import/cache settings, never shell/global configuration."""
    previous = {key: os.environ.get(key) for key in overrides}
    try:
        os.environ.update(overrides)
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def cache_environment():
    root = runtime_path(".runtime/cache")
    return {"HF_HOME": str(root / "huggingface"), "HF_HUB_CACHE": str(root / "huggingface/hub"),
            "HF_DATASETS_CACHE": str(root / "huggingface/datasets"),
            "HF_TOKEN_PATH": str(root / "unused-token"), "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1", "XDG_CACHE_HOME": str(root)}


def mini_environment():
    directory = runtime_path(".runtime/mini-config")
    require(not (directory / ".env").exists() and not (directory / ".env").is_symlink(),
            "local Mini config must not contain a .env file")
    return {"MSWEA_GLOBAL_CONFIG_DIR": str(directory), "MSWEA_SILENT_STARTUP": "1",
            "PYTHON_DOTENV_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def command_prepare(args):
    require(args.download, "prepare requires --download: explicit external dataset download consent")
    cohort, _ = load_inputs()
    destination = runtime_path(args.prepared_dir)
    require(not destination.exists(), "prepared directory already exists")
    with local_environment(cache_environment()):
        from datasets import load_dataset  # Optional, external prepare only.

        dataset = load_dataset(cohort["dataset"]["name"], revision=cohort["dataset"]["revision"],
                               split=cohort["dataset"]["split"],
                               cache_dir=str(runtime_path(".runtime/cache/huggingface/datasets")))
        manifest = write_prepared(prepare_rows(dataset, cohort), cohort, destination)
    print(json.dumps({"prepared_dir": str(destination), "manifest": manifest}, indent=2))
    return 0


def deep_merge(target, updates):
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)
    return target


def refuse_secrets(value):
    if isinstance(value, dict):
        for key, child in value.items():
            require(isinstance(key, str) and not SECRET.search(key), "secret-like model configuration is forbidden")
            refuse_secrets(child)
    elif isinstance(value, list):
        for child in value:
            refuse_secrets(child)
    elif isinstance(value, str):
        require(not SECRET.search(value) and not value.startswith(("AIza", "sk-")),
                "secret-like model configuration is forbidden")


def merge_config(template, profile):
    """Deep-copy the native template, including its existing model_kwargs mapping."""
    require(isinstance(template, dict), "native template must be a mapping")
    for section in ("agent", "environment", "model"):
        require(isinstance(template.get(section), dict) and isinstance(profile.get(section), dict),
                "agent/environment/model must be mappings")
    kwargs = profile["model"].get("model_kwargs")
    require(isinstance(kwargs, dict) and kwargs == KNOWN_KWARGS
            and kwargs["drop_params"] is True and type(kwargs["num_retries"]) is int,
            "profile must use only proven drop_params=true, num_retries=0, timeout=300 overrides")
    require(isinstance(template["model"].get("model_kwargs", {}), dict), "native model_kwargs must be a mapping")
    require(profile["model"].get("cost_tracking") == "ignore_errors", "preserve cost_tracking=ignore_errors")
    refuse_secrets(profile["model"])
    result = copy.deepcopy(template)
    for section in ("agent", "environment", "model"):
        deep_merge(result[section], profile[section])
        for key, value in template[section].items():
            if key.endswith("_template"):
                require(result[section][key] == value, "native prompts/observation templates must be preserved")
    native_env = template["environment"].get("env", {})
    if "BASH_ENV" in native_env:
        require(result["environment"].get("env", {}).get("BASH_ENV") == native_env["BASH_ENV"],
                "native environment BASH_ENV must be preserved")
    require(result["environment"].get("forward_env") == [], "do not forward host secrets into solver containers")
    refuse_secrets(result["model"])
    return result


def native_template(profile):
    # Redirect Mini's import-time dotenv/config behavior before importing it. No key access.
    with local_environment(mini_environment()):
        import yaml  # Optional dependencies are needed only for configure.
        from minisweagent import __version__
        from minisweagent.config import builtin_config_dir

        dist = importlib.metadata.distribution("mini-swe-agent")
        direct_url = parse_json(dist.read_text("direct_url.json") or "{}")
        installed_commit = direct_url.get("vcs_info", {}).get("commit_id")
        require(__version__ == dist.version == profile["mini"]["version"], "installed Mini version differs from profile")
        require(installed_commit == profile["mini"]["commit"], "install the exact Mini source commit with bootstrap.sh")
        source = builtin_config_dir / "benchmarks" / "swebench.yaml"
        raw = source.read_bytes()
        template = yaml.safe_load(raw)
        observed = {dist.metadata["Name"]: dist.version for dist in importlib.metadata.distributions()}
        return template, {"version": __version__, "commit": installed_commit,
                          "template_path": str(source), "template_sha256": digest(raw)}, observed


def config_sidecars(path):
    return path.with_suffix(".provenance.json"), path.with_suffix(".dependencies.json")


def command_configure(args):
    _, profile = load_inputs()
    output = runtime_path(args.output)
    require(output.suffix == ".yaml", "Mini expects a .yaml configuration path")
    provenance_path, dependencies_path = config_sidecars(output)
    require(not any(p.exists() for p in (output, provenance_path, dependencies_path)),
            "configuration outputs already exist; never overwrite")
    template, mini, dependencies = native_template(profile)
    config = merge_config(template, profile)
    # JSON is valid YAML. Planning can validate it with stdlib alone, without importing Mini.
    payload = json_bytes(config)
    dependency_payload = json_bytes(dependencies)
    write_new(output, payload)
    write_new(dependencies_path, dependency_payload)
    write_new(provenance_path, json_bytes({
        "schema": 1, "mini": mini, "profile_sha256": fingerprint(profile),
        "config_sha256": digest(payload), "dependencies_sha256": digest(dependency_payload),
    }))
    print(json.dumps({"config": str(output), "provenance": str(provenance_path),
                      "observed_dependencies": str(dependencies_path), "mini": mini}, indent=2))
    return 0


def validate_config(path, profile):
    provenance_path, dependencies_path = config_sidecars(path)
    provenance = read_json(provenance_path)
    require(provenance.get("schema") == 1 and provenance.get("profile_sha256") == fingerprint(profile),
            "configuration profile provenance mismatch")
    require(provenance["mini"]["version"] == profile["mini"]["version"]
            and provenance["mini"]["commit"] == profile["mini"]["commit"], "Mini provenance mismatch")
    payload = path.read_bytes()
    require(digest(payload) == provenance["config_sha256"]
            and digest(dependencies_path.read_bytes()) == provenance["dependencies_sha256"],
            "configuration/dependency hash mismatch")
    config = parse_json(payload.decode("utf-8"))
    require(merge_config(config, profile) == config, "complete config does not contain profile settings")
    require(config["environment"].get("env", {}).get("BASH_ENV") == "/root/.bashrc",
            "missing native BASH_ENV")
    require(all(config[section].get(key) for section, key in (
        ("agent", "system_template"), ("agent", "instance_template"),
        ("model", "observation_template"), ("model", "format_error_template"))),
        "incomplete benchmark templates")
    return provenance


def positive_step_limit(value):
    """CLI integer parsing; programmatic callers are checked without coercion."""
    if type(value) not in (str, int):
        raise argparse.ArgumentTypeError("step limit must be a positive integer")
    try:
        parsed = int(value)
    except (ValueError, TypeError, OverflowError):
        raise argparse.ArgumentTypeError("step limit must be a positive integer") from None
    if parsed <= 0:
        raise argparse.ArgumentTypeError("step limit must be a positive integer")
    return parsed


def budget_config_helper():
    """Load the opt-in, stdlib-only config helper from this trusted directory."""
    spec = importlib.util.spec_from_file_location("_baseline_budget_config", BASE / "baseline_budget.py")
    require(spec is not None and spec.loader is not None, "cannot load budget config helper")
    module = importlib.util.module_from_spec(spec)
    # exec_module may emit __pycache__; pure build_plan must never write even
    # when its caller did not start Python with -B.
    exec(compile((BASE / "baseline_budget.py").read_bytes(), spec.origin, "exec"), module.__dict__)
    return module


def aware_command(plan, config):
    """Wrap only the aware arm; the unaware arm retains native Mini's entrypoint."""
    limit = read_json(config)["agent"].get("step_limit") if "effective_config" not in plan else (
        plan["effective_config"]["config"]["agent"]["step_limit"])
    require(type(limit) is int and limit > 0,
            "budget awareness requires a finite positive integer agent.step_limit; use --step-limit N on BOTH arms")
    hashes = {name: digest((BASE / name).read_bytes()) for name in (
        "budget_awareness.py", "budget_aware_swebench.py")}
    plan["budget_awareness"] = {
        "enabled": True, "query_limit": limit, "unit": "logical_model_queries",
        "includes_current_query": True, "emitted_units": ["queries"], "code_sha256": hashes,
    }
    pins = ["--mini-version", plan["mini"]["version"], "--mini-commit", plan["mini"]["commit"],
            "--query-limit", str(limit), "--config-sha256", plan["config_sha256"],
            "--helper-sha256", hashes["budget_awareness.py"],
            "--launcher-sha256", hashes["budget_aware_swebench.py"],
            "--baseline-sha256", digest((BASE / "baseline.py").read_bytes())]
    if "effective_config" in plan:
        pins += ["--run-plan", str(Path(plan["output"]) / "run-plan.json"),
                 "--effective-helper-sha256", plan["effective_config"]["code_sha256"]["baseline_budget.py"]]
    plan["command"] = [sys.executable, "-I", "-B", str(BASE / "budget_aware_swebench.py"),
                       *pins, "--", *plan["command"][2:]]


def build_plan(args, cohort, profile):
    """Validate public inputs only: no credentials, optional imports, or processes."""
    shard_instance_ids = cohort["shards"][args.shard]
    require(len(args.instance_id) == len(set(args.instance_id)), "duplicate --instance-id selections")
    require(all(instance_id in shard_instance_ids for instance_id in args.instance_id),
            "every --instance-id must belong to the selected --shard")
    instance_ids = [instance_id for instance_id in shard_instance_ids
                    if not args.instance_id or instance_id in args.instance_id]
    require(bool(SLUG.fullmatch(args.quota_scope)) and bool(SLUG.fullmatch(args.quota_window)),
            "quota scope/window must be safe lowercase slugs (1..64 characters)")
    require(type(args.allowance) is int and 0 <= args.allowance <= 450 and args.other_consumption >= 0,
            "allowance must be 0 (uncapped) or 1..450 and other consumption nonnegative")
    if args.allowance == 0:
        require(
            args.other_consumption == 0,
            "--other-consumption is not applicable with an uncapped allowance",
        )
        remaining = 0
    else:
        remaining = args.allowance - args.other_consumption
        require(remaining > 0, "no allowance remains after other consumption")
    prepared = runtime_path(args.prepared_dir)
    manifest = validate_prepared(prepared, cohort)
    config = runtime_path(args.config)
    provenance = validate_config(config, profile)
    output = runtime_path(args.output or f"runs/{args.shard}-{uuid.uuid4().hex}")
    require(not output.exists(), "output directory already exists; no overwrite or implicit resume")
    require(not output.is_relative_to(prepared), "run output must be outside prepared datasets")
    ledger = runtime_path(f".runtime/quota/{args.quota_scope}/{args.quota_window}.jsonl")
    require(not ledger.is_relative_to(prepared), "quota storage must be outside prepared datasets")
    require(not ledger.is_relative_to(output) and not output.is_relative_to(ledger),
            "run output must not overlap shared quota storage")
    require(not prepared.is_relative_to(output), "run output must not contain prepared datasets")
    env = {
        "MINI_QUOTA_LEDGER": str(ledger), "MINI_QUOTA_SCOPE": args.quota_scope,
        "MINI_QUOTA_WINDOW": args.quota_window, "MINI_REQUEST_ALLOWANCE": str(remaining),
        "MINI_MIN_INTERVAL_SECONDS": str(profile["retry"]["min_interval_seconds"]),
        "MINI_RETRY_WAIT_SECONDS": str(profile["retry"]["wait_seconds"]),
        "MINI_MAX_ATTEMPTS": str(profile["retry"]["max_attempts"]),
        "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1", "PYTHONPATH": str(BASE),
        **mini_environment(), **cache_environment(),
    }
    plan = {
        "schema": 1, "mode": "execute" if args.execute else "plan_only",
        "shard": args.shard, "instance_ids": instance_ids,
        "cohort_sha256": fingerprint(cohort), "profile_sha256": fingerprint(profile),
        "datafile_sha256": manifest["shards"][args.shard]["sha256"],
        "config_sha256": provenance["config_sha256"], "mini": provenance["mini"],
        "output": str(output), "cwd": str(BASE),
        "allowance": args.allowance, "other_consumption_outside_ledger": args.other_consumption,
        "effective_allowance": remaining,
        "command": ["mini-extra", "swebench", "--subset", str(prepared / args.shard),
                    "--split", "test", "--workers", "1", "--environment-class", "docker",
                    "-c", str(config), "-o", str(output)],
        "environment": env,  # Only constructed, nonsecret overrides, never inherited env.
        "declared_eligibility": "operator-assumed free tier only; no paid fallback",
        "actual_eligibility": "unknown", "cost_known": False, "cost_usd": None,
    }
    if args.instance_id:
        pattern = r"^(?:" + "|".join(re.escape(instance_id) for instance_id in instance_ids) + r")\Z"
        plan["command"].extend(["--filter", pattern])
    step_limit = getattr(args, "step_limit", None)
    require(step_limit is None or type(step_limit) is int and step_limit > 0,
            "--step-limit must be a positive integer")
    if step_limit is not None:
        helper = budget_config_helper()
        plan["effective_config"] = helper.derive_config(config, profile, output, step_limit, SimpleNamespace(**globals()))
        plan["config_sha256"] = plan["effective_config"]["config_sha256"]
        plan["command"][plan["command"].index("-c") + 1] = plan["effective_config"]["path"]
    if getattr(args, "budget_aware", False):
        aware_command(plan, config)
    return plan


def command_run(args):
    cohort, profile = load_inputs()
    plan = build_plan(args, cohort, profile)
    plan_file = runtime_path(args.plan_file or f".runtime/plans/{uuid.uuid4().hex}.json")
    require(not plan_file.is_relative_to(runtime_path(args.prepared_dir)),
            "plans must be outside prepared datasets")
    require(plan_file != Path(plan["environment"]["MINI_QUOTA_LEDGER"]), "a plan must not occupy the quota ledger")
    output = Path(plan["output"])
    require(not plan_file.is_relative_to(output) and not output.is_relative_to(plan_file),
            "plan and run output paths must not overlap")
    plan["plan_file"] = str(plan_file)
    write_new(plan_file, json_bytes(plan))
    print(json.dumps(plan, indent=2), flush=True)
    if not args.execute:
        return 0
    # The sole credential access and solver execution boundary.
    require(bool(os.environ.get("GEMINI_API_KEY")), "--execute requires GEMINI_API_KEY in the runtime environment")
    env = os.environ.copy()
    env.update(plan["environment"])
    if "effective_config" in plan or "budget_awareness" in plan:
        # Check imported helper pins BEFORE loading any helper again.
        hashes = dict(plan.get("effective_config", {}).get("code_sha256", {}))
        if "budget_awareness" in plan:
            hashes.update(plan["budget_awareness"]["code_sha256"])
            hashes["baseline.py"] = plan["command"][plan["command"].index("--baseline-sha256") + 1]
        for filename, expected_hash in hashes.items():
            require(digest((BASE / filename).read_bytes()) == expected_hash,
                    f"planned {filename} hash mismatch")
        # Recheck sources after saving the plan, before claiming any run output.
        checked_args = copy.deepcopy(args)
        checked_args.output = plan["output"]
        current_cohort, current_profile = load_inputs()
        current = build_plan(checked_args, current_cohort, current_profile)
        require(current == {key: value for key, value in plan.items() if key != "plan_file"},
                "planned inputs/configuration/source changed before dispatch")
        effective_helper = budget_config_helper() if "effective_config" in plan else None
    output = Path(plan["output"])
    output.mkdir(parents=True, exist_ok=False)  # Atomic claim; Mini cannot silently resume.
    Path(plan["environment"]["MINI_QUOTA_LEDGER"]).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_new(output / "run-plan.json", json_bytes(plan))
    if "effective_config" in plan:
        (output / "run-plan.json").chmod(0o444)
        effective_helper.materialize(plan, SimpleNamespace(**globals()))
    result = subprocess.run(plan["command"], cwd=BASE, env=env, check=False)
    write_new(output / "process-status.json", json_bytes({"returncode": result.returncode}))
    return result.returncode


def merge_predictions(prediction_maps, cohort, model_name):
    """Disjoint explicit maps only; every missing generation remains an empty row."""
    expected = validate_cohort(cohort)
    merged = {}
    for predictions in prediction_maps:
        require(isinstance(predictions, dict), "each preds.json must be an instance-ID map")
        for iid, row in predictions.items():
            require(iid in expected, "unknown prediction instance ID")
            require(iid not in merged, "duplicate prediction instance ID; no oracle selection")
            require(isinstance(row, dict) and row.get("instance_id") == iid, "prediction key/instance ID mismatch")
            require(row.get("model_name_or_path") == model_name, "prediction model mismatch")
            patch = row.get("model_patch")
            require(patch is None or isinstance(patch, str), "model_patch must be a string or null")
            merged[iid] = patch or ""
    return [{"instance_id": iid, "model_name_or_path": model_name, "model_patch": merged.get(iid, "")}
            for iid in expected]


def known_amount(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def trajectory_summary(trajectory):
    """Only explicit per-response flags establish known costs, never Mini's zero fallback."""
    info = trajectory.get("info", {})
    calls = info.get("model_stats", {}).get("api_calls")
    if type(calls) is not int or calls < 0:
        calls = None
    messages = trajectory.get("messages", [])
    # Mini stores billed format-rejected responses on user-role FormatError messages.
    responses = [m.get("extra", {}) for m in messages
                 if m.get("role") == "assistant" or "response" in m.get("extra", {})]
    known = [r.get("cost_known") is True and known_amount(r.get("cost_usd")) for r in responses]
    cost_known = bool(responses) and all(known)
    known_subtotal = sum(r["cost_usd"] for r, good in zip(responses, known) if good)
    eligible = [r.get("free_tier_eligible") for r in responses]
    eligibility = ("reported_ineligible" if any(flag is False for flag in eligible) else
                   "reported_eligible" if eligible and all(flag is True for flag in eligible) else "unknown")
    return {"exit_status": info.get("exit_status") or None, "logical_model_calls": calls,
            "sdk_dispatch_reservations": None, "provider_responses": len(responses),
            "assistant_responses": sum(m.get("role") == "assistant" for m in messages),
            "cost_known": cost_known, "cost_usd": known_subtotal if cost_known else None,
            "known_cost_subtotal_usd": known_subtotal, "actual_eligibility": eligibility}


def command_export(args):
    cohort, profile = load_inputs()
    sources = [Path(p) if Path(p).is_absolute() else BASE / p for p in args.preds]
    require(len(set(p.resolve() for p in sources)) == len(sources), "duplicate preds.json input path")
    maps = [read_json(path) for path in sources]
    rows = merge_predictions(maps, cohort, profile["model"]["model_name"])
    tasks = {}
    for row in rows:
        iid = row["instance_id"]
        trajectories = [p.parent / iid / f"{iid}.traj.json" for p in sources]
        trajectories = [p for p in trajectories if p.exists()]
        require(len(trajectories) <= 1, "multiple trajectories for one instance; no automatic attempt selection")
        summary = trajectory_summary(read_json(trajectories[0]) if trajectories else {})
        summary.update({"prediction_present": any(iid in predictions for predictions in maps),
                        "patch_nonempty": bool(row["model_patch"])})
        if trajectories:
            summary["trajectory_sha256"] = digest(trajectories[0].read_bytes())
        tasks[iid] = summary
    all_known = all(t["cost_known"] for t in tasks.values())
    subtotal = sum(t["known_cost_subtotal_usd"] for t in tasks.values())
    accounting = {
        "schema": 1, "denominator": 10, "model_name_or_path": profile["model"]["model_name"],
        "cohort_sha256": fingerprint(cohort), "profile_sha256": fingerprint(profile),
        "sources": [{"path": str(p.resolve()), "sha256": digest(p.read_bytes())} for p in sources],
        "declared_eligibility": "operator-assumed free tier only; no paid fallback",
        "actual_eligibility": "reported_ineligible" if any(t["actual_eligibility"] == "reported_ineligible" for t in tasks.values()) else
                              "unknown" if any(t["actual_eligibility"] == "unknown" for t in tasks.values()) else
                              "reported_eligible",
        "cost_known": all_known, "cost_usd": subtotal if all_known else None,
        "known_cost_subtotal_usd": subtotal,
        "logical_model_calls": sum(t["logical_model_calls"] for t in tasks.values())
                               if all(t["logical_model_calls"] is not None for t in tasks.values()) else None,
        "sdk_dispatch_reservations": None,
        "accounting_note": "Unknown cost is not zero or verified free. Dispatch reservations live in shared quota ledgers; logical calls are not reservations. Provider billing/grading are separate.",
        "overall_budget_usd": 100, "overall_budget_enforced_across_processes": False,
        "tasks": tasks,
    }
    output = runtime_path(args.output or f"runs/export-{uuid.uuid4().hex}/predictions.jsonl")
    sidecar = output.with_suffix(".accounting.json")
    require(not output.exists() and not sidecar.exists(), "export outputs already exist")
    write_new(output, jsonl_bytes(rows))
    write_new(sidecar, json_bytes(accounting))
    print(json.dumps({"predictions": str(output), "accounting": str(sidecar), "denominator": 10,
                      "cost_known": all_known, "cost_usd": accounting["cost_usd"]}, indent=2))
    return 0


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare", help="explicitly download and sanitize the pinned cohort")
    prepare.add_argument("--download", action="store_true", help="consent to the external datasets download")
    prepare.add_argument("--prepared-dir", default=".runtime/prepared")
    prepare.set_defaults(handler=command_prepare)
    configure = sub.add_parser("configure", help="merge the installed native Mini template, without inference")
    configure.add_argument("--output", default=".runtime/config/complete.yaml")
    configure.set_defaults(handler=command_configure)
    run = sub.add_parser("run", help="validate/print/save a plan; --execute explicitly starts Mini")
    run.add_argument("--shard", choices=SHARDS, required=True)
    run.add_argument("--instance-id", action="append", default=[],
                     help="select a shard member for a fresh run; repeat for multiple tasks")
    run.add_argument("--quota-scope", required=True, help="shared actual provider quota identity, not a secret/key")
    run.add_argument("--quota-window", required=True, help="operator label for the provider's reset window")
    run.add_argument("--allowance", type=int, default=450)
    run.add_argument("--other-consumption", type=int, default=0, help="requests consumed outside this ledger; subtracted once")
    run.add_argument("--prepared-dir", default=".runtime/prepared")
    run.add_argument("--config", default=".runtime/config/complete.yaml")
    run.add_argument("--step-limit", type=positive_step_limit, default=None, metavar="N",
                     help="override total logical steps in a separate frozen run config; use the same N for both arms")
    run.add_argument("--budget-aware", action="store_true",
                     help="show remaining logical queries from the first query; requires a finite cap (study recipe: --step-limit 100 on BOTH arms)")
    run.add_argument("--output", help="new directory inside .runtime/ or runs/; never resume")
    run.add_argument("--plan-file", help="new public plan JSON; default is a unique .runtime/plans/ file")
    run.add_argument("--execute", action="store_true")
    run.set_defaults(handler=command_run)
    export = sub.add_parser("export", help="disjoint union of explicit predictions, retaining all ten tasks")
    export.add_argument("--preds", nargs="+", required=True, help="explicit native preds.json maps; no glob/oracle discovery")
    export.add_argument("--output", help="new .jsonl file inside .runtime/ or runs/")
    export.set_defaults(handler=command_export)
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        return args.handler(args)
    except (BaselineError, OSError, KeyError, TypeError, json.JSONDecodeError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
