"""Stdlib-only, opt-in frozen step-limit configurations for native full solves.

Derivation is pure. Only explicit execution materializes a new configuration in
an atomically claimed output directory; the configured source is never changed.
The native unaware runner still receives exactly one complete config file.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path


def regular_bytes(path, b):
    path = Path(path)
    b.require(not any(p.is_symlink() for p in (path, *path.parents)),
              "budget configuration paths must not traverse symlinks")
    b.require(path.is_file(), "budget configuration input must be a regular file")
    return path.read_bytes()


def derive_config(source, profile, output, step_limit, b):
    """Validate the BASE profile first, then deep-copy only agent.step_limit."""
    b.require(type(step_limit) is int and step_limit > 0, "step limit must be a positive integer")
    source, output = b.runtime_path(source), b.runtime_path(output)
    provenance_path, dependencies_path = b.config_sidecars(source)
    raw = regular_bytes(source, b)
    provenance_raw = regular_bytes(provenance_path, b)
    dependencies_raw = regular_bytes(dependencies_path, b)
    provenance = b.validate_config(source, profile)
    b.require(provenance["config_sha256"] == b.digest(raw)
              and provenance["dependencies_sha256"] == b.digest(dependencies_raw)
              and b.parse_json(provenance_raw) == provenance,
              "source configuration changed during derivation")
    for path in (source, provenance_path, dependencies_path):
        b.require(not path.is_relative_to(output) and not output.is_relative_to(path),
                  "run output must not overlap source configuration")
    effective = deepcopy(b.parse_json(raw))
    effective["agent"]["step_limit"] = step_limit
    return {
        "schema": 1, "path": str(output / "effective-config.yaml"),
        "source": {"config": str(source), "config_sha256": b.digest(raw),
                   "provenance_sha256": b.digest(provenance_raw),
                   "dependencies_sha256": b.digest(dependencies_raw)},
        "profile_sha256": b.fingerprint(profile),
        "overrides": {"agent.step_limit": step_limit},
        "config": effective, "config_sha256": b.digest(b.json_bytes(effective)),
        "code_sha256": {name: b.digest(regular_bytes(b.BASE / name, b))
                        for name in ("baseline.py", "baseline_budget.py")},
    }


def effective_sidecars(record, b):
    path = b.runtime_path(record["path"])
    provenance, dependencies = b.config_sidecars(path)
    return path, provenance, dependencies


def provenance_value(record, source_provenance, b):
    return {
        "schema": 1, "mini": source_provenance["mini"],
        "profile_sha256": record["profile_sha256"],
        "config_sha256": record["config_sha256"],
        "dependencies_sha256": record["source"]["dependencies_sha256"],
        "effective_config": {key: deepcopy(record[key]) for key in (
            "source", "overrides", "code_sha256")},
    }


def validate_plan(plan, b, *, materialized=False):
    """Re-derive exact planned bytes, checking source identity and all overrides."""
    record = plan["effective_config"]
    b.require(record.get("schema") == 1, "unknown effective configuration schema")
    cohort, profile = b.load_inputs()
    b.require(plan["cohort_sha256"] == b.fingerprint(cohort)
              and plan["profile_sha256"] == b.fingerprint(profile),
              "planned cohort/profile changed before dispatch")
    limit = record["overrides"]["agent.step_limit"]
    expected = derive_config(record["source"]["config"], profile, plan["output"], limit, b)
    b.require(record == expected, "effective configuration/source/code differs from plan")
    b.require(plan["config_sha256"] == record["config_sha256"], "effective config differs from plan hash")
    source_provenance = b.read_json(b.config_sidecars(Path(record["source"]["config"]))[0])
    b.require(plan["mini"] == source_provenance["mini"], "planned Mini provenance changed")
    native = plan["command"]
    native = native[native.index("--") + 1:] if "budget_awareness" in plan else native[2:]
    b.require(native.count("-c") == 1 and native[native.index("-c") + 1] == record["path"],
              "native command must use the single frozen effective config")
    prepared = b.runtime_path(native[native.index("--subset") + 1]).parent
    manifest = b.validate_prepared(prepared, cohort)
    b.require(manifest["shards"][plan["shard"]]["sha256"] == plan["datafile_sha256"],
              "prepared inputs changed before dispatch")
    if materialized:
        path, provenance, dependencies = effective_sidecars(record, b)
        b.require(regular_bytes(path, b) == b.json_bytes(record["config"]),
                  "materialized effective config differs from planned bytes")
        b.require(regular_bytes(provenance, b) == b.json_bytes(provenance_value(record, source_provenance, b))
                  and b.digest(regular_bytes(dependencies, b)) == record["source"]["dependencies_sha256"],
                  "effective configuration provenance/dependencies differ from plan")
    return record


def materialize(plan, b):
    """Called only after output mkdir(exist_ok=False); partial failures never launch."""
    record = validate_plan(plan, b)
    source = Path(record["source"]["config"])
    source_provenance, source_dependencies = b.config_sidecars(source)
    path, provenance, dependencies = effective_sidecars(record, b)
    payloads = ((path, b.json_bytes(record["config"])),
                (dependencies, regular_bytes(source_dependencies, b)),
                (provenance, b.json_bytes(provenance_value(record, b.read_json(source_provenance), b))))
    for destination, payload in payloads:
        b.write_new(destination, payload)
        destination.chmod(0o444)
    validate_plan(plan, b, materialized=True)
