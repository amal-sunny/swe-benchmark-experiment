"""Trusted stdlib-only helpers and frozen policy constants.

Only the sibling baseline module is loaded by filename. In particular, importing
this package never imports Mini, its dotenv initialization, YAML, or a provider.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
from types import ModuleType

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parent
ADDITIONAL_QUERY_LIMIT = 12
REVIEW_QUERY_LIMIT = 4
EXPERIMENTS = ("review-repair",)
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
HIDDEN_FIELD = re.compile(
    r"fail_to_pass|pass_to_pass|(^|_)(reward|gold|solution|solutions|grader|evaluator|evaluation|eval|resolved|test_results)(_|$)", re.I
)
RESTORATION_NOTICE = (
    "Research intervention after Submitted A: the original run has ended. This is "
    "an intentional additional-budget phase, not unchanged Mini behavior. A fresh "
    "environment must be verified at the pinned base with only frozen A applied. "
    "Historical commands are NOT replayed; scratch files, processes and unsaved "
    "observations are NOT restored. The complete terminal assistant tool-call turn "
    "was removed because its observations were not saved. Earlier observations "
    "describe historical state, not a live checkpoint. Continue source-only work "
    "under the declared public checks; do not alter tests or reproduction artifacts."
)


class ResearchError(ValueError):
    """Invalid or unsupported public preparation input."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise ResearchError(message)


def _load_baseline() -> ModuleType:
    name = "_native_paired_trusted_baseline"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, BASE / "baseline.py")
        require(spec is not None and spec.loader is not None, "cannot load trusted baseline helpers")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


baseline = _load_baseline()
json_bytes = baseline.json_bytes
digest = baseline.digest
fingerprint = baseline.fingerprint


def parse_json(raw: str | bytes):
    """Use baseline's duplicate-key rejection and also reject nonfinite numbers."""
    value = baseline.parse_json(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    json_bytes(value)
    return value


def read_json(path: Path):
    return parse_json(path.read_bytes())


def reject_hidden_fields(value: object) -> None:
    """Inspect field names, never infer policy inputs from task prose or output."""
    if isinstance(value, dict):
        for key, child in value.items():
            require(isinstance(key, str) and not HIDDEN_FIELD.search(key),
                    "hidden/evaluator fields are forbidden")
            reject_hidden_fields(child)
    elif isinstance(value, list):
        for child in value:
            reject_hidden_fields(child)


def reject_secret_config(value: object) -> None:
    """Extend the baseline guard for token/auth keys and URL user information."""
    baseline.refuse_secrets(value)

    def inspect(child: object) -> None:
        if isinstance(child, dict):
            for key, item in child.items():
                require(not re.search(r"(^|[_-])(api[_-]?)?(token|auth|authentication)($|[_-])|private.?key", key, re.I),
                        "secret-like serialized configuration is forbidden")
                inspect(item)
        elif isinstance(child, list):
            for item in child:
                inspect(item)
        elif isinstance(child, str):
            require(not re.search(r"[a-z][a-z0-9+.-]*://[^/\s]*@", child, re.I)
                    and not child.startswith(("hf_", "ghp_", "github_pat_", "glpat-")),
                    "secret-like serialized configuration is forbidden")

    inspect(value)


def public_checks(value: object, instance_id: str) -> tuple[tuple[str, ...], ...]:
    require(isinstance(value, dict), "public checks must be an instance-to-argv mapping")
    reject_hidden_fields(value)
    for iid, commands in value.items():
        require(isinstance(iid, str) and isinstance(commands, list) and commands,
                "each public-check entry must contain nonempty argv arrays")
        for argv in commands:
            require(isinstance(argv, list) and argv and all(
                isinstance(arg, str) and arg and "\x00" not in arg for arg in argv
            ), "public checks require nonempty string argv arrays, not shell strings")
    require(instance_id in value, "operator-declared public checks are mandatory for this instance")
    return tuple(tuple(argv) for argv in value[instance_id])


def runtime_path(value: str | Path) -> Path:
    """Resolve only baseline runs/.runtime paths, rejecting symlink ancestors."""
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = BASE / candidate
    require(".." not in candidate.parts, "parent traversal is forbidden")
    require(candidate.is_relative_to(BASE), "path must be below the baseline directory")
    require(not any(p.is_symlink() for p in (candidate, *candidate.parents) if p != BASE.parent),
            "runtime paths must not traverse symlinks")
    return baseline.runtime_path(candidate)


def outside_prepared(path: Path, prepared: Path) -> None:
    require(not path.is_relative_to(prepared), "research artifacts must be outside prepared inputs")
    require(not path.is_relative_to(BASE / ".runtime" / "prepared"),
            "research artifacts must be outside solver-prepared directories")
    for parent in (path, *path.parents):
        if parent == BASE:
            break
        looks_prepared = (parent / "manifest.json").is_file() and all(
            (parent / shard / "test.jsonl").is_file() for shard in baseline.SHARDS
        )
        require(not looks_prepared, "research artifacts must not be inside any prepared dataset")


def read_regular(path: Path) -> bytes:
    require(not path.is_symlink() and path.is_file(), "expected a regular native artifact")
    return path.read_bytes()


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and bool(SHA256.fullmatch(value))
