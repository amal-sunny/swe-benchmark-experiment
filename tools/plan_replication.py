#!/usr/bin/env python3
"""Build/check a deterministic fresh-host plan. Never import or execute its inputs."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import shlex
import sys

MINI_COMMIT = "04d809ceab9df28f9adaed044884180159172930"
HARNESS_COMMIT = "02e7a74ffd0b707aab73d203fe87bdc7c76afc8e"
MINI_VCS = f"mini-swe-agent @ git+https://github.com/SWE-agent/mini-swe-agent.git@{MINI_COMMIT}"
HARNESS_VCS = f"swebench @ git+https://github.com/SWE-bench/SWE-bench.git@{HARNESS_COMMIT}"
REPO = Path(__file__).resolve().parents[1]
LEGACY = "implementation/legacy"
MINI = "implementation/mini-swe-agent"
# Static CLI contract checks, not imports, --help invocations, or host readiness checks.
CLI_FLAGS = {
    f"{LEGACY}/baseline.py": {"--download", "--prepared-dir", "--output", "--shard",
        "--quota-scope", "--quota-window", "--allowance", "--step-limit", "--preds", "--plan-file"},
    f"{LEGACY}/evaluate.py": {"--run-group", "--runs-dir", "--output", "--download-dataset",
        "--bundle", "--harness-python", "--execute"},
    f"{LEGACY}/research/pilot.py": {"--bundle", "--plan", "--execute", "--execution-output"},
    f"{LEGACY}/research/conditional_repair.py": {"--review-bundle", "--review-execution",
        "--repair-queries", "--reasoning-effort", "--max-output-tokens", "--bundle", "--execution-output"},
    f"{LEGACY}/research/repair_grading.py": {"--selection-manifest", "--output", "--dataset-json",
        "--bundle", "--harness-python", "--execute", "--existing-a-bundle"},
    f"{MINI}/src/minisweagent/run/benchmarks/swebench.py": {"--subset", "--split", "--workers",
        "--environment-class", "--model-class", "-c", "-o"},
}
INSPECTED = (
    f"{MINI}/pyproject.toml", f"{MINI}/src/minisweagent/models/__init__.py",
    f"{MINI}/src/minisweagent/config/__init__.py",
    f"{MINI}/src/minisweagent/run/benchmarks/swebench.py",
)
RUNTIME_QUOTA = ["MINI_QUOTA_LEDGER", "MINI_QUOTA_SCOPE", "MINI_QUOTA_WINDOW",
                 "MINI_REQUEST_ALLOWANCE", "MINI_MIN_INTERVAL_SECONDS"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encoded(value):
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"


def new_path(value):
    """Portable POSIX syntax only; do not resolve/rebase future host paths locally."""
    require(isinstance(value, str) and value.startswith("/") and value != "/", "absolute POSIX workspace required")
    require(not any(ord(c) < 32 or ord(c) == 127 for c in value), "control character in workspace")
    path = PurePosixPath(value)
    require(str(path) == value and ".." not in path.parts, "workspace must be normalized, without traversal")
    # Config specs interpret '=' as a key/value override, even in filenames.
    require("=" not in value, "workspace cannot contain '=' (Mini config-spec syntax)")
    return path


def env_arg(name):
    require(name in RUNTIME_QUOTA, "unapproved environment reference")
    return {"env": name}


def shell_token(value):
    if isinstance(value, dict):
        require(set(value) == {"env"} and value["env"] in RUNTIME_QUOTA, "invalid runtime reference")
        name = value["env"]
        return '"${' + name + ':?set ' + name + '}"'
    require(isinstance(value, str) and "\x00" not in value, "invalid command argument")
    return shlex.quote(value)


def command_shell(argv, environment, unset_environment=()):
    require(len(set(unset_environment)) == len(unset_environment)
            and set(unset_environment) <= {"MSWEA_GLOBAL_CONFIG_DIR"}
            and not set(unset_environment) & environment.keys(), "invalid environment unset")
    prefix = ["env", *[x for name in unset_environment for x in ("-u", name)],
              *[f"{k}={v}" for k, v in sorted(environment.items())]]
    return " ".join(shell_token(x) for x in
                    ([*prefix, *argv] if environment or unset_environment else argv))


def source_snapshot(root):
    require(root.is_dir() and not root.is_symlink(), "source root must be a real repository directory")
    files = sorted(p for p in (root / LEGACY).rglob("*.py")
                   if not any(part in {"runs", ".runtime", "__pycache__"} for part in p.relative_to(root / LEGACY).parts)
                   and not p.name.startswith("test_") and not p.name.endswith("_tests.py"))
    names = sorted({*(str(p.relative_to(root)) for p in files),
                    f"{LEGACY}/cohort.json", f"{LEGACY}/profile.json", *INSPECTED, *CLI_FLAGS})
    hashes = {}
    for name in names:
        path = root / name
        require(not any(p.is_symlink() for p in (path, *path.parents)), "source paths cannot traverse symlinks")
        raw = path.read_bytes()
        hashes[name] = hashlib.sha256(raw).hexdigest()
        if name in CLI_FLAGS:
            tree = ast.parse(raw, filename=name)
            flags = {arg.value for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Attribute) and node.func.attr in {"add_argument", "Option"}
                     for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)}
            require(CLI_FLAGS[name] <= flags, f"unsupported CLI declarations in {name}")
    profile = json.loads((root / LEGACY / "profile.json").read_text())
    require(profile["mini"] == {"version": "2.4.6", "commit": MINI_COMMIT}, "unexpected Mini profile pin")
    require(type(profile["retry"]["min_interval_seconds"]) in (int, float)
            and profile["retry"]["min_interval_seconds"] == 4,
            "preserved baseline profile must use exactly 4 seconds; stop if authoritative policy differs")
    cohort = json.loads((root / LEGACY / "cohort.json").read_text())
    shards = cohort["shards"]
    ids = [iid for s in "abcde" for iid in shards[s]]
    require(set(shards) == set("abcde") and all(len(shards[s]) == 2 for s in shards)
            and len(set(ids)) == 10 and set(ids) == {r["instance_id"] for r in cohort["instances"]},
            "expected five disjoint two-task shards")
    return hashes, shards


# These are strings in a plan, NEVER run by this module.
COPY_CODE = """import hashlib,json,pathlib,sys
source=pathlib.Path(sys.argv[1]); workspace=pathlib.Path(sys.argv[2]); hashes=json.loads(sys.argv[3])
payloads={name:(source/name).read_bytes() for name in hashes}
assert all(hashlib.sha256(raw).hexdigest()==hashes[name] for name,raw in payloads.items()), 'source drift'
workspace.mkdir(parents=True,exist_ok=False)
for name,raw in payloads.items():
    if name.startswith('implementation/legacy/'):
        target=workspace/'legacy'/name.removeprefix('implementation/legacy/')
        target.parent.mkdir(parents=True,exist_ok=True); target.open('xb').write(raw)
