"""Offline matched fresh versus history-retaining REVIEW, never semantic grading."""
from __future__ import annotations

import argparse
from pathlib import Path

from . import pilot
from .cache_model import historical_cache_hit_rate
from .common import (baseline, digest, json_bytes, outside_prepared, read_json,
                     read_regular, require, runtime_path)
from .metrics import _combine, phase_metrics, trajectory_metrics


def _json(path, audit):
    path = runtime_path(path)
    raw = read_regular(path)
    from .common import parse_json
    value = parse_json(raw)
    audit[str(path)] = {"sha256": digest(raw), "bytes": len(raw)}
    return value


def _execution(bundle, explicit):
    if explicit is not None:
        result = runtime_path(explicit)
        require(result.is_relative_to(bundle) and result != bundle, "execution must be inside its bundle")
        return result
    candidates = [p.parent for p in bundle.glob("*/results.json")]
    require(len(candidates) == 1, "exactly one execution results.json required per bundle; select --fresh-execution/--history-execution")
    return runtime_path(candidates[0])


def _archive(bundle, manifest, rows, audit):
    """Recheck selected A against original archive hashes, not best-of or labels."""
    archive = _json(runtime_path(manifest["manifest_source"]), audit)
    require(audit[str(runtime_path(manifest["manifest_source"]))]["sha256"] == manifest["manifest_sha256"],
            "archive manifest source hash mismatch")
    expected = {str(pilot.mapped_source(s["path"]).relative_to(pilot.BASE)): s["sha256"]
                for s in archive["sources"] if "/runs/" in s["path"] and s.get("sha256")}
    hashes = {}
    for row in rows:
        task = archive["tasks"][row["instance_id"]]
        require(row["selected_attempt"] == task.get("selected_attempt"), "selected A attempt mismatch")
        if not row["eligible"]:
            continue
        payloads, provenance = pilot.selected_payload(row["instance_id"], task["attempts"][row["selected_attempt"]],
                                                     expected, manifest["review_context"])
        hashes.update(provenance)
        for name, raw in payloads.items():
            require(read_regular(bundle / "seeds" / row["instance_id"] / name) == raw,
                    "selected A source payload mismatch")
    require(hashes == manifest["source_hashes"], "selected A source provenance mismatch")


def _load(bundle, mode, execution, audit):
    bundle = runtime_path(bundle)
    manifest, rows = pilot.load_bundle(bundle)
    require(pilot.frozen_review_context(bundle, manifest) == mode, "expected counterpart review context mode " + mode)
    require(manifest["eligible_count"] == 9, "exact nine eligible seeds required for comparison")
    _json(bundle / "manifest.json", audit)
    _archive(bundle, manifest, rows, audit)
    output = _execution(bundle, execution)
    preflight = _json(output / "preflight.json", audit)
    report = _json(output / "results.json", audit)
    require(preflight["blockers"] == [] and preflight["model"] == pilot.MODEL, "invalid execution preflight/model")
    require(report["mode"] == "review_only" and report["phase2"] is False, "not a REVIEW-only execution")
    budget = report["campaign_budget"]
    require(budget["logical_query_limit"] == pilot.POLICY["max_logical_queries"]
            and budget["task_query_limit"] == pilot.POLICY["max_queries_per_seed"]
            and budget["tasks_planned"] == 9, "execution campaign budget mismatch")
    results = report["results"]
    ids = [row["instance_id"] for row in rows if row["eligible"]]
    require(isinstance(results, list) and len(results) == len(ids)
            and [result["instance_id"] for result in results] == ids,
            "incomplete/malformed results: all nine eligible tasks required, including failures; no filtering")
    phases = {}
    for result in results:
        iid = result["instance_id"]
        require(_json(output / iid / "result.json", audit) == result, "result/report mismatch")
        phases[iid] = _phase(bundle, output, manifest, result, audit)
    require(budget["tasks_processed"] == 9 and budget["tasks_remaining"] == 0, "incomplete campaign counts")
    require(budget["logical_queries_used"] == sum(p["logical_model_queries"] for p in phases.values()),
            "campaign query accounting mismatch")
    return {"bundle": bundle, "manifest": manifest, "rows": rows, "preflight": preflight,
            "report": report, "phases": phases, "results": dict(zip(ids, results))}


