"""Offline, data-only ingestion of supported REVIEW archives for sparse repair.

Archived source fingerprints identify a supported producer, not semantic trust.
No archived Python is imported/executed, and pilot.load_bundle is never called.
Only the new consumer is bound to current source bytes. Reproductions remain
untrusted/model_assessed; the original REVIEW repair_authorized:false is retained.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
import math
import re

from . import pilot
from .common import (BASE, baseline, digest, fingerprint, is_sha256, json_bytes,
                     outside_prepared, parse_json, read_regular,
                     reject_hidden_fields, require, runtime_path)
from .history import validate_initial_task
from .metrics import _combine, phase_metrics
from .pilot_policy import terminal_counts
from .pilot_review import _quota_clock_events, parse_candidate, structural_gate
from .seeds import _prediction, validate_native_seed

# Historical producer identity, deliberately NOT compared with current study.py
# (or any other current producer source). Adding a producer requires inspection.
PRODUCER_SOURCES = (
    "baseline.py", "baseline_budget.py", "free_tier_model.py", "quota.py",
    "research/common.py", "research/history.py", "research/seeds.py",
    "research/metrics.py", "research/mini_agent.py", "research/pilot.py",
    "research/pilot_runtime.py", "research/pilot_review.py", "research/pilot_policy.py",
    "research/pilot_investigation.py", "research/review_context.py",
    "research/review_compare.py", "research/cache_model.py", "research/study.py",
)
SUPPORTED_PRODUCERS = {"93c105a96565ee50eee6ae1ea514534341797fcff47c483e2588b95e1563ee9c"}
PRODUCER_POLICY = "5ee6d18699895b00f12872fcb076e6bd92c348673780b686515df4ea7fbbee4b"
CONSUMER_SOURCES = PRODUCER_SOURCES + (
    "research/contracts.py", "research/native_adapter.py", "research/evidence.py",
    "research/controller.py", "research/repair_archive.py", "research/repair_native.py",
    "research/repair_sandbox.py", "research/conditional_repair.py", "research/repair.py",
    "research/repair_grading.py", "evaluate.py",
)
POLICY = {
    "schema": 2, "experiment": "sparse_archived_review_repair",
    "submission_policy": "native_submission_no_post_checks",
    "post_submission_checks": 0,
    "selection": "exact native Submitted text; changed submissions select B, including empty/invalid text; no submission keeps A",
    "routing": "accepted_for_repair only after consistent native candidate and two restored A replays; all other rows keep A or missing",
    "semantic_assessment": "model_assessed", "trusted_semantic_oracle": False,
    "original_review_repair_authorized": False, "new_review_queries": 0,
    "new_grading_calls": 0, "settings": "explicit repair settings shared by both arms; no reviewer override inheritance",
}
SEED_FILES = ("A.patch", "original.traj.json", "native-config.json", "prediction.json")
REVIEW_SEED_FILES = SEED_FILES + ("review-context.json",)
TASK_FILES = ("result.json", "candidate.json", "replays.json", "checks.json",
              "review.traj.json", "accounting.json", "effective-model-config.json",
              "failure-checkpoint.json", "failure-diagnostics.json", "dispatch-events.json", "clock-events.json")
DIAGNOSTICS = ("runtime_error", "failure_stage", "failure_scope", "failure_code",
               "failure_replay_index", "rejection_reason", "accounting_error",
               "campaign_stop_required", "finalization_errors", "quota_clock_error")


def source_identity() -> dict:
    """Hash a static full consumer set; no manifest-selected source paths.

    Integration modules need not exist at import time; freezing requires them.
    """
    return {"mini": pilot.code_identity(), "baseline": {
        name: digest(read_regular(BASE / name)) for name in CONSUMER_SOURCES}}


def validate_settings(settings, ids=None) -> dict:
    require(isinstance(settings, dict) and set(settings) == {
        "query_limit", "model_overrides"}, "settings require exactly query_limit/model_overrides")
    require(type(settings["query_limit"]) is int and settings["query_limit"] > 0,
            "query_limit must be a positive integer")
    overrides = pilot.validate_model_overrides(settings["model_overrides"])
    return deepcopy(dict(query_limit=settings["query_limit"], model_overrides=overrides))


def _meta(raw):
    return {"sha256": digest(raw), "bytes": len(raw)}


def _name(name):
    require(isinstance(name, str) and name and "\\" not in name and ":" not in name
            and not PurePosixPath(name).is_absolute() and ".." not in PurePosixPath(name).parts
            and str(PurePosixPath(name)) == name, "unsafe artifact name")
    return name


class _Reader:
    def __init__(self):
        self.raws = {}
        self.audit = {}

    def raw(self, path):
        path = runtime_path(path)
        if path not in self.raws:
            self.raws[path] = read_regular(path)
            self.audit[str(path)] = _meta(self.raws[path])
        return self.raws[path]

    def json(self, path):
        return parse_json(self.raw(path))


def _mapped(value):
    require(isinstance(value, str), "unsupported archive path")
    text = value.replace("\\", "/")
    if text.startswith(("runs/", ".runtime/")):
        return runtime_path(text)
    if Path(text).is_absolute() and Path(text).is_relative_to(BASE):
        return runtime_path(text)
    marker = "swebench_lite_baseline/"
    require(text.count(marker) == 1, "unsupported archive path")
    return runtime_path(text.split(marker)[1])


def _producer(manifest):
    require(manifest.get("schema") == 1 and manifest.get("mode") == "offline_prepared"
            and manifest.get("new_model_calls") == 0 and manifest.get("runtime_verified") is False
            and manifest.get("full_pair_driver_ready") is False, "unsupported producer schema")
    identity = manifest["source_identity"]
    require(set(identity) == {"mini", "baseline"}
            and set(identity["baseline"]) == set(PRODUCER_SOURCES)
            and all(is_sha256(v) for v in identity["baseline"].values())
            and fingerprint(identity["baseline"]) in SUPPORTED_PRODUCERS,
            "unsupported archived producer fingerprint/source set")
    require(identity["mini"] == pilot.code_identity(), "unsupported Mini source identity")
    require(manifest["policy_sha256"] == PRODUCER_POLICY
            and fingerprint(pilot.POLICY) == PRODUCER_POLICY, "unsupported producer POLICY")


def _input(reader, bundle):
    manifest = reader.json(bundle / "manifest.json")
    _producer(manifest)
    artifacts = manifest["artifacts"]
    require(isinstance(artifacts, dict), "invalid artifact inventory")
    for name, meta in artifacts.items():
        require(meta == _meta(reader.raw(bundle / _name(name))), "review artifact hash mismatch")
    require(reader.json(bundle / "policy.json") == pilot.POLICY, "producer POLICY mismatch")
    mode = reader.json(bundle / pilot.MODE_ARTIFACT)
    require(mode == {"mode": manifest["review_context"]} and mode["mode"] in pilot.MODES,
            "review context mode mismatch")
    overrides = pilot.validate_model_overrides(reader.json(bundle / pilot.RUN_MODEL_OVERRIDES))
    cohort = reader.json(bundle / "cohort.json")
    ids = baseline.validate_cohort(cohort)
    rows = reader.json(bundle / "cohort-status.json")
    require(isinstance(rows, list) and [r["instance_id"] for r in rows] == list(ids), "review cohort mismatch")
    require(all(type(r["eligible"]) is bool and r.get("runtime_verified") is False for r in rows), "invalid cohort eligibility")
    require(manifest["cohort_count"] == len(rows) and manifest["eligible_count"] == sum(r["eligible"] for r in rows)
            and manifest["eligible_count"] <= pilot.POLICY["max_eligible_seeds"], "review cohort counts mismatch")
    required = {"policy.json", "cohort.json", "cohort-status.json", pilot.MODE_ARTIFACT, pilot.RUN_MODEL_OVERRIDES}
    for row in rows:
        if not row["eligible"]:
            continue
        iid = row["instance_id"]
        require(type(row["selected_attempt"]) is int and row["selected_attempt"] >= 0
                and row["reason"] is None, "invalid selected A row")
        seed = bundle / "seeds" / iid
        required.update(f"seeds/{iid}/{name}" for name in REVIEW_SEED_FILES)
        trajectory = reader.json(seed / "original.traj.json")
        patch = reader.raw(seed / "A.patch").decode("utf-8")
        require(patch.strip() and trajectory["info"]["submission"] == patch, "A/trajectory mismatch")
        require(reader.json(seed / "native-config.json") == trajectory["info"]["config"], "native config mismatch")
        prediction = reader.json(seed / "prediction.json")
        require(prediction == {"instance_id": iid, "model_name_or_path": pilot.MODEL, "model_patch": patch}, "A/prediction mismatch")
        require(reader.raw(seed / "review-context.json") == json_bytes(pilot.initial_context(trajectory, patch, mode["mode"])),
                "review context differs from selected A")
    require(set(artifacts) == required, "review inventory must contain the required exact artifact set")
    return manifest, rows, cohort, overrides


def _original_accounting(archive):
    """Reporting-only projection of ALL original attempts, never grading labels.

    These metrics come from the hash-bound historical evaluation manifest, not a
    new raw-trajectory audit. Missing initial attempts remain unknown, not free.
    """
    attempts = []
    for iid, task in archive['tasks'].items():
        for index, attempt in enumerate(task['attempts']):
            messages = [{'role': 'assistant', 'extra': {
                'cost_known': response.get('cost_known'), 'cost_usd': response.get('cost_usd'),
                'response': {'usage': response.get('usage', {})}}}
                for response in attempt.get('responses', [])]
            phase = phase_metrics(messages, logical_queries=attempt.get('logical_model_calls'))
            if attempt.get('cost_known') is not True:
                phase.update(cost_known=False, cost_usd=None)
            phase['known_cost_subtotal_usd'] = attempt.get('known_cost_subtotal_usd')
            attempts.append({'instance_id': iid, 'attempt': index, 'metrics': phase})
    aggregate = _combine([a['metrics'] for a in attempts])
    subtotals = [a['metrics']['known_cost_subtotal_usd'] for a in attempts
                 if a['metrics']['known_cost_subtotal_usd'] is not None]
    aggregate['known_cost_subtotal_usd'] = sum(subtotals) if subtotals else None
    return {'provenance': 'reported response metrics from hash-bound original manifest; not a new trajectory audit',
            'attempts': attempts, 'aggregate': aggregate}


def _source_audit(reader, bundle, manifest, rows):
    # Evaluation manifest is hash-checked as opaque bytes. Only this explicit
    # selection/path projection is retained; no labels/grades enter routing.
    path = _mapped(manifest["manifest_source"])
    raw = reader.raw(path)
    require(digest(raw) == manifest["manifest_sha256"], "original manifest hash mismatch")
    archive = parse_json(raw)
    require(set(archive["tasks"]) == {r["instance_id"] for r in rows}, "original manifest cohort mismatch")
    expected = {}
    for source in archive["sources"]:
        if source.get("sha256") and "/runs/" in source["path"].replace("\\", "/"):
            key = str(_mapped(source["path"]).relative_to(BASE))
            require(key not in expected or expected[key] == source["sha256"], "conflicting source hashes")
            expected[key] = source["sha256"]
    hashes, selected = {}, {}
    for row in rows:
        iid = row["instance_id"]
        task = archive["tasks"][iid]
        require(task.get("selected_attempt") == row["selected_attempt"], "selected attempt mismatch")
        if not row["eligible"]:
            continue
        attempt = task["attempts"][row["selected_attempt"]]
        paths = {name: _mapped(attempt[key]) for name, key in (
            ("original.traj.json", "trajectory_source"), ("preds.json", "prediction_source"))}
        for name, source in paths.items():
            source_raw = reader.raw(source)
            key = str(source.relative_to(BASE))
            require(expected.get(key) == digest(source_raw), "original source hash mismatch")
            hashes[key] = digest(source_raw)
            if name == "original.traj.json":
                require(source_raw == reader.raw(bundle / "seeds" / iid / name), "original selected A differs")
            else:
                prediction = _prediction(parse_json(source_raw), iid)
                require(prediction == reader.json(bundle / "seeds" / iid / "prediction.json"), "original prediction differs")
        selected[iid] = {name: str(p.relative_to(BASE)) for name, p in paths.items()}
    require(hashes == manifest["source_hashes"], "original source provenance mismatch")
    return {"manifest": {"path": str(path.relative_to(BASE)), **_meta(raw)}, "selected": selected,
            "original_accounting": _original_accounting(archive),
            "source_hashes": hashes, "producer_identity": manifest["source_identity"],
            "historical_mini_source_identity": manifest["historical_mini_source_identity"]}


def _ok(check):
    return (type(check.get("returncode")) is int and check["returncode"] == 0
            and check.get("command_completed", True) is True and not check.get("exception_info")
            and check.get("output_truncated", False) is False)


def _checks(checks, candidate, replays, base, patch):
    """Bind successful archived evidence to independent, cleaned restored A boxes."""
    require(isinstance(checks, list) and all(isinstance(c, dict) for c in checks), "invalid checks")
    for stage, index in [("review", None)] + [("replay", n) for n in range(1, len(replays) + 1)]:
        group = [c for c in checks if c.get("source_stage") == stage and c.get("replay_index") == index]
        def kind(name):
            return [c for c in group if c.get("kind") == name]
        require(kind("container_start") and all(_ok(c) for c in kind("container_start")), "container start not verified")
        require(kind("container_mount_check") and all(_ok(c) and parse_json(c["output"]) == []
                for c in kind("container_mount_check")), "unsafe isolation")
        require(kind("cleanup") and all(_ok(c) and c.get("cleanup_succeeded") is True for c in kind("cleanup")), "unsafe cleanup")
        restores = kind("base_restoration")
        require(len(restores) == 1 and restores[0]["expected_base"] == restores[0]["restored_head"] == base,
                "restored base mismatch")
        setups = kind("setup")
        require(setups and all(_ok(c) for c in setups), "setup error")
        def argv_ends(suffix):
            return [c for c in setups if c.get("argv", [])[-len(suffix):] == suffix]
        require(any(c["output"].split() == [digest(patch), "/tmp/pilot-A.patch"]
                    for c in argv_ends(["sha256sum", "/tmp/pilot-A.patch"])), "restored A hash mismatch")
        require(argv_ends(["apply", "--check", "/tmp/pilot-A.patch"])
                and argv_ends(["apply", "/tmp/pilot-A.patch"]), "A apply checks missing")
        # The producer chmods the entire source read-only, which also removes
        # executable bits. Ignore only the index-line executable mode; never
        # normalize hunks, paths, content or explicit mode-change records.
        def diff_content(text):
            return re.sub(r"(?m)^(index [0-9a-f]+\.\.[0-9a-f]+) 100(?:644|755)$", r"\1", text)
        require(any(diff_content(c["output"]) == diff_content(patch.decode())
                    for c in argv_ends(["diff", "--binary", "HEAD"])), "restored A diff mismatch")
        require(not any(c.get("health_reason_code") or c.get("reason_code") in {
            "command_timeout", "host_timeout", "command_execution_unconfirmed", "command_collection_error"} for c in group), "unresolved command fault")
        if stage != "replay":
            continue
        replay = replays[index - 1]
        require(replay["replay_index"] == index and replay.get("status") == replay.get("replay_status") == "reproduced_candidate",
                "replay status mismatch")
        require(len(kind("cleanup")) == 1 and kind("cleanup")[0]["output"].strip() == replay["restore_id"], "replay restore ID mismatch")
        citation = replay["citation_check"]
        require(citation == {"path": candidate["citation"]["path"], "lines": candidate["citation"]["lines"],
                             "evidence_found": True, "reason_code": "citation_matched", "semantic_assessment": "model_assessed"}, "replay citation mismatch")
        first, last = map(int, candidate["citation"]["lines"].split("-"))
        require(last <= first + 100, "citation range too large")
        citation_checks = [c for c in setups if c.get("argv", [])[-4:] == [candidate["citation"]["path"], str(first), str(last), candidate["citation"]["evidence"]]]
        require(len(citation_checks) == 1 and parse_json(citation_checks[0]["output"]) == {
            "evidence_found": True, "reason_code": "citation_matched"}, "citation/checks mismatch")
        hashes = argv_ends(["sha256sum", "/tmp/pilot-repro.py"])
        require(len(hashes) == 2 and all(c["output"].split() == [digest(candidate["script"].encode()), "/tmp/pilot-repro.py"] for c in hashes), "script hashes/checks mismatch")
        commands = [c for c in group if c.get("kind") == "untrusted_command"
                    and c.get("command") == "PYTHONPATH=/testbed python -B /tmp/pilot-repro.py"]
        command_fields = ("output", "returncode", "exception_info", "output_truncated", "command_completed",
                          "reason_code", "containment_source", "health_reason_code", "extra", "elapsed_seconds")
        require(len(commands) == 1 and all(k in commands[0] and k in replay and commands[0][k] == replay[k]
                                           for k in command_fields), "replay output/checks mismatch")


def _amount_equal(left, right):
    # Native response accumulation can differ by one floating-point ULP from
    # summing saved messages. Never coerce unknown costs to zero.
    if left is None or right is None:
        return left is right
    return (type(left) in (int, float) and type(right) in (int, float)
            and math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12))


def _metrics_equal(saved, phase):
    return all(_amount_equal(saved.get(k), v) if k in ("cost_usd", "known_cost_subtotal_usd")
               else saved.get(k) == v for k, v in phase.items())


def _accepted_accounting(accounting, events, clocks, queries):
    """Reservation linkage is not inferred from shared-ledger deltas or costs."""
    require(isinstance(events, list) and len(events) % 2 == 0, "incomplete accepted dispatch accounting")
    physical = accounting["physical_gate_counters"]
    before, after = physical["before"], physical["after"]
    keys = ("reservations", "responses", "errors")
    for snapshot in (before, after):
        require(isinstance(snapshot, dict) and all(type(snapshot.get(k)) is int and snapshot[k] >= 0 for k in keys)
                and snapshot["reservations"] >= snapshot["responses"] + snapshot["errors"], "invalid ledger snapshot")
    delta = {k: after[k] - before[k] for k in keys}
    require(physical["delta"] == delta and all(delta[k] >= accounting["pilot_dispatch_counters"][k] for k in keys), "ledger accounting mismatch")
    query, attempt, reservation, responded = 1, 0, before["reservations"], False
    responses = 0
    for start, outcome in zip(events[::2], events[1::2]):
        if responded:
            query, attempt, responded = query + 1, 0, False
        require(start.get("event") == "reservation" and all(type(start.get(k)) is int and start[k] > 0
                for k in ("query_index", "attempt_number", "reservation")), "invalid dispatch reservation")
        require(start["query_index"] == query <= queries and start["attempt_number"] == attempt + 1
                and reservation < start["reservation"] <= after["reservations"]
                and all(outcome.get(k) == start[k] for k in ("query_index", "attempt_number", "reservation")), "dispatch reservation linkage mismatch")
        require(outcome.get("event") in ("response", "error"), "missing dispatch outcome")
        responded = outcome["event"] == "response"
        responses += responded
        attempt, reservation = start["attempt_number"], start["reservation"]
    require(responses == queries and (queries == 0 or responded and query == queries), "accepted dispatch/query mismatch")
    cleaned, complete = _quota_clock_events(SimpleNamespace(_pilot_clock_events=clocks))
    require(complete and cleaned == clocks and not any(c["event"] == "clock_error" for c in clocks), "unresolved quota clock fault")
    summary = accounting["quota_clock_summary"]
    require(summary["telemetry_complete"] is True and summary["errors"] == 0
            and summary["recoveries"] == len(clocks), "quota clock accounting mismatch")


def _phase(reader, bundle, execution, manifest, overrides, result, task):
    iid = result["instance_id"]
    directory, seed = execution / iid, bundle / "seeds" / iid
    data = {name: reader.json(directory / name) for name in TASK_FILES}
    require(data["result.json"] == result, "per-task/report mismatch")
    require(data["candidate.json"] == result["candidate"] and data["replays.json"] == result["replays"], "candidate/replays/result mismatch")
    for name in ("failure-checkpoint.json", "failure-diagnostics.json"):
        require(data[name] == {k: result[k] for k in DIAGNOSTICS}, "diagnostics/result mismatch")
    patch = reader.raw(seed / "A.patch")
    require(result["A_sha256"] == digest(patch), "execution A hash mismatch")
    config = reader.json(seed / "native-config.json")
    require(data["effective-model-config.json"] == pilot.effective_model_config(config, overrides), "review effective config mismatch")
    trajectory = data["review.traj.json"]
    require(trajectory["instance_id"] == iid and trajectory["info"].get("pilot_review_only") is True, "review trajectory identity mismatch")
    context = reader.json(seed / "review-context.json")
    messages = trajectory["messages"]
    require(messages[:len(context)] == context, "review trajectory context prefix mismatch")
    accounting = result["accounting"]
    queries = accounting["logical_model_queries"]
    fault = any(result.get(k) for k in DIAGNOSTICS)
    require((type(queries) is int and 0 <= queries <= pilot.POLICY["max_queries_per_seed"])
            or (queries is None and fault), "invalid review query accounting")
    budget = result["task_budget_summary"]
    require(budget["logical_query_limit"] == 30 and budget["finalization_slots"] == 3
            and budget["logical_queries_used"] == queries
            and budget["logical_queries_remaining"] == (None if queries is None else 30 - queries),
            "task budget mismatch")
    phase = phase_metrics(messages[len(context):], logical_queries=queries, elapsed_seconds=accounting.get("elapsed_seconds"))
    for saved in (accounting, data["accounting.json"]):
        require(_metrics_equal(saved, phase), "review response accounting mismatch")
    require(_amount_equal(accounting["actual_usage_priced_cost_usd"], phase["cost_usd"]), "review actual pricing mismatch")
    events = data["dispatch-events.json"]
    if events is None:
        require(fault and accounting["pilot_dispatch_counters"] == dict.fromkeys(("reservations", "responses", "errors")),
                "missing dispatch accounting without explicit fault")
    else:
        require(isinstance(events, list) and all(isinstance(e, dict) for e in events), "invalid dispatch accounting")
        counters = {key: sum(e.get("event") == label for e in events)
                    for key, label in (("reservations", "reservation"), ("responses", "response"), ("errors", "error"))}
        require(accounting["pilot_dispatch_counters"] == counters, "dispatch accounting mismatch")
        if not fault:
            require(counters["reservations"] == counters["responses"] + counters["errors"], "incomplete dispatch accounting")
    candidate = result["candidate"]
    raw_candidate = None
    if candidate["decision"] in ("candidate", "abstain"):
        require(messages[-1]["role"] == "exit", "missing native review exit")
        raw_candidate = parse_candidate(messages[-1]["extra"])
        enriched = {k: v for k, v in candidate.items() if k not in ("stop_reason", "submission_query_index")}
        require(raw_candidate == enriched and trajectory["info"]["exit_status"] == "Submitted"
                and parse_candidate(trajectory["info"]) == raw_candidate
                and parse_json(trajectory["info"]["submission"]) == raw_candidate
                and parse_json(messages[-1]["content"]) == raw_candidate,
                "native exit/candidate mismatch")
    gate = structural_gate(candidate, result["replays"])
    require(result["gate"] == gate, "archived structural gate mismatch")
    accepted = gate["structural_gate_passed"] and not fault
    if accepted:
        require(phase["response_accounting_complete"] and not accounting.get("accounting_error"), "incomplete accepted accounting")
        require(result["stop_reason"] == result["review_stop_reason"] == result["submission_stop_reason"] == "candidate_submitted", "accepted stop reason mismatch")
        require(trajectory["info"]["model_stats"]["api_calls"] == queries, "native review query mismatch")
        require(trajectory["info"]["config"]["model"] == data["effective-model-config.json"]
                and trajectory["info"]["config"]["model_type"] == config["model_type"], "native review model config mismatch")
        sandbox = trajectory["info"]["pilot_sandbox"]
        require(sandbox["image_id"] == result["image_id"], "review sandbox image mismatch")
        review_checks = [{k: v for k, v in c.items() if k not in ("source_stage", "replay_index")}
                         for c in data["checks.json"] if c.get("source_stage") == "review"]
        require(sandbox["checks"] == review_checks, "native sandbox/checks mismatch")
        _accepted_accounting(accounting, events, data["clock-events.json"], queries)
        require(all(r["image_id"] == result["image_id"] for r in result["replays"]), "replay image mismatch")
        _checks(data["checks.json"], raw_candidate, result["replays"], task["base_commit"], patch)
        require(reader.raw(directory / "reproduction.py") == raw_candidate["script"].encode(), "reproduction artifact mismatch")
    reason = ("accepted_for_repair" if accepted else "review_fault_keep_A" if fault else
              "abstention_keep_A" if candidate["decision"] == "abstain" else "not_reproduced_keep_A")
    return phase, accepted, reason, {"candidate": raw_candidate, "replays": result["replays"]} if accepted else None


def _campaign(reader, bundle, execution, manifest, rows, overrides, tasks, prepared_hash):
    preflight = reader.json(execution / "preflight.json")
    report = reader.json(execution / "results.json")
    require(preflight["blockers"] == [] and preflight["model"] == pilot.MODEL
            and preflight["review_context"] == manifest["review_context"]
            and preflight["frozen_model_overrides"] == overrides
            and preflight["prepared_manifest_sha256"] == prepared_hash, "invalid archived preflight")
    require(report["mode"] == "review_only" and report["phase2"] is False
            and report["full_pair_driver_ready"] is False, "not REVIEW-only")
    ids = [r["instance_id"] for r in rows if r["eligible"]]
    require(set(preflight["images"]) == set(ids) and all(re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in preflight["images"].values()), "preflight image identity mismatch")
    results = report["results"]
    require(isinstance(results, list) and [r["instance_id"] for r in results] == ids[:len(results)]
            and len(results) <= len(ids), "campaign results must be an unfiltered cohort prefix")
    phases, routing = {}, {}
    for result in results:
        iid = result["instance_id"]
        require(result["image_id"] == preflight["images"][iid], "task image mismatch")
        phase, accepted, reason, evidence = _phase(reader, bundle, execution, manifest, overrides, result, tasks[iid])
        phases[iid] = phase
        routing[iid] = (accepted, reason, evidence)
    budget = report["campaign_budget"]
    counts = [p["logical_model_queries"] for p in phases.values()]
    used = sum(counts) if all(v is not None for v in counts) else None
    require(budget["logical_query_limit"] == 270 and budget["task_query_limit"] == 30
            and budget["tasks_planned"] == len(ids) and budget["tasks_processed"] == len(results)
            and budget["tasks_remaining"] == len(ids) - len(results)
            and budget["logical_queries_used"] == used
            and budget["logical_queries_remaining"] == (None if used is None else 270 - used),
            "campaign budget/count mismatch")
    require(len(results) == len(ids) or report["termination_reason"] != "completed_all_eligible", "partial campaign claims completion")
    require(report["terminal_counts"] == terminal_counts(results), "campaign terminal counts mismatch")
    amounts = [p["cost_usd"] for p in phases.values()]
    total = sum(amounts) if all(v is not None for v in amounts) else None
    require(_amount_equal(report["actual_usage_priced_cost_usd"], total), "campaign report cost mismatch")
    for key in ("reservations", "responses", "errors"):
        values = [r["accounting"]["pilot_dispatch_counters"][key] for r in results]
        total = sum(values) if all(v is not None for v in values) else None
        require(budget["pilot_dispatch_counters"][key] == total, "campaign dispatch mismatch")
    require(budget["termination_reason"] == report["termination_reason"], "campaign termination mismatch")
    for key in ("inspection_phase_queries", "submission_only_phase_queries"):
        values = [r["task_budget_summary"][key] for r in results]
        total = sum(values) if all(type(v) is int for v in values) else None
        require(budget[key] == total, "campaign phase query mismatch")
    return preflight, report, phases, routing


def _tasks(reader, prepared, cohort):
    checked = baseline.validate_prepared(prepared, cohort)
    raw = reader.raw(prepared / "manifest.json")
    require(parse_json(raw) == checked, "prepared manifest changed during ingestion")
    tasks, shards = {}, {}
    for shard in baseline.SHARDS:
        data = reader.raw(prepared / shard / "test.jsonl")
        require(digest(data) == checked["shards"][shard]["sha256"], "prepared shard changed during ingestion")
        shards[shard] = [parse_json(line) for line in data.splitlines()]
        for task in shards[shard]:
            require(set(task) == set(baseline.SAFE_FIELDS), "unsafe prepared task fields")
            reject_hidden_fields(task)
            tasks[task["instance_id"]] = task
    require(baseline.prepare_rows(list(tasks.values()), cohort) == shards, "prepared task cohort mismatch")
    return tasks, digest(raw)


def _rows(reader, bundle, source_rows, cohort, tasks, preflight, phases, routing):
    expected = baseline.validate_cohort(cohort)
    rows = []
    for source in source_rows:
        iid = source["instance_id"]
        eligible = source["eligible"]
        accepted, reason, evidence = routing.get(iid, (False, "missing_review_keep_A" if eligible else "missing_selected_A", None))
        patch_hash = None
        if eligible:
            seed = bundle / "seeds" / iid
            trajectory = reader.json(seed / "original.traj.json")
            validate_native_seed(trajectory, reader.json(seed / "prediction.json"), tasks[iid])
            validate_initial_task(trajectory, tasks[iid])
            patch_hash = digest(reader.raw(seed / "A.patch"))
        rows.append({"instance_id": iid, "eligible": eligible, "repair_eligible": accepted,
                     "routing_reason": reason, "A_sha256": patch_hash,
                     "image_id": preflight["images"].get(iid) if eligible else None,
                     "base_commit": expected[iid]["base_commit"], "review_metrics": phases.get(iid)})
    return rows


def prepare(review_bundle, review_execution, output, prepared_dir, settings) -> dict:
    """Validate ALL inputs before creating a new self-contained runtime bundle."""
    bundle, execution, output, prepared = map(runtime_path, (review_bundle, review_execution, output, prepared_dir))
    require(execution.is_relative_to(bundle) and execution != bundle, "review execution must be inside review bundle")
    outside_prepared(output, prepared)
    require(not output.exists(), "fresh output required")
    for source in (bundle, execution, prepared):
        require(not output.is_relative_to(source) and not source.is_relative_to(output), "source/output overlap")
    settings = validate_settings(settings)
    reader = _Reader()
    manifest, original_rows, cohort, overrides = _input(reader, bundle)
    settings = validate_settings(settings, baseline.validate_cohort(cohort))
    source_audit = _source_audit(reader, bundle, manifest, original_rows)
    source_audit["locations"] = {"bundle": str(bundle.relative_to(BASE)),
                                 "execution": str(execution.relative_to(BASE)),
                                 "prepared": str(prepared.relative_to(BASE))}
    tasks, prepared_hash = _tasks(reader, prepared, cohort)
    preflight, report, phases, routing = _campaign(reader, bundle, execution, manifest, original_rows, overrides, tasks, prepared_hash)
    rows = _rows(reader, bundle, original_rows, cohort, tasks, preflight, phases, routing)
    for path in reader.raws:
        require(not path.is_relative_to(output) and not output.is_relative_to(path.parent),
                "original source/output overlap")
    identity = source_identity()
    payloads = {"policy.json": json_bytes(POLICY), "settings.json": json_bytes(settings),
                "cohort.json": reader.raw(bundle / "cohort.json"), "cohort-status.json": json_bytes(rows),
                "source-audit.json": json_bytes(source_audit), "input-artifact-audit.json": json_bytes(reader.audit),
                "review-metrics.json": json_bytes(_combine(list(phases.values())))}
    # Preserve only the review input/execution data actually consumed. Opaque
    # original grading manifests are never copied into model-facing inputs.
    for path, raw in reader.raws.items():
        if path.is_relative_to(execution):
            payloads["archive/execution/" + str(path.relative_to(execution))] = raw
        elif path.is_relative_to(bundle):
            payloads["archive/bundle/" + str(path.relative_to(bundle))] = raw
    for name in source_audit["source_hashes"]:
        payloads["archive/native/" + name] = reader.raw(runtime_path(name))
    payloads["prepared-manifest.json"] = reader.raw(prepared / "manifest.json")
    for shard in baseline.SHARDS:
        payloads[f"prepared/{shard}/test.jsonl"] = reader.raw(prepared / shard / "test.jsonl")
    payloads["public-tasks.json"] = json_bytes(tasks)
    for row in rows:
        if not row["eligible"]:
            continue
        iid = row["instance_id"]
        for name in SEED_FILES:
            payloads[f"seeds/{iid}/{name}"] = reader.raw(bundle / "seeds" / iid / name)
        payloads[f"seeds/{iid}/task.json"] = json_bytes(tasks[iid])
        payloads[f"seeds/{iid}/evidence.json"] = json_bytes(routing.get(iid, (None, None, None))[2])
    result = {"schema": 2, "mode": "offline_prepared_sparse_repair", "policy_sha256": fingerprint(POLICY),
              "submission_policy": POLICY["submission_policy"], "post_submission_checks": 0,
              "source_identity": identity, "producer_identity": manifest["source_identity"],
              "review_context": manifest["review_context"], "cohort_count": len(rows),
              "eligible_count": sum(r["eligible"] for r in rows), "repair_eligible_count": sum(r["repair_eligible"] for r in rows),
              "reviewed_count": len(phases), "new_model_calls": 0, "new_grading_calls": 0,
              "runtime_verified": False, "trusted_semantic_oracle": False,
              "artifacts": {name: _meta(raw) for name, raw in payloads.items()}}
    # No filesystem mutation above this line.
    output.mkdir(parents=True, exist_ok=False)
    for name, raw in payloads.items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        baseline.write_new(target, raw)
    baseline.write_new(output / "manifest.json", json_bytes(result))
    return result


def _frozen_audit(reader, bundle, original, source_rows, prepared_manifest, shards, artifacts):
    audit = reader.json(bundle / "source-audit.json")
    require(audit["producer_identity"] == original["source_identity"]
            and audit["historical_mini_source_identity"] == original["historical_mini_source_identity"]
            and audit["source_hashes"] == original["source_hashes"]
            and audit["manifest"]["sha256"] == original["manifest_sha256"], "source audit mismatch")
    require(set(audit["selected"]) == {r["instance_id"] for r in source_rows if r["eligible"]}, "source selection audit mismatch")
    locations = audit["locations"]
    require(set(locations) == {"bundle", "execution", "prepared"}, "source locations mismatch")
    for name in (*locations.values(), audit["manifest"]["path"], *audit["source_hashes"]):
        _name(name)
        require(name.startswith(("runs/", ".runtime/")), "unsafe historical source location")
    # Historical paths are inert strings. Do NOT runtime_path/stat/read their
    # former locations: even a new external symlink must not affect loading.
    expected = {}
    def entry(name, meta):
        key = str(BASE / name)
        require(key not in expected or expected[key] == meta, "conflicting original artifact audit")
        expected[key] = meta
    for name, meta in artifacts.items():
        for prefix, location in (("archive/bundle/", "bundle"), ("archive/execution/", "execution")):
            if name.startswith(prefix):
                entry(locations[location] + "/" + name[len(prefix):], meta)
    entry(audit["manifest"]["path"], {k: audit["manifest"][k] for k in ("sha256", "bytes")})
    required = set()
    for name, sha in audit["source_hashes"].items():
        target = "archive/native/" + name
        raw = reader.raw(bundle / target)
        require(digest(raw) == sha, "frozen original source hash mismatch")
        required.add(target)
        entry(name, _meta(raw))
    used = set()
    for iid, selected in audit["selected"].items():
        require(set(selected) == {"original.traj.json", "preds.json"}, "source selection fields mismatch")
        require(set(selected.values()) <= set(audit["source_hashes"]), "source selection paths mismatch")
        used.update(selected.values())
        native = bundle / "archive/native"
        source = bundle / "archive/bundle/seeds" / iid
        require(reader.raw(native / selected["original.traj.json"]) == reader.raw(source / "original.traj.json"), "selected trajectory/source audit mismatch")
        require(_prediction(reader.json(native / selected["preds.json"]), iid) == reader.json(source / "prediction.json"), "selected prediction/source audit mismatch")
    require(used == set(audit["source_hashes"]), "unexpected source provenance")
    entry(locations["prepared"] + "/manifest.json", _meta(reader.raw(bundle / "prepared-manifest.json")))
    for shard, rows in shards.items():
        raw = reader.raw(bundle / f"prepared/{shard}/test.jsonl")
        require([parse_json(line) for line in raw.splitlines()] == rows, "frozen prepared rows mismatch")
        entry(locations["prepared"] + f"/{shard}/test.jsonl", _meta(raw))
        required.add(f"prepared/{shard}/test.jsonl")
    require(reader.json(bundle / "input-artifact-audit.json") == expected, "original input artifact audit mismatch")
    return required


def load_bundle(bundle) -> tuple[dict, list]:
    """Verify frozen bytes, current consumer, and independently recomputed routing.

    No external mutable archive or prepared dataset is read after preparation.
    """
    bundle = runtime_path(bundle)
    reader = _Reader()
    manifest = reader.json(bundle / "manifest.json")
    require(manifest["schema"] == 2 and manifest["mode"] == "offline_prepared_sparse_repair"
            and manifest.get("submission_policy") == POLICY["submission_policy"]
            and manifest.get("post_submission_checks") == 0
            and manifest["policy_sha256"] == fingerprint(POLICY), "unsupported repair bundle/policy")
    require(manifest["source_identity"] == source_identity(), "consumer source drift")
    artifacts = manifest["artifacts"]
    for name, meta in artifacts.items():
        require(meta == _meta(reader.raw(bundle / _name(name))), "frozen artifact hash mismatch")
    require(reader.json(bundle / "policy.json") == POLICY, "repair policy drift")
    source = bundle / "archive/bundle"
    execution = bundle / "archive/execution"
    original, source_rows, cohort, overrides = _input(reader, source)
    require(manifest["producer_identity"] == original["source_identity"], "producer identity changed")
    settings = validate_settings(reader.json(bundle / "settings.json"), baseline.validate_cohort(cohort))
    tasks = reader.json(bundle / "public-tasks.json")
    require(set(tasks) == set(baseline.validate_cohort(cohort)), "public task cohort mismatch")
    for iid, task in tasks.items():
        require(set(task) == set(baseline.SAFE_FIELDS) and task["instance_id"] == iid, "unsafe frozen task")
        reject_hidden_fields(task)
    shards = {s: [tasks[iid] for iid in cohort["shards"][s]] for s in baseline.SHARDS}
    require(baseline.prepare_rows(list(tasks.values()), cohort) == shards, "frozen task base mismatch")
    prepared_manifest = reader.json(bundle / "prepared-manifest.json")
    require(prepared_manifest == {"schema": 1, "cohort_sha256": fingerprint(cohort),
        "dataset": {k: cohort["dataset"][k] for k in ("name", "revision", "split")},
        "safe_fields": list(baseline.SAFE_FIELDS), "shards": {s: {"datafile": "test.jsonl", "instance_ids": cohort["shards"][s],
            "sha256": digest(reader.raw(bundle / f"prepared/{s}/test.jsonl"))} for s in baseline.SHARDS}}, "frozen prepared manifest mismatch")
    preflight, report, phases, routing = _campaign(reader, source, execution, original, source_rows, overrides, tasks,
                                                  digest(reader.raw(bundle / "prepared-manifest.json")))
    rows = _rows(reader, source, source_rows, cohort, tasks, preflight, phases, routing)
    require(reader.json(bundle / "cohort-status.json") == rows and reader.raw(bundle / "cohort.json") == reader.raw(source / "cohort.json"), "frozen cohort/routing mismatch")
    require(reader.json(bundle / "review-metrics.json") == _combine(list(phases.values())), "frozen review cost mismatch")
    native_artifacts = _frozen_audit(reader, bundle, original, source_rows, prepared_manifest, shards, artifacts)
    required = {"policy.json", "settings.json", "cohort.json", "cohort-status.json", "source-audit.json", "input-artifact-audit.json",
                "review-metrics.json", "prepared-manifest.json", "public-tasks.json", "archive/bundle/manifest.json",
                "archive/execution/preflight.json", "archive/execution/results.json"}
    required.update(native_artifacts)
    required.update("archive/bundle/" + name for name in original["artifacts"])
    for result in report["results"]:
        iid = result["instance_id"]
        required.update(f"archive/execution/{iid}/{name}" for name in TASK_FILES)
        if routing[iid][0]:
            required.add(f"archive/execution/{iid}/reproduction.py")
    for row in rows:
        if not row["eligible"]:
            continue
        iid = row["instance_id"]
        required.update(f"seeds/{iid}/{name}" for name in (*SEED_FILES, "task.json", "evidence.json"))
        for name in SEED_FILES:
            require(reader.raw(bundle / "seeds" / iid / name) == reader.raw(source / "seeds" / iid / name), "frozen seed differs from source")
        require(reader.json(bundle / "seeds" / iid / "task.json") == tasks[iid]
                and reader.json(bundle / "seeds" / iid / "evidence.json") == routing.get(iid, (None, None, None))[2], "frozen task/evidence mismatch")
    require(set(artifacts) == required, "frozen inventory must contain the required exact artifact set")
    require(manifest["cohort_count"] == len(rows) and manifest["eligible_count"] == sum(r["eligible"] for r in rows)
            and manifest["repair_eligible_count"] == sum(r["repair_eligible"] for r in rows)
            and manifest["reviewed_count"] == len(phases) and manifest["review_context"] == original["review_context"]
            and manifest["new_model_calls"] == manifest["new_grading_calls"] == 0
            and manifest["runtime_verified"] is False and manifest["trusted_semantic_oracle"] is False, "repair manifest counts/identity mismatch")
    return manifest, rows
