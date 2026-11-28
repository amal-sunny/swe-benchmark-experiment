#!/usr/bin/env python3
"""Post-freeze, changed-B-only official grading and full-cohort reporting.

API: export_predictions(output, rows) writes two new native maps and returns
file hashes. The caller writes final-selection.json (the schema-1 contract).
prepare(selection_manifest, output, dataset_json=None, download_dataset=False)
returns bundle metadata. grade is plan-only unless execute=True. collect accepts
an explicit offline harness report only with report_provenance containing
manifest_sha256, report_sha256 and selected_patch_sha256 (an IID/hash map).
report(bundle, existing_a_bundles=(), costs=None) never changes the selection.

Costs, when supplied, are complete attempt lists keyed by archived_review and
attempted_repair, including failed/unselected attempts. Each record uses explicit
cost_known/cost_usd and optional known_cost_subtotal_usd. Omission means unknown,
not zero. These are recorded model costs, not invoices or cache savings.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

# Support both package imports and `python -I research/repair_grading.py`.
if not __package__:
    _name = "_repair_grading_research"
    _root = Path(__file__).resolve().parent
    _spec = importlib.util.spec_from_file_location(_name, _root / "__init__.py",
                                                 submodule_search_locations=[str(_root)])
    _package = importlib.util.module_from_spec(_spec)
    sys.modules[_name] = _package
    _spec.loader.exec_module(_package)
    __package__ = _name

from .common import (BASE, digest, fingerprint, is_sha256, json_bytes, parse_json,
                     read_regular, require, runtime_path)

_spec = importlib.util.spec_from_file_location("_repair_grading_evaluator", BASE / "evaluate.py")
e = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(e)
b = e.b
VALID = {"resolved", "unresolved"}


def _read(path):
    return parse_json(read_regular(Path(path)))


def _cohort():
    raw = read_regular(BASE / "cohort.json")
    cohort = parse_json(raw)
    return cohort, b.validate_cohort(cohort), {digest(raw), fingerprint(cohort)}


def _predictions(rows, expected):
    require(isinstance(rows, list) and [r.get("instance_id") for r in rows if isinstance(r, dict)] == list(expected),
            "selection must contain the exact full cohort in cohort order")
    final, changed = {}, {}
    for row in rows:
        iid = row["instance_id"]
        for key in ("original_eligible", "repair_eligible", "changed"):
            require(type(row.get(key)) is bool, "selection eligibility/changed must be boolean")
        selected, prediction = row.get("selected"), row.get("prediction")
        require(selected in ("A", "B", "missing"), "invalid A/B selection")
        require(row.get("repair_result") is None or isinstance(row["repair_result"], dict), "invalid repair result")
        require(row.get("A_sha256") is None or is_sha256(row["A_sha256"]), "invalid A patch hash")
        if selected == "missing":
            require(prediction is None and row.get("selected_patch_sha256") is None and not row["changed"],
                    "missing selection must stay missing")
            continue
        require(isinstance(prediction, dict) and set(prediction) == {"instance_id", "model_name_or_path", "model_patch"},
                "prediction must contain only native prediction fields")
        require(prediction["instance_id"] == iid and isinstance(prediction["model_patch"], str), "prediction task/patch mismatch")
        require(isinstance(prediction["model_name_or_path"], str) and bool(prediction["model_name_or_path"].strip()),
                "prediction needs model identity")
        sha = digest(prediction["model_patch"].encode())
        require(row.get("selected_patch_sha256") == sha, "selected patch hash mismatch")
        require(is_sha256(row.get("A_sha256")), "selected A/B requires original A identity")
        if selected == "A":
            require(not row["changed"] and sha == row["A_sha256"], "selected A must be unchanged")
        else:
            require(row["original_eligible"] and row["repair_eligible"] and row["changed"]
                    and sha != row["A_sha256"],
                    "selected B must be eligible and changed from A")
            changed[iid] = prediction
        final[iid] = prediction
    return final, changed


def export_predictions(output, rows):
    """Exclusively create changed-preds.json/final-preds.json; never select candidates.

    output may be an existing execution directory. Return {directory, files},
    where files maps the two basenames to their SHA256. Freeze the returned files
    in the caller's execution artifact manifest alongside final-selection.json.
    """
    _, expected, _ = _cohort()
    final, changed = _predictions(rows, expected)
    output = runtime_path(output)
    e.gold_destination(output)
    payloads = {"changed-preds.json": json_bytes(changed), "final-preds.json": json_bytes(final)}
    require(all(not (output / name).exists() and not (output / name).is_symlink() for name in payloads),
            "prediction exports already exist; never overwrite")
    for name, raw in payloads.items():
        b.write_new(output / name, raw)
    return {"directory": str(output), "files": {name: digest(raw) for name, raw in payloads.items()}}


def _selection(path):
    path = runtime_path(path)
    raw = read_regular(path)
    selection = parse_json(raw)
    require(type(selection.get("schema")) is int and selection["schema"] == 1
            and selection.get("mode") == "conditional_repair", "invalid final-selection schema/mode")
    cohort, expected, cohort_hashes = _cohort()
    require(selection.get("cohort_sha256") in cohort_hashes, "selection cohort hash mismatch")
    final, changed = _predictions(selection.get("rows"), expected)
    repair = runtime_path(selection["repair_bundle"]) / "manifest.json"
    repair_raw = read_regular(repair)
    require(digest(repair_raw) == selection.get("repair_manifest_sha256"), "repair manifest source hash mismatch")
    repair_manifest = parse_json(repair_raw)
    sources = {path: raw, repair: repair_raw, BASE / "cohort.json": read_regular(BASE / "cohort.json")}
    if repair_manifest.get('mode') == 'offline_prepared_sparse_repair':
        # Real executions must have the controller's complete immutable export,
        # not an independently edited selection/prediction pair.
        from . import repair_archive
        repair_archive.load_bundle(repair.parent)
        execution_raw = read_regular(path.parent / 'execution-manifest.json')
        sources[path.parent / 'execution-manifest.json'] = execution_raw
        execution = parse_json(execution_raw)
        require(execution.get('repair_manifest_sha256') == selection['repair_manifest_sha256'],
                'execution/repair manifest mismatch')
        for name in ('preflight.json', 'final-selection.json', 'final-selection.sha256',
                     'changed-preds.json', 'final-preds.json'):
            source = path.parent / name
            payload = read_regular(source)
            sources[source] = payload
            require(execution['artifacts'].get(name) == {'sha256': digest(payload), 'bytes': len(payload)},
                    'frozen execution artifact mismatch')
        for row in selection['rows']:
            if row['selected'] != 'B':
                continue
            result = row['repair_result']
            require(result and result.get('instance_id') == row['instance_id']
                    and result.get('status') == 'submitted_B' and result.get('changed') is True
                    and type(result.get('campaign_stop_required')) is bool
                    and result.get('selected_patch') == row['prediction']['model_patch']
                    and result.get('A_sha256') == row['A_sha256'], 'B lacks native repair submission')
            required = {'result.json', 'submitted.patch', 'checks.json', 'repair.traj.json', 'accounting.json'}
            hashes = result.get('artifact_hashes')
            require(isinstance(hashes, dict) and required <= hashes.keys(), 'B lacks native submission artifacts')
            payloads = {}
            for name, meta in hashes.items():
                require(isinstance(name, str) and Path(name).name == name
                        and name not in ('.', '..') and "\\" not in name, 'unsafe repair artifact name')
                source = runtime_path(path.parent / row['instance_id'] / name)
                payload = read_regular(source)
                require(meta == {'sha256': digest(payload), 'bytes': len(payload)}, 'repair artifact hash mismatch')
                sources[source] = payload
                payloads[name] = payload
            patch = row['prediction']['model_patch']
            require(payloads['submitted.patch'] == patch.encode(), 'B prediction differs from native submitted patch')
            saved = parse_json(payloads['result.json'])
            require(saved == dict(result, artifact_hashes={k: v for k, v in hashes.items() if k != 'result.json'}),
                    'native result/selection mismatch')
            trajectory = parse_json(payloads['repair.traj.json'])
            messages, info = trajectory.get('messages'), trajectory.get('info', {})
            require(trajectory.get('instance_id') == row['instance_id']
                    and isinstance(messages, list) and messages and messages[-1].get('role') == 'exit',
                    'native submission task/exit mismatch')
            native_exit = messages[-1].get('extra', {})
            require(native_exit.get('exit_status') == 'Submitted' and native_exit.get('submission') == patch
                    and info.get('native_exit') == native_exit
                    and info.get('exit_status') == 'Submitted' and info.get('submission') == patch,
                    'native Submitted text mismatch')
            require(parse_json(payloads['accounting.json']) == result.get('accounting')
                    and parse_json(payloads['checks.json']) == result.get('checks'),
                    'native accounting/checks/result mismatch')
    require("cohort_sha256" not in repair_manifest or repair_manifest["cohort_sha256"] in cohort_hashes,
            "repair source cohort mismatch")
    require(parse_json(sources[BASE / "cohort.json"]) == cohort, "cohort changed during selection validation")
    default_costs = None
    if "artifacts" in repair_manifest:
        repair_bundle = repair.parent

        def artifact(name):
            source = repair_bundle / name
            artifact_raw = read_regular(source)
            meta = repair_manifest["artifacts"].get(name, {})
            require(meta.get("sha256") == digest(artifact_raw) and meta.get("bytes", len(artifact_raw)) == len(artifact_raw),
                    "repair source artifact hash mismatch")
            sources[source] = artifact_raw
            return artifact_raw

        require(parse_json(artifact("cohort.json")) == cohort, "repair source cohort mismatch")
        original_rows = parse_json(artifact("cohort-status.json"))
        require([r["instance_id"] for r in original_rows] == list(expected), "repair source cohort order mismatch")
        for row, original in zip(selection["rows"], original_rows):
            require((row["original_eligible"], row["repair_eligible"], row["A_sha256"]) ==
                    (original["eligible"], original["repair_eligible"], original["A_sha256"]), "selection differs from original A/routing source")
            if original["eligible"]:
                iid = row["instance_id"]
                patch = artifact(f"seeds/{iid}/A.patch")
                original_prediction = parse_json(artifact(f"seeds/{iid}/prediction.json"))
                require(digest(patch) == row["A_sha256"] and original_prediction["instance_id"] == iid
                        and original_prediction["model_patch"] == patch.decode(), "original A source patch identity mismatch")
                if row["selected"] == "A":
                    require(row["prediction"] == original_prediction, "selected A differs from frozen original prediction")
        default_costs = {"archived_review": ([r["review_metrics"] for r in original_rows if r["review_metrics"] is not None]
                                             if all("review_metrics" in r for r in original_rows) else None),
                         "attempted_repair": [(r["repair_result"].get("accounting") or {}) for r in selection["rows"]
                                              if r["repair_result"] is not None]}
        if 'source-audit.json' in repair_manifest['artifacts']:
            source_audit = parse_json(artifact('source-audit.json'))
            default_costs['original_all_attempts'] = [a['metrics'] for a in source_audit['original_accounting']['attempts']]
    sidecar = path.with_suffix(".sha256")
    if sidecar.exists():
        sidecar_raw = read_regular(sidecar)
        require(sidecar_raw.decode().strip() == digest(raw), "selection manifest hash mismatch")
        sources[sidecar] = sidecar_raw
    for name, predictions in (("changed-preds.json", changed), ("final-preds.json", final)):
        source = path.parent / name
        prediction_raw = read_regular(source)
        require(parse_json(prediction_raw) == predictions, name + " differs from frozen selection")
        sources[source] = prediction_raw
    return selection, cohort, expected, changed, sources, default_costs


def grading_setup(manifest):
    """All semantic harness options: the existing evaluator supplies only split=test.

    Other harness options remain pinned defaults of this exact harness commit.
    Paths, run IDs, Python executable and worker count are not grading semantics.
    """
    return {"harness_commit": manifest["harness_commit"],
            "dataset": {k: manifest["dataset"][k] for k in ("name", "revision", "split")},
            "harness_config": {"split": "test", "other_options": "pinned_harness_defaults"}}


def prepare(selection_manifest, output, dataset_json=None, download_dataset=False):
    selection, cohort, expected, changed, sources, default_costs = _selection(selection_manifest)
    destination = e.gold_destination(output)
    require(not destination.exists(), "bundle already exists; never overwrite")
    require(not (download_dataset and dataset_json is not None), "choose a dataset snapshot OR explicit download")
    selected = list(changed)
    task_fingerprints = {}
    # Do not even read/probe a dataset path or import datasets for an empty plan.
    gold = {}
    if selected:
        require(dataset_json is not None or download_dataset, "changed B requires full dataset JSON or explicit download")
        if download_dataset:
            with b.local_environment(b.cache_environment()):
                from datasets import load_dataset
                data = list(load_dataset(cohort["dataset"]["name"], revision=cohort["dataset"]["revision"],
                                         split=cohort["dataset"]["split"], token=False,
                                         cache_dir=str(b.runtime_path(".runtime/cache/huggingface/datasets"))))
        else:
            path = e.local(dataset_json)
            dataset_raw = read_regular(path)
            data = e.rows_from_bytes(dataset_raw)
            sources[path] = dataset_raw
        for row in data:
            require(isinstance(row, dict), "dataset rows must be objects")
            iid = row.get("instance_id")
            if iid in expected:
                require(iid not in task_fingerprints, "duplicate cohort dataset ID")
                task_fingerprints[iid] = fingerprint(row)
            if iid not in changed:
                continue
            require(iid not in gold, "duplicate selected dataset ID")
            require(all(row.get(k) == expected[iid][k] for k in ("repo", "base_commit")), "gold repository/base commit mismatch")
            require(all(isinstance(row.get(k), str) and row[k] for k in ("patch", "test_patch", "version")), "missing gold/test fields")
            for key in ("FAIL_TO_PASS", "PASS_TO_PASS"):
                tests = parse_json(row[key]) if isinstance(row.get(key), str) else row.get(key)
                require(isinstance(tests, list) and all(isinstance(t, str) for t in tests), "invalid test lists")
            gold[iid] = row
        require(set(gold) == set(selected), "dataset is missing selected IDs")
    require(all(not p.is_relative_to(destination) for p in sources), "bundle overlaps input sources")
    tasks = {}
    for row in selection["rows"]:
        # Accounting/original A lives separately in final_selection, never solver inputs.
        stats = e.trajectory_stats({})
        stats.update(prediction_present=row["selected"] == "B", trajectory_present=False,
                     patch_nonempty=row["selected"] == "B" and bool(row["prediction"]["model_patch"].strip()), exit_status="Submitted" if row["selected"] == "B" else None)
        tasks[row["instance_id"]] = {"attempts": [stats], "selected_attempt": 0}
    payloads = {"predictions.jsonl": b.jsonl_bytes([changed[i] for i in selected]),
                "dataset.jsonl": b.jsonl_bytes([gold[i] for i in selected])}
    manifest = {"schema": 1, "mode": "conditional_repair", "run_group": "conditional-repair",
                "harness_commit": e.HARNESS_COMMIT, "dataset": cohort["dataset"],
                "dataset_origin": "not_required_empty_plan" if not selected else "download" if download_dataset else str(e.local(dataset_json)),
                "cohort_ids": list(expected), "selected_ids": selected, "selected_denominator": len(selected), "cohort_denominator": 10,
                "empty_plan": not selected, "tasks": tasks, "final_selection": selection,
                "grading_task_sha256": task_fingerprints,
                "selection_manifest_sha256": digest(sources[runtime_path(selection_manifest)]),
                "default_cost_records": default_costs,
                "selected_patch_sha256": {i: digest(changed[i]["model_patch"].encode()) for i in selected},
                "sources": [{"path": str(p), "status": "present", "sha256": digest(raw)} for p, raw in sources.items()],
                "files": {n: digest(raw) for n, raw in payloads.items()},
                "tool_sha256": {p.name: digest(read_regular(p)) for p in (Path(__file__), Path(e.__file__), Path(b.__file__))}}
    manifest["grading_setup"] = grading_setup(manifest)
    payloads["manifest.json"] = json_bytes(manifest)
    payloads["manifest.sha256"] = (digest(payloads["manifest.json"]) + "\n").encode()
    require(all(read_regular(p) == raw for p, raw in sources.items()), "source input changed during preparation")
    destination.mkdir(parents=True, exist_ok=False)
    for name, raw in payloads.items():
        b.write_new(destination / name, raw)
    return {"bundle": str(destination), "manifest_sha256": digest(payloads["manifest.json"]),
            "changed_count": len(selected), "cohort_denominator": 10, "empty_plan": not selected}


def _bundle(bundle):
    bundle, manifest = e.load_bundle(bundle)
    require(manifest.get("mode") == "conditional_repair", "not a changed-only repair grading bundle")
    require(manifest.get("tool_sha256") == {p.name: digest(read_regular(p)) for p in
            (Path(__file__), Path(e.__file__), Path(b.__file__))}, "grading tool source drift")
    selection, _, _, changed, _, default_costs = _selection(manifest["sources"][0]["path"])
    require(manifest.get("default_cost_records") == default_costs, "frozen cost records differ from source")
    require(selection == manifest["final_selection"] and list(changed) == manifest["selected_ids"], "frozen selection differs from bundle")
    require(manifest.get("grading_setup") == grading_setup(manifest), "grading setup mismatch")
    predictions = e.rows_from_bytes((bundle / "predictions.jsonl").read_bytes())
    # Empty JSONL is parsed as [] by the evaluator helper.
    require(predictions == list(changed.values()), "harness predictions differ from changed B selection")
    require(manifest["selected_patch_sha256"] == {i: digest(p["model_patch"].encode()) for i, p in changed.items()},
            "bundle selected patch hash mismatch")
    return bundle, manifest


def grade(bundle, harness_python=None, *, execute=False, max_workers=1, run_id=None):
    bundle, manifest = _bundle(bundle)
    if not manifest["selected_ids"]:
        return {"mode": "empty_plan", "execute": False, "changed_count": 0, "cohort_denominator": 10}
    require(harness_python is not None, "changed B requires --harness-python")
    return e.command_grade(argparse.Namespace(bundle=str(bundle), harness_python=str(harness_python), execute=execute,
                                            max_workers=max_workers, run_id=run_id))


def _patches(bundle, manifest):
    rows = e.rows_from_bytes(read_regular(bundle / "predictions.jsonl"))
    require([r["instance_id"] for r in rows] == manifest["selected_ids"], "graded prediction order/IDs mismatch")
    return {r["instance_id"]: digest(r["model_patch"].encode()) for r in rows}


def _evaluation(bundle, manifest, evaluation):
    """Bind reports to the evaluator's exact command, not a task/model filename."""
    require(isinstance(evaluation, dict) and evaluation.get("mode") == "execute"
            and evaluation.get("harness_commit") == e.HARNESS_COMMIT, "unverified grading execution")
    command = evaluation.get("command")
    run_id = evaluation.get("run_id")
    require(isinstance(run_id, str) and bool(b.SLUG.fullmatch(run_id)), "invalid grading run ID")
    require(isinstance(command, list) and len(command) >= 2, "missing grading command")
    workers = command[-3] if len(command) >= 3 else ""
    require(isinstance(workers, str) and workers.isdigit() and int(workers) >= 1, "invalid worker configuration")
    expected = [command[0], "-I", "-B", "-m", "swebench.harness.run_evaluation", "--dataset_name", str(bundle / "dataset.jsonl"),
                "--split", "test", "--predictions_path", str(bundle / "predictions.jsonl"), "--instance_ids", *manifest["selected_ids"],
                "--max_workers", workers, "--run_id", run_id]
    require(command == expected and Path(command[0]).is_absolute(), "grading command/setup mismatch")
    require(evaluation.get("cwd") == str(bundle / "evaluation" / run_id), "grading workdir mismatch")
    installed = evaluation.get("installed_harness", {})
    require(installed.get("direct_url", {}).get("vcs_info", {}).get("commit_id") == e.HARNESS_COMMIT,
            "grading installed harness provenance mismatch")