def _phase(bundle, output, manifest, result, audit):
    iid = result["instance_id"]
    seed = bundle / "seeds" / iid
    require(result["A_sha256"] == digest(read_regular(seed / "A.patch")), "execution A hash mismatch")
    config = read_json(seed / "native-config.json")
    effective = pilot.effective_model_config(config, pilot.frozen_model_overrides(bundle, manifest))
    require(_json(output / iid / "effective-model-config.json", audit) == effective,
            "effective model config differs from frozen native configuration/generation kwargs")
    trajectory = _json(output / iid / "review.traj.json", audit)
    require(trajectory["instance_id"] == iid, "review trajectory task mismatch")
    context = read_json(seed / "review-context.json")
    require(trajectory["messages"][:len(context)] == context, "execution context prefix mismatch")
    accounting = result["accounting"]
    queries = accounting["logical_model_queries"]
    require(type(queries) is int and 0 <= queries <= pilot.POLICY["max_queries_per_seed"], "invalid review query count")
    budget = result["task_budget_summary"]
    require(budget["logical_query_limit"] == pilot.POLICY["max_queries_per_seed"]
            and budget["finalization_slots"] == pilot.POLICY["finalization_queries"]
            and budget["logical_queries_used"] == queries, "execution task budget mismatch")
    phase = phase_metrics(trajectory["messages"][len(context):], logical_queries=queries,
                          elapsed_seconds=accounting.get("elapsed_seconds"))
    for key, value in phase.items():
        require(accounting.get(key) == value, "response accounting/trajectory mismatch: " + key)
    # The persisted accounting copy may precede failure diagnostics finalization;
    # response metrics, unlike those diagnostics, must always agree.
    saved = _json(output / iid / "accounting.json", audit)
    require(all(saved.get(key) == value for key, value in phase.items()), "persisted response accounting mismatch")
    require(accounting["actual_usage_priced_cost_usd"] == phase["cost_usd"], "actual response pricing mismatch")
    return phase


def _quota_identity(preflight):
    """Match the declared shared gate, not time-dependent consumption snapshots."""
    quota = preflight.get("shared_quota")
    keys = ("ledger", "version", "scope", "window", "allowance", "min_interval_seconds")
    require(isinstance(quota, dict) and all(key in quota for key in keys),
            "missing execution shared quota identity/policy")
    return {key: quota[key] for key in keys}


def _match(fresh, history):
    left, right = fresh["manifest"], history["manifest"]
    def common_artifacts(manifest):
        return {name: meta for name, meta in manifest["artifacts"].items()
                if name != pilot.MODE_ARTIFACT and not name.endswith("/review-context.json")}
    require(common_artifacts(left) == common_artifacts(right),
            "paired frozen artifacts differ beyond review mode/context")
    for key in ("manifest_source", "manifest_sha256", "source_hashes", "source_identity", "policy_sha256"):
        require(left[key] == right[key], "paired bundle mismatch: " + key)
    require(fresh["rows"] == history["rows"], "paired selected A/cohort mismatch")
    require(read_regular(fresh["bundle"] / "cohort.json") == read_regular(history["bundle"] / "cohort.json"),
            "paired cohort mismatch")
    require(pilot.frozen_model_overrides(fresh["bundle"], left)
            == pilot.frozen_model_overrides(history["bundle"], right), "paired generation override mismatch")
    # These are actual external execution conditions, not phase usage or prices.
    for key in ("bounds", "model", "images", "retry_settings", "prepared_manifest_sha256"):
        require(key in fresh["preflight"] and fresh["preflight"][key] == history["preflight"].get(key),
                "paired execution runtime mismatch: " + key)
    require(_quota_identity(fresh["preflight"]) == _quota_identity(history["preflight"]),
            "paired execution shared quota identity/policy mismatch")
    for iid in fresh["phases"]:
        for name in ("A.patch", "original.traj.json", "prediction.json", "native-config.json"):
            require(read_regular(fresh["bundle"] / "seeds" / iid / name)
                    == read_regular(history["bundle"] / "seeds" / iid / name), "paired A/native config mismatch")
        require(fresh["results"][iid]["image_id"] == history["results"][iid]["image_id"]
                == fresh["preflight"]["images"][iid], "paired task image mismatch")


