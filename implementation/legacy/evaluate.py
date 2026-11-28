#!/usr/bin/env python3
"""Freeze native Mini predictions, plan pinned SWE-bench grading, collect offline results."""
from __future__ import annotations

import argparse
import csv
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

BASE = Path(__file__).resolve().parent
# An explicit trusted file, never a dataset directory or a sys.path modification (-I safe).
_spec = importlib.util.spec_from_file_location("_evaluation_baseline", BASE / "baseline.py")
b = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(b)
require = b.require
HARNESS_COMMIT = "02e7a74ffd0b707aab73d203fe87bdc7c76afc8e"
ID_FIELDS = {"resolved_ids", "unresolved_ids", "error_ids", "empty_patch_ids", "incomplete_ids",
             "infra_failure_ids", "ambiguous_failure_ids", "completed_ids"}
ERROR_FIELDS = {"error_ids", "infra_failure_ids", "ambiguous_failure_ids"}
METADATA_CODE = ("import importlib.metadata as m,json,sys; d=m.distribution('swebench'); "
                 "print(json.dumps({'version':d.version,'python':list(sys.version_info[:3]),"
                 "'direct_url':json.loads(d.read_text('direct_url.json') or '{}')}))")


def local(value):
    path = Path(value)
    return (path if path.is_absolute() else BASE / path).resolve()


def gold_destination(value):
    path = b.runtime_path(value)
    require(not path.is_relative_to(BASE / ".runtime/prepared"), "gold must stay outside solver prepared directories")
    for parent in (path, *path.parents):
        manifest = parent / "manifest.json"
        if manifest.is_file():
            require("safe_fields" not in b.read_json(manifest), "gold must stay outside solver prepared directories")
        if parent == BASE:
            break
    return path


def rows_from_bytes(raw):
    text = raw.decode("utf-8")
    try:
        value = b.parse_json(text)
    except json.JSONDecodeError:
        value = [b.parse_json(line) for line in text.splitlines() if line.strip()]
    return value if isinstance(value, list) else [value]


def trajectory_stats(trajectory):
    info, messages = trajectory.get("info") or {}, trajectory.get("messages")
    require(isinstance(info, dict) and (messages is None or isinstance(messages, list)), "invalid trajectory metadata/messages")
    model_stats = info.get("model_stats") or {}
    require(isinstance(model_stats, dict), "invalid model_stats")
    calls = model_stats.get("api_calls")
    calls = calls if type(calls) is int and calls >= 0 else None
    responses = []
    for message in messages or []:
        require(isinstance(message, dict), "invalid trajectory message")
        extra = message.get("extra") or {}
        require(isinstance(extra, dict), "invalid message extra")
        if message.get("role") != "assistant" and "response" not in extra:
            continue
        response = extra.get("response")
        nested = response.get("extra") or {} if isinstance(response, dict) else {}
        require(isinstance(nested, dict), "invalid native response metadata")
        meta = {**response, **nested} if isinstance(response, dict) else {}
        meta.update(extra)
        amount = meta.get("cost_usd") if "cost_known" in meta else meta.get("cost")
        known = (meta.get("cost_known") is True and b.known_amount(amount) if "cost_known" in meta
                 else b.known_amount(amount) and amount > 0)
        responses.append({"role": message.get("role"), "format_error_response": message.get("role") == "user" and "response" in extra,
                          "usage": meta.get("usage", message.get("usage")), "cost_known": known, "cost_usd": amount if known else None})
    known_amounts = [r["cost_usd"] for r in responses if r["cost_known"]]
    status = info.get("exit_status") or None
    failed_dispatch = ((calls is not None and calls > len(responses)) or
                       (status != "FormatError" and any(word in str(status).lower() for word in
                        ("error", "provider", "connection", "timeout", "exception", "dispatch"))))
    known = bool(responses) and all(r["cost_known"] for r in responses) and not failed_dispatch
    return {"exit_status": status, "logical_model_calls": calls, "responses": responses,
            "provider_responses": len(responses) if messages is not None else None,
            "assistant_responses": sum(r["role"] == "assistant" for r in responses) if messages is not None else None,
            "cost_known": known, "cost_usd": sum(known_amounts) if known else None,
            "known_cost_subtotal_usd": sum(known_amounts) if known_amounts else None,
            "failed_dispatch_billing_unknown": failed_dispatch if trajectory else None, "sdk_dispatch_reservations": None}


