"""Offline, metadata-only Phase0 audit. Run: python -B -m research.phase0.

Never opens datasets, predictions, patches, per-instance grader reports or logs.
Trajectory JSON supplies runtime config, accounting, native return codes and
regex counts of public zero-test summaries. No grader testcase data is inspected.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
from collections import Counter
from pathlib import Path

from .cache_model import historical_cache_hit_rate
from .metrics import TOKEN_FIELDS, phase_metrics

CAPS = (16, 24, 32, 40, 48, 60, 64, 80, 96, 128)
LABEL = "retrospective observed-prefix pricing; not invoice or live runs"
BASE = Path(__file__).resolve().parents[1]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n"


def rebase(root, old):
    """Only baseline-relative paths; reject traversal and symlink escapes."""
    text = str(old)
    if Path(text).is_absolute() and Path(text).resolve().is_relative_to(root.resolve()):
        return Path(text).resolve()
    marker = "swebench_lite_baseline/"
    suffix = text.split(marker, 1)[1] if marker in text else text
    relative = Path(suffix)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"not a baseline-relative source: {old}")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"source escapes baseline: {old}")
    return path


class Inputs:
    """Allowlisted reader with byte checksums for every artifact actually read."""

    def __init__(self, root):
        self.root = root.resolve()
        self.provenance = {}
        self.integrity = []

    def read(self, path, expected=None):
        path = rebase(self.root, path)
        allowed = (path.name in {"performance.csv", "performance.json", "manifest.json",
                                 "manifest.sha256", "evaluation.json", "run-plan.json"}
                   or path.name.endswith(".traj.json")
                   or (path.name == "results.json" and "evaluation" in path.parts))
        if not allowed:
            raise ValueError(f"not an allowed audit input: {path}")
        key = path.relative_to(self.root).as_posix()
        if not path.is_file():
            self.integrity.append({"path": key, "status": "missing", "expected_sha256": expected})
            return None
        raw = path.read_bytes()
        actual = digest(raw)
        self.provenance[key] = {"sha256": actual, "bytes": len(raw)}
        self.integrity.append({"path": key, "sha256": actual, "expected_sha256": expected,
                               "status": ("match" if actual == expected else "mismatch")
                               if expected else "read_no_expected_checksum"})
        return raw

    def json(self, path, expected=None):
        raw = self.read(path, expected)
        return json.loads(raw) if raw is not None else None


def safe_messages(trajectory):
    """Project to accounting metadata without accessing message/task/test text."""
    result = []
    for message in trajectory.get("messages", []):
        extra = message.get("extra") or {}
        response = extra.get("response")
        clean = {k: extra[k] for k in ("cost", "cost_known", "cost_usd", "interrupt_type",
                                      "free_tier_eligible") if k in extra}
        if isinstance(response, dict):
            clean["response"] = {"usage": response.get("usage", {})}
        result.append({"role": message.get("role"), "extra": clean})
    return result


def count(value):
    return value if type(value) is int and value >= 0 else None


def task_metrics(trajectory):
    calls = count(trajectory.get("info", {}).get("model_stats", {}).get("api_calls"))
    return phase_metrics(safe_messages(trajectory), logical_queries=calls)


def almost(a, b):
    if type(a) in (int, float) and type(b) in (int, float):
        return math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-12)
    return a == b


def compare(inputs, name, actual, expected):
    inputs.integrity.append({"check": name, "actual": actual, "expected": expected,
                             "status": "match" if almost(actual, expected) else "mismatch"})


def source_inventory(inputs, manifest):
    """Record missing and deliberately unread sources without hashing forbidden data."""
    for source in manifest.get("sources", []):
        path = rebase(inputs.root, source["path"])
        inputs.integrity.append({"path": path.relative_to(inputs.root).as_posix(),
                                 "expected_sha256": source.get("sha256"),
                                 "status": "present_not_read" if path.is_file() else "missing",
                                 "note": "presence only; not checksum verification"})
    for identifier, task in manifest.get("tasks", {}).items():
        for attempt in task.get("attempts", []):
            old = attempt.get("trajectory_source")
            if old:
                path = rebase(inputs.root, old)
                inputs.integrity.append({"path": path.relative_to(inputs.root).as_posix(),
                                         "instance_id": identifier, "scope": "all_manifest_attempts",
                                         "status": "present_not_read" if path.is_file() else "missing"})
    for name, expected in manifest.get("files", {}).items():
        inputs.integrity.append({"path": "runs/eval-001/" + name,
                                 "expected_sha256": expected, "status": "intentionally_not_read"})


def archive_plans(inputs, tasks):
    plans = {}
    for task in tasks:
        candidate = task["selected_candidate"]
        source = rebase(inputs.root, candidate["trajectory_source"])
        plan_path = source.parent.parent / "run-plan.json"
        key = plan_path.relative_to(inputs.root).as_posix()
        if key in plans:
            continue
        plan = inputs.json(plan_path)
        if plan is None:
            plans[key] = {"status": "missing"}
            continue
        # These are claims in archived plans, NOT hashes of archived external code.
        plans[key] = {"status": "archived_plan_metadata", "metadata": plan,
                      "external_source_claims": plan.get("mini", {}),
                      "external_source_bytes_archived": False,
                      "actual_external_source_verification": "unresolved",
                      "declared_hashes": {k: v for k, v in plan.items() if k.endswith("sha256")}}
    return plans


def public_runtime_observations(trajectory):
    """Count native command metadata/public test summaries, never grader testcase data."""
    returns, submissions, empty_signals, zero_tests = Counter(), 0, 0, []
    queries = 0
    for index, message in enumerate(trajectory.get("messages", [])):
        extra = message.get("extra") or {}
        if message.get("role") == "assistant" or "response" in extra:
            queries += 1
        for action in extra.get("actions", []):
            if action.get("command", "").strip() == "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt":
                submissions += 1
        rc, output = extra.get("returncode"), extra.get("raw_output")
        if type(rc) is int:
            returns[str(rc)] += 1
            empty_signals += rc < 0 and isinstance(output, str) and not output.strip()
        if isinstance(output, str):
            matches = re.findall(r"\b0 passed\b|\bcollected 0 items\b|\bRan 0 tests\b", output)
            if matches:
                zero_tests.append({"message_index": index, "observed_response_index": queries,
                                   "returncode": rc, "markers": sorted(set(matches))})
    return {"tool_returncode_counts": dict(returns), "empty_negative_tool_results": empty_signals,
            "identical_submission_actions": submissions, "zero_test_observations": zero_tests,
            "zero_test_status": "observed_zero_test_summary" if zero_tests else "no_zero_test_marker_observed"}


def audit_tasks(inputs, performance, manifest, csv_rows):
    rows, runs, configs = [], {}, {}
    expected = {s["path"]: s.get("sha256") for s in manifest.get("sources", [])}
    csv_by_id = {r["instance_id"]: r for r in csv_rows}
    for task in performance["tasks"]:
        identifier, candidate = task["instance_id"], task["selected_candidate"]
        source = candidate["trajectory_source"]
        trajectory = inputs.json(source, expected.get(source))
        row = {"instance_id": identifier, "generation_status": task["generation_status"],
               "grading_status": task["grading_status"], "trajectory_source": source,
               "source_status": "present" if trajectory is not None else "missing",
               "exit_status": candidate.get("exit_status"),
               "failed_dispatch_billing": "unresolved", "physical_retries": "unresolved",
               "latency": "unresolved", "zero_test_status": "unknown_no_test_counts_read"}
        if trajectory is not None:
            metrics = task_metrics(trajectory)
            row.update(public_runtime_observations(trajectory))
            runs[identifier] = {"metrics": metrics, "candidate": candidate, "task": task}
            config = trajectory.get("info", {}).get("config")
            configs[identifier] = {"trajectory_source": source, "config": config,
                                   "mini_version": trajectory.get("info", {}).get("mini_version"),
                                   "config_sha256": digest(canonical(config).encode()),
                                   "image_digest": "unresolved_tag_is_not_digest"}
            history = historical_cache_hit_rate(metrics)
            row.update({k: v for k, v in metrics.items() if k not in ("responses", "usage")})
            row.update({"cache_" + k: v for k, v in history.items()})
            row.update(metrics["usage"])
            calls, responses = metrics["logical_model_queries"], metrics["provider_responses_recorded"]
            row["response_query_gap"] = calls - responses if calls is not None else None
            for key, observed in (("logical_model_calls", calls), ("provider_responses", responses),
                                  ("assistant_responses", metrics["assistant_responses"]),
                                  ("cost_known", metrics["cost_known"]),
                                  ("cost_usd", metrics["cost_usd"]),
                                  ("known_cost_subtotal_usd", metrics["known_cost_subtotal_usd"])):
                compare(inputs, identifier + ":" + key, observed, candidate.get(key))
        csv_row = csv_by_id.get(identifier, {})
        for key in ("generation_status", "grading_status"):
            compare(inputs, identifier + ":csv:" + key, csv_row.get(key), task[key])
        for key in ("logical_model_calls", "cost_usd", "known_cost_subtotal_usd"):
            text = csv_row.get(key, "")
            parsed = float(text) if text else None
            compare(inputs, identifier + ":csv:" + key, parsed, candidate.get(key))
        rows.append(row)
    return rows, runs, configs


def prefix_rows(runs, total_tasks):
    """Caps index recorded responses, NOT unobservable physical dispatches.

    A final outcome is carried only after the original terminal response fits,
    and response/query accounting is complete. Earlier prefixes have UNKNOWN
    outcomes, not failed outcomes; no final patch is copied backwards.
    """
    result = []
    for cap in CAPS:
        subtotal = 0.0
        priced = observed = terminal = resolved = 0
        for run in runs.values():
            metrics = run["metrics"]
            prefix = metrics["responses"][:cap]
            observed += len(prefix)
            priced += sum(r["cost_known"] for r in prefix)
            subtotal += sum(r["cost_usd"] for r in prefix if r["cost_known"])
            fits = (metrics["response_accounting_complete"] and
                    metrics["provider_responses_recorded"] <= cap and
                    run["candidate"].get("exit_status") == "Submitted" and
                    run["task"].get("generation_completed") is True)
            terminal += fits
            resolved += fits and run["task"]["grading_status"] == "resolved"
        complete = len(runs) == total_tasks and priced == observed
        result.append({"cap_recorded_responses": cap, "cohort_denominator": total_tasks,
                       "tasks_with_sources": len(runs), "observed_responses": observed,
                       "priced_responses": priced, "known_prefix_subtotal_usd": subtotal,
                       "observed_prefix_pricing_complete": complete,
                       "observed_prefix_cost_usd": subtotal if complete else None,
                       "physical_dispatch_cost_usd": None,
                       "terminal_submissions_within_cap": terminal,
                       "retained_observed_resolved": resolved,
                       "unknown_prefix_outcomes": total_tasks - terminal,
                       "observed_resolved_lower_bound": resolved / total_tasks if total_tasks else None,
                       "label": LABEL})
    for row in result:
        row["pareto_nondominated"] = not any(
            other["known_prefix_subtotal_usd"] <= row["known_prefix_subtotal_usd"] and
            other["retained_observed_resolved"] >= row["retained_observed_resolved"] and
            (other["known_prefix_subtotal_usd"] < row["known_prefix_subtotal_usd"] or
             other["retained_observed_resolved"] > row["retained_observed_resolved"])
            for other in result)
    return result


def pareto_svg(rows):
    max_cost = max((r["known_prefix_subtotal_usd"] for r in rows), default=0) or 1
    denominator = max((r["cohort_denominator"] for r in rows), default=1) or 1
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="920" height="470" viewBox="0 0 920 470">',
             '<rect width="920" height="470" fill="white"/>',
             '<g font-family="sans-serif" font-size="13" fill="#222">',
             '<text x="30" y="25">Retrospective observed-prefix pricing — not invoice or live runs</text>',
             '<text x="30" y="48">Retained terminal successes only; earlier prefix outcomes unknown; no patch borrowing</text>',
             '<path d="M80 80V380H860" fill="none" stroke="#333"/>',
             '<text x="210" y="435">Known recorded-response prefix subtotal (USD; excludes unknown dispatch spend)</text>',
             '<text x="90" y="72">Retained observed resolved / cohort (lower bound, not cap-policy accuracy)</text>']
    for row in rows:
        x = 80 + row["known_prefix_subtotal_usd"] / max_cost * 740
        y = 380 - row["retained_observed_resolved"] / denominator * 280
        color = "#176c48" if row["pareto_nondominated"] else "#777"
        lines.extend([f'<circle cx="{x:.3f}" cy="{y:.3f}" r="5" fill="{color}"/>',
                      f'<text x="{x + 6:.3f}" y="{y - 8:.3f}">{row["cap_recorded_responses"]}</text>'])
    lines.extend([f'<text x="80" y="405">$0</text><text x="790" y="405">${max_cost:.4f}</text>',
                  '<text x="34" y="385">0</text><text x="34" y="105">1.0</text>',
                  '<text x="80" y="460">Green: nondominated among displayed retrospective subtotal/lower-bound points only.</text>',
                  '</g></svg>'])
    return "\n".join(lines) + "\n"


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def exclusive_json(path, value):
    with path.open("x") as stream:
        stream.write(canonical(value))


def aggregate_metadata(inputs, performance):
    reports = []
    for source in performance.get("reports", []):
        value = inputs.json(source["path"], source.get("sha256"))
        reports.append({"path": source["path"], "metadata": value})
        if value is not None:
            for pkey, rkey in (("resolved", "resolved_instances"), ("unresolved", "unresolved_instances")):
                compare(inputs, "aggregate:" + pkey, value.get(rkey), performance.get("counts", {}).get(pkey))
    return reports


def report_text(rows, caps, inputs, performance):
    missing = sum(r["status"] == "missing" for r in inputs.integrity)
    mismatch = sum(r["status"] == "mismatch" for r in inputs.integrity)
    cache_pairs = sum(r.get("cache_paired_responses", 0) for r in rows)
    responses = sum(r.get("provider_responses_recorded", 0) for r in rows)
    gaps = [(r["instance_id"], r.get("response_query_gap")) for r in rows if r.get("response_query_gap")]
    return f"""# Phase0 offline audit