(workspace/'source-identity.json').open('x').write(json.dumps(hashes,sort_keys=True,indent=2)+'\\n')
"""
VERIFY_MINI = ("import importlib.metadata as m,json; d=m.distribution('mini-swe-agent'); "
               "u=json.loads(d.read_text('direct_url.json') or '{}'); "
               f"assert d.version=='2.4.6' and u.get('vcs_info',{{}}).get('commit_id')=='{MINI_COMMIT}'; "
               "print(json.dumps({'version':d.version,'direct_url':u},sort_keys=True))")
# Read-only bridges run only when the operator separately invokes a displayed command.
CHECK_INTERVAL = """import json,pathlib,sys
def require(ok, message):
    if not ok: raise SystemExit(message)
try: interval=float(sys.argv[1])
except ValueError: raise SystemExit('interval must be exactly 4 seconds')
require(interval == 4, 'interval must be exactly 4 seconds; stop, do not override authoritative policy')
ledger=pathlib.Path(sys.argv[2])
if ledger.exists():
    with ledger.open() as stream: header=json.loads(stream.readline())
    require(isinstance(header,dict) and header.get('event') == 'metadata'
            and type(header.get('min_interval_seconds')) in (int,float)
            and header['min_interval_seconds'] == 4,
            'authoritative ledger interval differs from 4 seconds; stop, never reset/replace/split ledgers')
"""
CHECK_REVIEW = """import hashlib,json,pathlib,sys
def require(ok, message):
    if not ok: raise SystemExit(message)