def accounting(attempts):
    amounts = [a["known_cost_subtotal_usd"] for a in attempts if a["known_cost_subtotal_usd"] is not None]
    known = bool(attempts) and all(a["cost_known"] for a in attempts)
    calls = [a["logical_model_calls"] for a in attempts]
    return {"attempt_count": len(attempts), "cost_known": known,
            "cost_usd": sum(a["cost_usd"] for a in attempts) if known else None,
            "known_cost_subtotal_usd": sum(amounts) if amounts else None,
            "logical_model_calls": sum(calls) if calls and all(c is not None for c in calls) else None}


def command_prepare(args):
    require(bool(b.SLUG.fullmatch(args.run_group)), "unsafe run group")
    destination = gold_destination(args.output)
    require(not destination.exists(), "bundle already exists; never overwrite")
    sources = {}

    def snapshot(path):
        path = local(path)
        raw = path.read_bytes() if path.exists() else None
        record = {"path": str(path), "status": "present" if raw is not None else "missing",
                  "sha256": b.digest(raw) if raw is not None else None}
        require(str(path) not in sources or sources[str(path)] == record, "input changed during preparation")
        sources[str(path)] = record
        return raw

    cohort = b.parse_json(snapshot(BASE / "cohort.json").decode())
    expected = b.validate_cohort(cohort)
    selected = args.instance_id or list(expected)
    require(len(set(selected)) == len(selected) and set(selected) <= set(expected), "duplicate/unknown selected instance ID")
    selected = [iid for iid in expected if iid in selected]
    tasks, groups, models, seen = {}, [], set(), set()

    def prediction_map(path, allowed):
        raw = snapshot(path)
        predictions = b.parse_json(raw.decode()) if raw is not None else {}
        require(isinstance(predictions, dict), "preds.json must be an instance-ID map")
        for iid, row in predictions.items():
            require(iid in allowed, "extra or wrong-shard prediction instance ID")
            require(isinstance(row, dict) and row.get("instance_id") == iid, "prediction key/ID mismatch")
            require(row.get("model_patch") is None or isinstance(row.get("model_patch"), str), "invalid model_patch")
            model = row.get("model_name_or_path")
            require(isinstance(model, str) and bool(model.strip()), "prediction needs model identity")
            models.add(model)
        return predictions

    def attempt(iid, predictions, path, missing_status):
        trajectory_path = local(path).parent / iid / f"{iid}.traj.json"
        raw = snapshot(trajectory_path)
        trajectory = b.parse_json(raw.decode()) if raw is not None else {}
        require(isinstance(trajectory, dict), "trajectory must be an object")
        result = trajectory_stats(trajectory)
        result.update({"prediction_source": str(local(path)), "trajectory_source": str(trajectory_path),
                       "trajectory_present": raw is not None, "prediction_present": iid in predictions,
                       "source_status": "present" if iid in predictions else missing_status,
                       "patch_nonempty": bool(predictions.get(iid, {}).get("model_patch"))})
        return result

    runs = local(args.runs_dir)
    for shard in b.SHARDS:
        directory = runs / f"{shard}-{args.run_group}"
        path = directory / "preds.json"
        status = "missing_directory" if not directory.exists() else "missing_predictions" if not path.exists() else "present"
        predictions = prediction_map(path, set(cohort["shards"][shard]))
        require(not seen.intersection(predictions), "duplicate model prediction")
        seen.update(predictions)
        groups.append({"directory": str(directory), "status": status, "prediction_source": str(path)})
        for iid in cohort["shards"][shard]:
            original = attempt(iid, predictions, path, "missing_id" if status == "present" else status)
            tasks[iid] = {"attempts": [original], "selected_attempt": 0,
                          "patch": predictions.get(iid, {}).get("model_patch") or ""}
    confirmed = set(args.confirm_missing_generation)
    require(len(confirmed) == len(args.confirm_missing_generation) and confirmed <= set(expected),
            "duplicate/unknown confirmed missing-generation ID")
    replaced, replacement_paths, used_confirmations = set(), set(), set()
    for value in args.replacement_preds:
        path = local(value)
        require(path not in replacement_paths and str(path) not in sources, "duplicate replacement input")
        replacement_paths.add(path)
        require(path.is_file(), "replacement preds file is missing")
        predictions = prediction_map(path, expected)
        for iid, row in predictions.items():
            original = tasks[iid]["attempts"][0]
            require(iid not in replaced, "duplicate replacement prediction; no candidate selection")
            require(not original["patch_nonempty"] and original["exit_status"] != "Submitted",
                    "cannot replace a nonempty patch or Submitted original")
            # Native environment startup failures can leave an empty entry without a trajectory.
            unknown = original["prediction_present"] and original["exit_status"] is None
            require(not unknown or iid in confirmed,
                    "empty original has unknown submission status; verify its logs and explicitly use "
                    "--confirm-missing-generation INSTANCE_ID if generation did not complete")
            if unknown:
                original["operator_confirmed_missing_generation"] = True
                used_confirmations.add(iid)
            replacement = attempt(iid, predictions, path, "missing_id")
            require(bool(row.get("model_patch")) or replacement["exit_status"] == "Submitted",
                    "replacement must provide a patch or an explicitly Submitted empty result")
            replaced.add(iid)
            tasks[iid]["attempts"].append(replacement)
            tasks[iid].update(selected_attempt=1, patch=row.get("model_patch") or "")
    require(confirmed == used_confirmations,
            "--confirm-missing-generation is only for replaced empty originals with unknown submission status")
    if args.model_name is not None:
        require(bool(args.model_name.strip()), "--model-name cannot be empty")
        models.add(args.model_name)
    require(len(models) == 1, "mixed models, or no model identity (use --model-name)")
    model = next(iter(models))
    if args.download_dataset:
        with b.local_environment(b.cache_environment()):
            from datasets import load_dataset  # Explicit consent only; never imported by grade/collect.
            rows = list(load_dataset(cohort["dataset"]["name"], revision=cohort["dataset"]["revision"],
                                     split=cohort["dataset"]["split"], token=False,
                                     cache_dir=str(b.runtime_path(".runtime/cache/huggingface/datasets"))))
    else:
        raw = snapshot(args.dataset_json)
        require(raw is not None, "dataset file is missing")
        rows = rows_from_bytes(raw)
    gold = {}
    for row in rows:
        require(isinstance(row, dict), "dataset rows must be objects")
        iid = row.get("instance_id")
        if iid not in selected:
            continue
        require(iid not in gold, "duplicate selected dataset ID")
        require(all(row.get(k) == expected[iid][k] for k in ("repo", "base_commit")), "gold repository/base commit mismatch")
        require(all(isinstance(row.get(k), str) and row[k] for k in ("patch", "test_patch", "version")), "missing gold/test fields")
        for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
            tests = b.parse_json(row[key]) if isinstance(row.get(key), str) else row.get(key)
            require(isinstance(tests, list) and all(isinstance(t, str) for t in tests), "invalid test lists")
        gold[iid] = row  # Preserve the full official row, not the solver-safe projection.
    require(set(gold) == set(selected), "dataset is missing selected IDs")
    predictions = [{"instance_id": iid, "model_name_or_path": model, "model_patch": tasks[iid]["patch"]} for iid in selected]
    for task in tasks.values():
        del task["patch"]
    payloads = {"predictions.jsonl": b.jsonl_bytes(predictions), "dataset.jsonl": b.jsonl_bytes([gold[i] for i in selected])}
    manifest = {"schema": 1, "run_group": args.run_group, "harness_commit": HARNESS_COMMIT,
                "dataset": cohort["dataset"], "dataset_origin": "download" if args.download_dataset else str(local(args.dataset_json)),
                "cohort_ids": list(expected), "selected_ids": selected, "selected_denominator": len(selected), "cohort_denominator": 10,
                "model_name_or_path": model, "groups": groups, "sources": list(sources.values()), "tasks": tasks,
                "files": {name: b.digest(raw) for name, raw in payloads.items()},
                "tool_sha256": {p.name: b.digest(p.read_bytes()) for p in (Path(__file__), BASE / "baseline.py")},
                "accounting_note": "Unknown is not zero/verified-free; failed dispatch billing is unknown. No grader-based selection."}
    payloads["manifest.json"] = b.json_bytes(manifest)
    payloads["manifest.sha256"] = (b.digest(payloads["manifest.json"]) + "\n").encode()
    require(not any(Path(s["path"]).is_relative_to(destination) for s in sources.values()), "bundle overlaps input sources")
    destination.mkdir(parents=True, exist_ok=False)
    for name, raw in payloads.items():
        b.write_new(destination / name, raw)
    print(json.dumps({"bundle": str(destination), "selected_denominator": len(selected), "cohort_denominator": 10}))
    return 0