- Scope: frozen eval-001 metadata and selected source trajectories; no new model/grader runs.
- {len(rows)} selected tasks; frozen grading counts: {json.dumps(performance.get('counts', {}), sort_keys=True)}.
- Paired cache/input coverage: {cache_pairs}/{responses} recorded responses. Rates are token-weighted only over paired reports; missing cache is never zero.
- Response/query gaps: {json.dumps(gaps)}. Logical queries are not physical provider attempts.
- Integrity: {mismatch} mismatches; {missing} missing-source observations (may repeat across inventory/read checks). See integrity.json for exact paths.
- Curves: **{LABEL}**. Caps {', '.join(map(str, CAPS))} count recorded responses including FormatErrors, not logical queries. Price every observed prefix response, including failed generation. Known subtotals exclude unknown prices/dispatches.
- A resolved label is retained only when the original complete terminal submission fits the cap. All earlier prefix outcomes remain unknown. No earlier final patch borrowing or new cap-policy accuracy claim. Pareto marks apply only to these retrospective points.

## Infrastructure and zero-test observations

The frozen performance summary distinguishes not-graded generation failure from grading infrastructure errors. RateLimitError/response-query gaps are generation-side observations, not evidence of free failed calls. per-task.csv includes command return-code counts, empty negative results, repeated submission counts, and message-indexed public zero-test summary matches. Absence of a zero-test marker does not prove meaningful test coverage. No dataset, gold patches, individual grader reports or grader testcase bodies were inspected; these observations come only from native public command metadata/output.