def collect(bundle, harness_report=None, report_provenance=None):
    """Collect new B only. Explicit offline reports must carry task/patch binding."""
    bundle, manifest = _bundle(bundle)
    provenance = None
    if harness_report is not None:
        require(report_provenance is not None, "explicit report requires manifest/patch provenance")
        provenance = _read(report_provenance) if isinstance(report_provenance, (str, Path)) else report_provenance
        require(isinstance(provenance, dict) and provenance.get("manifest_sha256") == digest(read_regular(bundle / "manifest.json"))
                and provenance.get("selected_patch_sha256") == _patches(bundle, manifest)
                and provenance.get("report_sha256") == digest(read_regular(Path(harness_report))), "report source/task/patch provenance mismatch")
    elif manifest["selected_ids"] and (bundle / "evaluation.json").exists():
        _evaluation(bundle, manifest, _read(bundle / "evaluation.json"))
    e.command_collect(argparse.Namespace(bundle=str(bundle), report=str(harness_report) if harness_report is not None else None))
    performance_path = bundle / "performance.json"
    result = _read(performance_path)
    result.update(selected_patch_sha256=_patches(bundle, manifest), grading_setup=manifest["grading_setup"],
                  offline_report_provenance=provenance)
    performance_path.write_bytes(json_bytes(result))
    return result