def load_bundle(value):
    bundle = b.runtime_path(value)
    raw = (bundle / "manifest.json").read_bytes()
    require(b.digest(raw) == (bundle / "manifest.sha256").read_text().strip(), "bundle manifest hash mismatch")
    manifest = b.parse_json(raw.decode())
    require(manifest["harness_commit"] == HARNESS_COMMIT, "bundle harness pin mismatch")
    require(set(manifest["files"]) == {"predictions.jsonl", "dataset.jsonl"}, "unexpected bundle payloads")
    for name, sha in manifest["files"].items():
        require(b.digest((bundle / name).read_bytes()) == sha, "bundle payload hash mismatch")
    for source in manifest["sources"]:
        path = Path(source["path"])
        require((not path.exists()) if source["status"] == "missing" else
                path.is_file() and b.digest(path.read_bytes()) == source["sha256"], "source input changed: " + str(path))
    return bundle, manifest


def command_grade(args):
    bundle, manifest = load_bundle(args.bundle)
    if not manifest["selected_ids"]:
        print(json.dumps({"mode": "empty_plan", "execute": False, "selected_denominator": 0, "cohort_denominator": 10}))
        return 0
    python = Path(args.harness_python)
    require(python.is_absolute(), "--harness-python must be absolute")
    require(args.max_workers >= 1, "max-workers must be positive")
    run_id = args.run_id or "eval-" + uuid.uuid4().hex[:12]
    require(bool(b.SLUG.fullmatch(run_id)), "unsafe run ID")
    work = b.runtime_path(bundle / "evaluation" / run_id)
    require(not work.exists() and not (bundle / "evaluation.json").exists(), "evaluation already exists; use a fresh bundle")
    command = [str(python), "-I", "-B", "-m", "swebench.harness.run_evaluation", "--dataset_name", str(bundle / "dataset.jsonl"),
               "--split", "test", "--predictions_path", str(bundle / "predictions.jsonl"), "--instance_ids", *manifest["selected_ids"],
               "--max_workers", str(args.max_workers), "--run_id", run_id]
    record = {"command": command, "cwd": str(work), "harness_commit": HARNESS_COMMIT, "run_id": run_id,
              "mode": "execute" if args.execute else "plan_only"}
    print(json.dumps(record, indent=2), flush=True)
    if not args.execute:
        return 0
    result = subprocess.run([str(python), "-I", "-B", "-c", METADATA_CODE], cwd=BASE, capture_output=True, text=True, check=False)
    require(result.returncode == 0, "cannot verify installed swebench metadata")
    metadata = b.parse_json(result.stdout)
    require(tuple(metadata["python"][:2]) >= (3, 10), "harness requires Python >=3.10")
    source = metadata.get("direct_url") or {}
    vcs = source.get("vcs_info") or {} if isinstance(source, dict) else {}
    require(isinstance(vcs, dict) and vcs.get("commit_id") == HARNESS_COMMIT,
            "installed swebench commit is wrong or unknown")
    record["installed_harness"] = metadata
    work.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    try:
        with b.local_environment(b.cache_environment()):
            record["returncode"] = subprocess.run(command, cwd=work, check=False).returncode
    except OSError as exc:
        record.update(returncode=None, error=str(exc))
    finally:
        record["evaluation_wall_seconds"] = time.monotonic() - start
        b.write_new(bundle / "evaluation.json", b.json_bytes(record))
    command_collect(argparse.Namespace(bundle=str(bundle), report=None))
    return record["returncode"] if record["returncode"] is not None else 2