## Provenance and limitations

provenance.json checksums every input artifact read by this command (including command/helper source); original expected hashes and missing sources are in integrity.json. Present-but-unread sources are not verified. Manifest dataset/prediction hashes are claims only, deliberately not checked. runtime-configs.json archives actual info.config objects from selected trajectories, not merely planned configs. run-plans.json preserves archived plan metadata, including external Mini commit/template hashes and declared config/data/profile hashes; external source bytes are NOT archived or verified. Image tags are not immutable image digests.

Actual external source versions/bytes, image digests, provider billing/invoices, failed-dispatch spend, physical retries and generation/per-response latency remain unresolved. Evaluation wall time is preserved metadata, not model latency. Selected candidates omit prior missing attempts from curves; all manifest source presence is inventoried. No network, provider, Docker or hidden-test reads occur. Outputs use exclusive creation and cannot overwrite any existing run directory.
"""


def audit(root=BASE, output=None):
    root = Path(root).resolve()
    output = Path(output).resolve() if output is not None else root / "runs/phase0-001"
    # Require a fresh direct child of runs; frozen evaluation directories excluded.
    if output.parent != root / "runs" or not output.name.startswith("phase0-"):
        raise ValueError("output must be a fresh runs/phase0-* directory")
    output.mkdir(exist_ok=False)
    inputs = Inputs(root)
    frozen = root / "runs/eval-001"
    performance = inputs.json(frozen / "performance.json")
    raw_csv = inputs.read(frozen / "performance.csv")
    manifest = inputs.json(frozen / "manifest.json", performance.get("manifest_sha256"))
    sidecar = inputs.read(frozen / "manifest.sha256")
    if sidecar is not None:
        compare(inputs, "manifest checksum sidecar", digest((frozen / "manifest.json").read_bytes()),
                sidecar.decode().split()[0])
    evaluation = inputs.json(frozen / "evaluation.json", performance.get("evaluation_sha256"))
    source_inventory(inputs, manifest)
    reports = aggregate_metadata(inputs, performance)
    tasks = performance["tasks"]
    compare(inputs, "selected task IDs", sorted(t["instance_id"] for t in tasks),
            sorted(manifest["selected_ids"]))
    compare(inputs, "selected denominator", len(tasks), manifest["selected_denominator"])
    rows, runs, configs = audit_tasks(inputs, performance, manifest,
                                      list(csv.DictReader(io.StringIO(raw_csv.decode()))))
    plans = archive_plans(inputs, tasks)
    caps = prefix_rows(runs, len(tasks))
    # Include exact implementation and imported accounting definitions used.
    for path in (Path(__file__), Path(__file__).with_name("metrics.py"),
                 Path(__file__).with_name("cache_model.py"), Path(__file__).with_name("common.py"),
                 Path(__file__).with_name("__init__.py")):
        inputs.provenance[path.relative_to(BASE).as_posix()] = {
            "sha256": digest(path.read_bytes()), "bytes": path.stat().st_size,
            "role": "audit_implementation"}
    write_csv(output / "per-task.csv", rows)
    write_csv(output / "cap-prefix.csv", caps)
    exclusive_json(output / "runtime-configs.json", configs)
    exclusive_json(output / "run-plans.json", plans)
    exclusive_json(output / "source-fingerprints.json", {
        "note": "Frozen manifest/plan claims only; external source bytes not archived or verified",
        "manifest_tool_sha256": manifest.get("tool_sha256"),
        "harness_commit": manifest.get("harness_commit"),
        "dataset_revision_claim": manifest.get("dataset", {}).get("revision"),
        "manifest_source_claims": manifest.get("sources", []),
        "external_sources_status": "unresolved_actual_external_source_bytes_unavailable",
    })
    exclusive_json(output / "evaluation-metadata.json", {"evaluation": evaluation, "reports": reports})
    exclusive_json(output / "integrity.json", inputs.integrity)
    exclusive_json(output / "provenance.json", {"schema": 1, "inputs": inputs.provenance,
                                                "path_basis": "baseline-relative", "label": LABEL})
    with (output / "pareto.svg").open("x") as stream:
        stream.write(pareto_svg(caps))
    with (output / "report.md").open("x") as stream:
        stream.write(report_text(rows, caps, inputs, performance))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    print(audit(args.root, args.output))


if __name__ == "__main__":
    main()