def _verified_performance(value):
    bundle, manifest = e.load_bundle(value)
    performance = _read(bundle / "performance.json")
    require(performance.get("manifest_sha256") == digest(read_regular(bundle / "manifest.json")), "performance manifest binding mismatch")
    patches = _patches(bundle, manifest)
    require("selected_patch_sha256" not in performance or performance["selected_patch_sha256"] == patches,
            "performance task/patch binding mismatch")
    setup = grading_setup(manifest)
    require("grading_setup" not in performance or performance["grading_setup"] == setup, "performance grading setup mismatch")
    reports = performance.get("reports", [])
    for source in reports:
        require(digest(read_regular(Path(source["path"]))) == source["sha256"], "grading report source hash mismatch")
    # Fresh offline fixtures must be explicitly bound; historical official runs
    # must have a verified command/installed pin and reports inside its workdir.
    offline = performance.get("offline_report_provenance")
    if offline is not None:
        require(offline.get("manifest_sha256") == performance["manifest_sha256"]
                and offline.get("selected_patch_sha256") == patches and len(reports) == 1
                and offline.get("report_sha256") == reports[0]["sha256"], "offline report provenance mismatch")
    elif reports:
        evaluation = performance.get("evaluation")
        _evaluation(bundle, manifest, evaluation)
        evaluation_raw = read_regular(bundle / "evaluation.json")
        require(parse_json(evaluation_raw) == evaluation and digest(evaluation_raw) == performance.get("evaluation_sha256"),
                "grading execution source mismatch")
        require(all(Path(s["path"]).is_relative_to(Path(evaluation["cwd"])) for s in reports), "report not from bound grading workdir")
    rows = performance.get("tasks")
    require(isinstance(rows, list) and [r.get("instance_id") for r in rows] == manifest["cohort_ids"], "performance task order/IDs mismatch")
    require(all(type(r.get("selected")) is bool and r["selected"] == (r["instance_id"] in patches) for r in rows), "performance selected task mismatch")
    require(bool(reports) or not any(r.get("grading_status") in VALID for r in rows), "grades have no report provenance")
    # Recompute status from the bound raw reports, rather than trusting a mutable
    # performance summary whose task labels could have been swapped.
    explicit = reports[0]["path"] if offline is not None else None
    recomputed = e.collect_performance(bundle, explicit)
    require([(r["instance_id"], r["grading_status"]) for r in rows] ==
            [(r["instance_id"], r["grading_status"]) for r in recomputed["tasks"]], "performance task grades differ from bound reports")
    return manifest, patches, {r["instance_id"]: r for r in rows}, performance