def aggregate(value):
    return isinstance(value, dict) and "resolved_ids" in value and bool((set(value) & ID_FIELDS) - {"resolved_ids"})


def instance_report(value):
    return isinstance(value, dict) and bool(value) and all(isinstance(v, dict) and
           any(k in v for k in ("resolved", "infra_failure", "patch_is_None", "patch_exists")) for v in value.values())


def collect_performance(bundle, report=None):
    """Compute a derived report without writing to an archived evaluation bundle."""
    bundle, manifest = load_bundle(bundle)
    selected, reports, report_sources = set(manifest["selected_ids"]), [], []
    evaluation_path = bundle / "evaluation.json"
    evaluation = b.read_json(evaluation_path) if evaluation_path.exists() else None

    def read_report(path):
        raw = path.read_bytes()
        return b.parse_json(raw.decode()), {"path": str(path.resolve()), "sha256": b.digest(raw)}

    if report:
        value, source = read_report(local(report))
        require(aggregate(value) or instance_report(value), "not a recognized SWE-bench report")
        reports, report_sources = [value], [source]
    elif evaluation:
        work = Path(evaluation["cwd"])
        require(work.is_absolute() and work.resolve().is_relative_to(bundle / "evaluation") and work.is_dir(), "invalid evaluation workdir")
        candidates, instances = [], []
        for path in sorted(work.rglob("*.json")):
            require(path.resolve().is_relative_to(work.resolve()), "report escapes isolated workdir")
            try:
                value, source = read_report(path)
            except json.JSONDecodeError:
                continue
            if aggregate(value):
                candidates.append((value, source))
            elif path.name == "report.json" and instance_report(value):
                instances.append((value, source))
        require(len(candidates) <= 1, "ambiguous aggregate reports; use --report explicitly")
        for value, source in candidates or instances:
            reports.append(value)
            report_sources.append(source)
    sets, per_instance = {k: set() for k in ID_FIELDS}, {}
    for report in reports:
        if aggregate(report):
            for key, values in report.items():
                if not key.endswith("_ids"):
                    continue
                require(isinstance(values, list) and all(isinstance(i, str) for i in values), "malformed report ID list")
                require(len(set(values)) == len(values) and set(values) <= selected, "duplicate/unknown report IDs")
                if key in sets:
                    sets[key].update(values)
        else:
            for iid, detail in report.items():
                require(iid in selected and iid not in per_instance, "unknown/duplicate per-instance report ID")
                for key in ("resolved", "infra_failure", "patch_is_None", "patch_exists", "patch_successfully_applied"):
                    require(key not in detail or type(detail[key]) is bool, "malformed report boolean")
                per_instance[iid] = detail
    predictions = {r["instance_id"]: r for r in rows_from_bytes((bundle / "predictions.jsonl").read_bytes())}
    grading_failed = evaluation is not None and evaluation.get("returncode") != 0
    rows, counts = [], {k: 0 for k in ("resolved", "unresolved", "grading_infra_error", "not_graded", "empty_patch")}
    for iid in manifest["cohort_ids"]:
        task = manifest["tasks"][iid]
        candidate = task["attempts"][task["selected_attempt"]]
        missing_generation = not candidate["prediction_present"] or (
            not candidate["patch_nonempty"] and candidate["exit_status"] not in (None, "Submitted")
        )
        generated = "missing_generation" if missing_generation else "nonempty_patch" if candidate["patch_nonempty"] else "empty_patch"
        detail = per_instance.get(iid, {})
        status = "not_selected"
        if iid in selected:
            error = any(iid in sets[k] for k in ERROR_FIELDS) or detail.get("infra_failure") is True
            resolved = iid in sets["resolved_ids"] or detail.get("resolved") is True
            unresolved = iid in sets["unresolved_ids"] or detail.get("resolved") is False
            if generated == "missing_generation":
                status = "not_graded"
            elif error or (resolved and unresolved):
                status = "grading_infra_error"
            elif not predictions[iid]["model_patch"] or iid in sets["empty_patch_ids"] or detail.get("patch_is_None") or detail.get("patch_exists") is False:
                status = "empty_patch"
            elif iid in sets["incomplete_ids"]:
                status = "grading_infra_error" if grading_failed else "not_graded"
            else:
                status = ("resolved" if resolved else "unresolved" if unresolved else
                          "grading_infra_error" if grading_failed else "not_graded")
            counts[status] += 1
        rows.append({"instance_id": iid, "selected": iid in selected, "generation_status": generated,
                     "generation_completed": candidate["prediction_present"] and candidate["exit_status"] == "Submitted",
                     "grading_status": status, "selected_candidate": candidate, "all_attempts": accounting(task["attempts"]),
                     "harness_detail": detail or None})
    valid = counts["resolved"] + counts["unresolved"]
    chosen = [manifest["tasks"][i]["attempts"][manifest["tasks"][i]["selected_attempt"]] for i in manifest["selected_ids"]]
    performance = {"schema": 1, "bundle": str(bundle), "manifest_sha256": b.digest((bundle / "manifest.json").read_bytes()),
                   "reports": report_sources, "evaluation": evaluation, "evaluation_sha256": b.digest(evaluation_path.read_bytes()) if evaluation else None,
                   "selected_denominator": len(selected), "cohort_denominator": 10, "counts": counts, "valid_graded_count": valid,
                   "observed_resolved_rate": counts["resolved"] / len(selected) if selected else None,
                   "observed_resolved_rate_kind": "empty_plan" if not selected else "complete_selected_accuracy" if valid == len(selected) else "lower_bound_pipeline_metric",
                   "full_cohort_observed_resolved_rate": counts["resolved"] / 10,
                   "full_cohort_rate_kind": "complete_cohort_accuracy" if valid == 10 else "lower_bound_pipeline_metric",
                   "resolved_rate_among_valid_graded": counts["resolved"] / valid if valid else None,
                   "generation_counts": {k: sum(r["selected"] and r["generation_status"] == k for r in rows)
                                         for k in ("missing_generation", "empty_patch", "nonempty_patch")},
                   "accounting": {"selected_candidates": accounting(chosen),
                                  "selected_task_all_attempts": accounting([a for i in manifest["selected_ids"] for a in manifest["tasks"][i]["attempts"]]),
                                  "all_source_attempts": accounting([a for t in manifest["tasks"].values() for a in t["attempts"]
                                                                      if a["prediction_present"] or a["trajectory_present"]])}, "tasks": rows}
    return performance