bundle=pathlib.Path(sys.argv[1])
raw=(bundle/'cohort-status.json').read_bytes(); rows=json.loads(raw)
manifest=json.loads((bundle/'manifest.json').read_bytes())
require(manifest['artifacts']['cohort-status.json'] == {'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}, 'cohort status binding mismatch')
require(isinstance(rows,list) and len(rows) == 10, 'expected all ten cohort status rows')
require(all(isinstance(r,dict) and isinstance(r.get('instance_id'),str)
            and r['instance_id'] and type(r.get('eligible')) is bool
            and (r.get('reason') is None if r['eligible'] else isinstance(r.get('reason'),str) and bool(r['reason']))
            for r in rows), 'invalid cohort status schema')
require(len({r['instance_id'] for r in rows}) == 10, 'duplicate cohort status task')
require(not any('too many eligible seeds' in (r['reason'] or '').casefold() for r in rows),
        'max-seed/cap exclusion detected; stop, do not omit a successful tenth task')
eligible=sum(r['eligible'] for r in rows)
require(eligible == 9 and type(manifest.get('eligible_count')) is int
        and manifest['eligible_count'] == eligible and manifest.get('cohort_count') == 10,
        'exactly nine eligible seeds required; preserved pilot cannot execute this fresh cohort')
print('review cohort preflight passed: exactly nine eligible; no cap exclusions')
"""
PREPARE_REVIEW = """import importlib,importlib.util,json,pathlib,sys
entry=pathlib.Path(sys.argv[1])/'research/study.py'
spec=importlib.util.spec_from_file_location('_fresh_study_entry',entry)
module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
pilot=importlib.import_module(module.package()+'.pilot')
print(json.dumps(pilot.prepare(output=sys.argv[2],manifest=sys.argv[3],review_context='fresh',reasoning_effort='high',max_output_tokens=16384),sort_keys=True))
"""


def build_plan(source_root, workspace, generation_mode="bounded100", high_output_tokens=None):
    source_root = Path(source_root).absolute()
    work = new_path(workspace)
    # Never target this repository, a parent of it, or frozen inputs with future writes.
    source_posix = PurePosixPath(str(source_root))
    require(not work.is_relative_to(source_posix) and not source_posix.is_relative_to(work),
            "workspace must be outside the source repository")
    require(generation_mode in {"bounded100", "original-uncapped"}, "unknown generation mode")
    require(high_output_tokens is None or type(high_output_tokens) is int and 1 <= high_output_tokens <= 65536,
            "high output tokens must be 1..65536")
    hashes, shards = source_snapshot(source_root)
    base = work / "legacy"
    python = str(work / ".venv/bin/python")
    harness = str(work / ".harness/bin/python")
    config = str(base / ".runtime/config/complete.yaml")
    prepared = str(base / ".runtime/prepared")
    env = {"PYTHONPATH": str(base), "MSWEA_GLOBAL_CONFIG_DIR": str(base / ".runtime/mini-config"),
           "MSWEA_SILENT_STARTUP": "1", "PYTHON_DOTENV_DISABLED": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1", "MINI_MAX_ATTEMPTS": "90", "MINI_RETRY_WAIT_SECONDS": "10",
           "HF_HOME": str(base / ".runtime/cache/huggingface"),
           "HF_HUB_CACHE": str(base / ".runtime/cache/huggingface/hub"),
           "HF_DATASETS_CACHE": str(base / ".runtime/cache/huggingface/datasets"),
           "HF_TOKEN_PATH": str(base / ".runtime/unused-token"), "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
           "HF_HUB_DISABLE_TELEMETRY": "1", "XDG_CACHE_HOME": str(base / ".runtime/cache")}
    bundle_env = {k: v for k, v in env.items() if k != "MSWEA_GLOBAL_CONFIG_DIR"}
    bundle_unset = ["MSWEA_GLOBAL_CONFIG_DIR"]
    steps = []

    def add(name, boundary, argv, environment=None, unset_environment=(), quota_check=False, **extra):
        overrides = {} if environment is None else environment
        preflight = ([python, "-I", "-B", "-c", CHECK_INTERVAL,
                      env_arg("MINI_MIN_INTERVAL_SECONDS"), env_arg("MINI_QUOTA_LEDGER")]
                     if quota_check else [])
        shell = command_shell(argv, overrides, unset_environment)
        if preflight:
            shell = command_shell(preflight, {}) + " && " + shell
        steps.append({"id": name, "boundary": boundary, "argv": argv, "environment": overrides,
                      "unset_environment": list(unset_environment), "quota_preflight_argv": preflight,
                      "shell": shell, **extra})

    def legacy(script, *args):
        return [python, "-I", "-B", str(base / script), *args]

    add("workspace", "offline-write", ["python3.12", "-I", "-B", "-c", COPY_CODE,
        str(source_root), str(work), json.dumps(hashes, sort_keys=True)])
    add("venv", "provision", ["python3.12", "-I", "-B", "-m", "venv", str(work / ".venv")])
    add("install-mini", "network-install", [python, "-I", "-B", "-m", "pip", "install", MINI_VCS])
    add("verify-mini", "offline-check", [python, "-I", "-B", "-c", VERIFY_MINI], env)
    add("harness-venv", "provision", ["python3.12", "-I", "-B", "-m", "venv", str(work / ".harness")])
    add("install-harness", "network-install", [harness, "-I", "-B", "-m", "pip", "install", HARNESS_VCS])
    add("configure", "offline-write", legacy("baseline.py", "configure", "--output", config), env)
    add("prepare-public", "network-dataset", legacy("baseline.py", "prepare", "--download", "--prepared-dir", prepared), env)

    for shard in "abcde":
        common = legacy("baseline.py", "run", "--shard", shard, "--quota-scope", env_arg("MINI_QUOTA_SCOPE"),
            "--quota-window", env_arg("MINI_QUOTA_WINDOW"), "--allowance", env_arg("MINI_REQUEST_ALLOWANCE"),
            "--prepared-dir", prepared, "--config", config, "--output", str(base / f"runs/{shard}-default"))
        if generation_mode == "bounded100":
            common += ["--step-limit", "100"]
        add(f"default-{shard}-plan", "offline-plan", [*common, "--plan-file", str(base / f"runs/plans/{shard}-default-plan.json")], env, quota_check=True)
        add(f"default-{shard}", "model-docker", [*common, "--plan-file", str(base / f"runs/plans/{shard}-default-execute.json"), "--execute"], env,
            quota_check=True, instance_ids=shards[shard], shard=shard, group="default")
    for shard in "abcde":
        argv = [str(work / ".venv/bin/mini-extra"), "swebench", "--subset", str(base / f".runtime/prepared/{shard}"),
                "--split", "test", "--workers", "1", "--environment-class", "docker",
                "--model-class", "free_tier_model.FreeTierModel", "-c", config,
                "-c", "agent.step_limit=100", "-c", "model.model_kwargs.reasoning_effort=high"]
        if high_output_tokens is not None:
            argv += ["-c", f"model.model_kwargs.max_tokens={high_output_tokens}"]
        argv += ["-o", str(base / f"runs/{shard}-high")]
        add(f"high-{shard}", "model-docker", argv, env, quota_check=True,
            instance_ids=shards[shard], shard=shard, group="high")

    for group in ("default", "high"):
        evaluation = str(base / f"runs/eval-{group}")
        add(f"{group}-export", "offline-write", legacy("baseline.py", "export", "--preds",
            *[str(base / f"runs/{s}-{group}/preds.json") for s in "abcde"],
            "--output", str(base / f"runs/export-{group}/predictions.jsonl")))
        add(f"{group}-eval-prepare", "network-grader-data", legacy("evaluate.py", "prepare", "--run-group", group,
            "--runs-dir", str(base / "runs"), "--output", evaluation, "--download-dataset"), env)
        for live in (False, True):
            add(f"{group}-grade-{'execute' if live else 'plan'}", "grading-docker" if live else "offline-plan",
                legacy("evaluate.py", "grade", "--bundle", evaluation, "--harness-python", harness,
                       *(["--execute"] if live else [])))
        add(f"{group}-collect", "offline-write", legacy("evaluate.py", "collect", "--bundle", evaluation))

    review = str(base / "runs/review-fresh")
    repair = str(base / "runs/repair-fresh")
    changed = str(base / "runs/eval-changed")
    add("review-prepare", "offline-write", [python, "-I", "-B", "-c", PREPARE_REVIEW, str(base), review,
        str(base / "runs/eval-default/manifest.json")], bundle_env, bundle_unset, quota_check=True)
    add("review-preflight", "offline-check", [python, "-I", "-B", "-c", CHECK_REVIEW, review],
        bundle_env, bundle_unset)
    for mode in ("plan", "execute"):
        add(f"review-{mode}", "model-docker" if mode == "execute" else "offline-plan",
            legacy("research/study.py", "pilot", f"--{mode}", "--bundle", review, "--prepared-dir", prepared,
                   "--execution-output", review + "/execution-001"), bundle_env, bundle_unset, quota_check=True,
            requires=["review-preflight"])
    add("repair-prepare", "offline-write", legacy("research/repair.py", "prepare", "--review-bundle", review,
        "--review-execution", review + "/execution-001", "--prepared-dir", prepared, "--bundle", repair,
        "--repair-queries", "30", "--reasoning-effort", "high", "--max-output-tokens", "16384"),
        bundle_env, bundle_unset, quota_check=True)
    for mode in ("plan", "execute"):
        add(f"repair-{mode}", "model-docker" if mode == "execute" else "offline-plan",
            legacy("research/repair.py", mode, "--bundle", repair, "--execution-output", repair + "/execution-001"),
            bundle_env, bundle_unset, quota_check=True)
    add("changed-prepare", "offline-write", legacy("research/repair.py", "grading", "prepare",
        "--selection-manifest", repair + "/execution-001/final-selection.json", "--output", changed,
        "--dataset-json", str(base / "runs/eval-default/dataset.jsonl")))
    for live in (False, True):
        add(f"changed-grade-{'execute' if live else 'plan'}", "grading-docker" if live else "offline-plan",
            legacy("research/repair.py", "grading", "grade", "--bundle", changed, "--harness-python", harness,
                   *(["--execute"] if live else [])))
    add("changed-collect", "offline-write", legacy("research/repair.py", "grading", "collect", "--bundle", changed))
    add("changed-report", "offline-write", legacy("research/repair.py", "grading", "report", "--bundle", changed,
        "--existing-a-bundle", str(base / "runs/eval-default")))
    return {"schema": 1, "mode": "plan_only", "executed": False, "source_root": str(source_root),
            "source_identity": hashes, "workspace": str(work), "legacy_root": str(base),
            "mini_commit": MINI_COMMIT, "harness_commit": HARNESS_COMMIT,
            "generation_mode": generation_mode, "high_output_tokens": high_output_tokens,
            "label": "fresh replication; default " + generation_mode + "; high native100"
                     + ("; changed high output cap" if high_output_tokens else ""),
            "runtime_quota_environment": RUNTIME_QUOTA,
            "preconditions": ["Every stage needs separate authorization; no execution by this tool.",
                "Python 3.12, network/install authorization and local Docker images are external prerequisites.",
                "Use an empty workspace and unused native output directories; mini-extra itself can resume.",
                "Use the genuine shared scope/window/ledger, allowance 1..450 and interval exactly 4 seconds; stop if authoritative policy differs; never reset/replace/split ledgers.",
                "Every generation/review/repair shell command first checks the supplied interval and any existing ledger header read-only; do not bypass quota_preflight_argv when using argv directly.",
                "Default baseline.run ledger must equal MINI_QUOTA_LEDGER under legacy/.runtime/quota/SCOPE/WINDOW.jsonl.",
                "Expose this venv's bin on PATH for baseline.run's mini-extra subprocess.",
                "After review preparation, review-preflight must find exactly nine eligible rows and no max-seed/cap exclusion; otherwise the preserved pilot cannot execute this cohort.",
                "Review/repair unset inherited MSWEA_GLOBAL_CONFIG_DIR so the preserved runtime sets each bundle-local mini-config; honor unset_environment when using argv directly.",
                "Never expose full grader snapshots to solver/reviewer containers or prepared datasets.",
                "Do not run all live steps unattended: quota windows, spend and blockers require operator checks."],
            "steps": steps}


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source-root", type=Path, default=REPO)
    cli.add_argument("--workspace", required=True, help="new absolute POSIX external-host workspace")
    cli.add_argument("--generation-mode", choices=("bounded100", "original-uncapped"), default="bounded100")
    cli.add_argument("--high-output-tokens", type=int, help="optional changed high-generation cap; not historical equivalence")
    outputs = cli.add_mutually_exclusive_group()
    outputs.add_argument("--output", type=Path, help="write one new JSON file; parent must exist")
    outputs.add_argument("--check", type=Path, help="read-only exact validation against these flags and current source bytes")
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        plan = build_plan(args.source_root, args.workspace, args.generation_mode, args.high_output_tokens)
        payload = encoded(plan)
        if args.check is not None:
            require(args.check.read_text(encoding="utf-8") == payload,
                    "plan differs from explicit flags/current source identity; do not rewrite frozen bundles")
            print("replication plan matches; no execution or readiness validation")
        elif args.output is not None:
            output = args.output.absolute()
            require(output.suffix == ".json", "output must be a new .json file")
            require(not any(p.is_symlink() for p in (output, *output.parents)), "output cannot traverse symlinks")
            require(not output.is_relative_to(args.source_root.absolute()), "plan output must be outside source repository")
            with output.open("x", encoding="utf-8") as stream:
                stream.write(payload)
        else:
            print(payload, end="")
    except (ValueError, OSError, KeyError, SyntaxError) as error:
        cli.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