def _costs(records):
    if records is None:
        return {"attempt_count": None, "cost_known": False, "cost_usd": None,
                "known_cost_subtotal_usd": None, "logical_model_calls": None}
    require(isinstance(records, list) and all(isinstance(r, dict) for r in records), "costs must be complete attempt lists")
    normalized = []
    for record in records:
        known = record.get("cost_known") is True and b.known_amount(record.get("cost_usd"))
        subtotal = record.get("cost_usd") if known else record.get("known_cost_subtotal_usd")
        normalized.append({"cost_known": known, "cost_usd": record.get("cost_usd") if known else None,
                           "known_cost_subtotal_usd": subtotal if b.known_amount(subtotal) else None,
                           "logical_model_calls": record.get("logical_model_queries", record.get("logical_model_calls"))})
    if not normalized:  # An explicitly complete empty phase, unlike omitted costs.
        return {"attempt_count": 0, "cost_known": True, "cost_usd": 0,
                "known_cost_subtotal_usd": 0, "logical_model_calls": 0}
    return e.accounting(normalized)


def report(bundle, existing_a_bundles=(), costs=None):
    """Full original-ten denominator. Insufficient A provenance => reuse_pending.

    existing_a_bundles are archived evaluator bundle paths, not raw label maps.
    Conflicting verified grades fail closed. New grades never change A/B selection.
    """
    bundle, manifest = _bundle(bundle)
    new = _verified_performance(bundle) if (bundle / "performance.json").exists() else None
    existing, provenance, rejected = {}, [], []
    for source in existing_a_bundles:
        try:
            old, patches, tasks, performance = _verified_performance(source)
            require(grading_setup(old) == manifest["grading_setup"], "A grading setup/dataset revision mismatch")
        except (ValueError, OSError, KeyError, TypeError) as exc:
            rejected.append({"bundle": str(source), "reason": str(exc)})
            continue
        actual_tasks = {r['instance_id']: fingerprint(r) for r in
                        e.rows_from_bytes(read_regular(runtime_path(source) / 'dataset.jsonl'))}
        provenance.append({"bundle": str(source), "manifest_sha256": performance["manifest_sha256"],
                           "grading_setup": grading_setup(old), "selected_patch_sha256": patches,
                           "grading_task_sha256": actual_tasks,
                           "dataset_snapshot_sha256": old["files"]["dataset.jsonl"], "reports": performance["reports"],
                           "evaluation": performance.get("evaluation"), "evaluation_sha256": performance.get("evaluation_sha256")})
        for iid, sha in patches.items():
            if manifest['selected_ids'] and (iid not in manifest['grading_task_sha256']
                    or actual_tasks.get(iid) != manifest['grading_task_sha256'][iid]):
                rejected.append({'bundle': str(source), 'instance_id': iid,
                                 'reason': 'grading task contents differ or lack reference fingerprint'})
                continue
            key = (iid, sha)
            status = tasks[iid]["grading_status"]
            if status in VALID:
                require(key not in existing or existing[key] == status, "conflicting verified A grades")
                existing[key] = status
    rows = []
    for selected in manifest["final_selection"]["rows"]:
        iid = selected["instance_id"]
        baseline_status = existing.get((iid, selected["A_sha256"]), "reuse_pending") if selected["A_sha256"] else "missing"
        if selected["selected"] == "missing":
            status, origin = "missing", "no_new_grading"
        elif selected["selected"] == "A":
            status, origin = baseline_status, "existing_A" if baseline_status in VALID else "no_new_grading"
        else:
            status = new[2][iid]["grading_status"] if new else "not_graded"
            origin = "new_B"
        comparison = ("gain" if baseline_status == "unresolved" and status == "resolved" else
                      "regression" if baseline_status == "resolved" and status == "unresolved" else
                      "unchanged" if baseline_status in VALID and status in VALID else "unknown")
        rows.append({"instance_id": iid, "selected": selected["selected"], "changed": selected["changed"],
                     "A_sha256": selected["A_sha256"], "selected_patch_sha256": selected["selected_patch_sha256"],
                     "A_grading_status": baseline_status, "grading_status": status, "grade_origin": origin, "comparison": comparison,
                     "patch_nonempty": bool(selected["prediction"] and selected["prediction"]["model_patch"].strip()),
                     "generation_status": ("missing_generation" if selected["prediction"] is None else
                                           "nonempty_patch" if selected["prediction"]["model_patch"].strip() else "empty_patch")})
    counts = {s: sum(r["grading_status"] == s for r in rows) for s in sorted({r["grading_status"] for r in rows})}
    costs = (manifest.get("default_cost_records") or {}) if costs is None else costs
    require(isinstance(costs, dict) and set(costs) <= {"archived_review", "attempted_repair", "original_all_attempts"}, "invalid cost phases")
    accounting = {key: _costs(costs.get(key)) for key in ("archived_review", "attempted_repair")}
    original_costs = _costs(costs.get('original_all_attempts'))
    known = all(v["cost_known"] for v in accounting.values())
    subtotals = [v["known_cost_subtotal_usd"] for v in accounting.values() if v["known_cost_subtotal_usd"] is not None]
    result = {"schema": 1, "mode": "conditional_repair", "selection_manifest_sha256": manifest["selection_manifest_sha256"],
              "cohort_denominator": 10, "changed_count": len(manifest["selected_ids"]), "grading_setup": manifest["grading_setup"],
              "counts": counts, "observed_resolved_rate": counts.get("resolved", 0) / 10,
              "rate_kind": "complete_cohort_accuracy" if sum(counts.get(s, 0) for s in VALID) == 10 else "lower_bound_pipeline_metric",
              "comparisons": {s: sum(r["comparison"] == s for r in rows) for s in ("gain", "regression", "unchanged", "unknown")},
              "net_observed_resolved_gain": sum(r['comparison'] == 'gain' for r in rows) - sum(r['comparison'] == 'regression' for r in rows),
              "accounting": {**accounting, "cost_known": known, "cost_usd": sum(v["cost_usd"] for v in accounting.values()) if known else None,
                             "known_cost_subtotal_usd": sum(subtotals) if subtotals else None,
                             "original_all_attempts": original_costs,
                             "standalone_cost_known": known and original_costs['cost_known'],
                             "standalone_cost_usd": (sum(v['cost_usd'] for v in accounting.values()) + original_costs['cost_usd']
                                                     if known and original_costs['cost_known'] else None),
                             "note": "Additional-policy costs include all archived-review and attempted-repair costs, including failures/unselected. Original attempts are separate and counted once in standalone cost. Recorded model costs, not invoices/cache savings; unknown is not zero."},
              "existing_A_provenance": provenance, "rejected_A_provenance": rejected,
              "new_B_provenance": ({"manifest_sha256": new[3]["manifest_sha256"], "selected_patch_sha256": new[1],
                                     "grading_setup": manifest["grading_setup"], "reports": new[3]["reports"],
                                     "evaluation": new[3].get("evaluation"), "evaluation_sha256": new[3].get("evaluation_sha256")}
                                    if new else None), "tasks": rows}
    path = bundle / "repair-performance.json"
    require(not path.is_symlink(), "report output must not be a symlink")
    path.write_bytes(json_bytes(result))
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--selection-manifest", required=True)
    p.add_argument("--output", required=True)
    data = p.add_mutually_exclusive_group()
    data.add_argument("--dataset-json")
    data.add_argument("--download-dataset", action="store_true")
    p = sub.add_parser("grade")
    p.add_argument("--bundle", required=True)
    p.add_argument("--harness-python")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--run-id")
    p.add_argument("--max-workers", type=int, default=1)
    p = sub.add_parser("collect")
    p.add_argument("--bundle", required=True)
    p.add_argument("--report", dest="harness_report")
    p.add_argument("--report-provenance")
    p = sub.add_parser("report")
    p.add_argument("--bundle", required=True)
    p.add_argument("--existing-a-bundle", action="append", default=[], dest="existing_a_bundles")
    p.add_argument("--costs-json")
    args = vars(cli.parse_args(argv))
    command = args.pop("command")
    try:
        if command == "report":
            costs_path = args.pop("costs_json")
            args["costs"] = _read(costs_path) if costs_path else None
        result = globals()[command](**args)
    except (ValueError, OSError, KeyError, TypeError, ImportError) as exc:
        print("error: " + str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return result if type(result) is int else 0


if __name__ == "__main__":
    raise SystemExit(main())