def command_collect(args):
    performance = collect_performance(args.bundle, args.report)
    bundle = b.runtime_path(args.bundle)
    rows, counts, valid = performance["tasks"], performance["counts"], performance["valid_graded_count"]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=["instance_id", "selected", "generation_status", "generation_completed", "grading_status",
                                               "logical_model_calls", "cost_known", "cost_usd", "known_cost_subtotal_usd", "prediction_source"])
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, row["selected_candidate"].get(k)) for k in writer.fieldnames})
    for name, raw in (("performance.json", b.json_bytes(performance)), ("performance.csv", stream.getvalue().encode())):
        path = bundle / name
        require(not path.is_symlink(), "performance output must not be a symlink")
        path.write_bytes(raw)  # Derived summaries are refreshable; frozen inputs are never rewritten.
    print(json.dumps({"performance": str(bundle / "performance.json"), "csv": str(bundle / "performance.csv"),
                      "valid_graded_count": valid, "counts": counts, "observed_resolved_rate_kind": performance["observed_resolved_rate_kind"]}))
    return 0


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--run-group", required=True)
    prepare.add_argument("--runs-dir", default="runs")
    prepare.add_argument("--output", required=True)
    prepare.add_argument("--instance-id", action="append")
    prepare.add_argument("--replacement-preds", action="append", default=[])
    prepare.add_argument("--confirm-missing-generation", action="append", default=[], metavar="INSTANCE_ID")
    prepare.add_argument("--model-name")
    data = prepare.add_mutually_exclusive_group(required=True)
    data.add_argument("--download-dataset", action="store_true")
    data.add_argument("--dataset-json")
    prepare.set_defaults(handler=command_prepare)
    grade = sub.add_parser("grade")
    grade.add_argument("--bundle", required=True)
    grade.add_argument("--harness-python", required=True)
    grade.add_argument("--run-id")
    grade.add_argument("--max-workers", type=int, default=1)
    grade.add_argument("--execute", action="store_true")
    grade.set_defaults(handler=command_grade)
    collect = sub.add_parser("collect")
    collect.add_argument("--bundle", required=True)
    collect.add_argument("--report")
    collect.set_defaults(handler=command_collect)
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        return args.handler(args)
    except (ValueError, OSError, KeyError, TypeError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