def _cache_input(prefix, phase, mode):
    return {"prefix": prefix, "phases": {mode: phase}, "rates": None,
            "eligible_prefix_tokens": {mode: [0 if mode == "fresh" else None] * len(phase["responses"])},
            "eligibility_provenance": None,
            "operator_action": "Save this object as fresh input; supply explicit USD/million rates, provenance and one eligible replayed-A token count E per response (not character counts); optional cached_eligible_tokens overlap. Run study.py cache --input INPUT --output NEW.json. Do not sum standalone arms."}


def compare(fresh_bundle, history_bundle, *, fresh_execution=None, history_execution=None):
    audit = {}
    fresh = _load(fresh_bundle, "fresh", fresh_execution, audit)
    history = _load(history_bundle, "history", history_execution, audit)
    _match(fresh, history)
    tasks = []
    prefixes = []
    for iid, fresh_phase in fresh["phases"].items():
        prefix = trajectory_metrics(read_json(fresh["bundle"] / "seeds" / iid / "original.traj.json"))
        history_phase = history["phases"][iid]
        prefixes.append(prefix)
        tasks.append({"instance_id": iid, "original_A": prefix,
                      "original_A_cache_coverage": historical_cache_hit_rate(prefix),
                      "additional": {"fresh": fresh_phase, "history": history_phase},
                      "structural_outcomes": {mode: arm["results"][iid] for mode, arm in
                                              (("fresh", fresh), ("history", history))},
                      "standalone": {"fresh": _combine([prefix, fresh_phase]),
                                     "history": _combine([prefix, history_phase])},
                      "cache_model_inputs": {mode: _cache_input(prefix, phase, mode) for mode, phase in
                                             (("fresh", fresh_phase), ("history", history_phase))}})
    a = _combine(prefixes)
    f, h = list(fresh["phases"].values()), list(history["phases"].values())
    return {"schema": 1, "experiment": "fresh_vs_history_retaining_review", "semantic_grades": False,
            "eligible_tasks": len(tasks), "tasks": tasks,
            "ineligible_tasks": [row for row in fresh["rows"] if not row["eligible"]],
            "actual_response_pricing": {"original_A_shared_once": a,
                "additional_fresh": _combine(f), "additional_history": _combine(h),
                "standalone_A_plus_fresh": _combine([*prefixes, *f]),
                "standalone_A_plus_history": _combine([*prefixes, *h]),
                "shared_A_plus_both_reviews": _combine([*prefixes, *f, *h])},
            "cache_models": {"status": "pending_explicit_token_eligibility_provenance_and_rates",
                "note": "No fabricated cache savings. History retention does not guarantee a cache hit after new session/system replacement/provider TTL. Historical A rates use only paired reported input/cache responses. Actual response usage/prices are unchanged. Modeled scenarios are separate counterfactuals at 0%, historical r, 100% on explicit E only; never discount all prompt tokens."},
            "input_artifact_audit": audit,
            "configuration": {"source_identity": fresh["manifest"]["source_identity"], "policy": pilot.POLICY,
                "frozen_generation_overrides": pilot.frozen_model_overrides(fresh["bundle"], fresh["manifest"]),
                "modes": ["fresh", "history"], "shared_quota_identity": _quota_identity(fresh["preflight"]),
                "runtime": {key: fresh["preflight"][key] for key in
                    ("bounds", "model", "images", "retry_settings", "prepared_manifest_sha256")}},
            "note": "All nine eligible tasks, including failures, are retained. Structural outcomes are not semantic grades. A is shared once in combined response pricing, once per standalone policy. No invoice/retry reconciliation or financial hard guard; unknown usage/pricing remains unknown."}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh-bundle", required=True)
    parser.add_argument("--history-bundle", required=True)
    parser.add_argument("--fresh-execution", help="explicit execution directory when a bundle has multiple runs")
    parser.add_argument("--history-execution")
    parser.add_argument("--output", required=True, help="new JSON under baseline runs/ or .runtime/")
    args = parser.parse_args(argv)
    output = runtime_path(args.output)
    outside_prepared(output, runtime_path(".runtime/prepared"))
    require(not output.exists(), "fresh comparison output required")
    for bundle in (args.fresh_bundle, args.history_bundle):
        root = runtime_path(bundle)
        require(not output.is_relative_to(root) and not root.is_relative_to(output), "comparison output/bundle overlap")
    result = compare(args.fresh_bundle, args.history_bundle,
                     fresh_execution=args.fresh_execution, history_execution=args.history_execution)
    output.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_new(output, json_bytes(result))
    print(str(output))
    return 0
