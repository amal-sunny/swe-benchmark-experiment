"""Synthetic offline changed-only grading; all external boundaries are blocked."""
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import argparse
import builtins
import io
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest import mock

from . import common, repair_archive, repair_grading as g


class RepairGradingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="repair-grading-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for obj in (g, g.e, g.b, common, common.baseline):
            p = mock.patch.object(obj, "BASE", self.root)
            p.start()
            self.addCleanup(p.stop)
        for obj, name in ((socket, "socket"), (subprocess, "run"), (subprocess, "Popen")):
            p = mock.patch.object(obj, name, side_effect=AssertionError("external execution forbidden"))
            value = p.start()
            self.addCleanup(p.stop)
            if name == "run":
                self.process = value
        original_import = builtins.__import__

        def isolated_import(name, *args, **kwargs):
            if name.split(".")[0] in {"datasets", "docker", "litellm", "swebench"}:
                raise AssertionError("external dependency import forbidden: " + name)
            return original_import(name, *args, **kwargs)

        p = mock.patch("builtins.__import__", side_effect=isolated_import)
        p.start()
        self.addCleanup(p.stop)
        self.instances = [{"instance_id": f"repo{i}__proj-{i}", "repo": f"repo{i}/proj", "base_commit": f"{i:040x}"} for i in range(10)]
        self.ids = [r["instance_id"] for r in self.instances]
        self.cohort = {"dataset": {"name": "SWE-bench/SWE-bench_Lite", "revision": "f" * 40, "split": "test"},
                       "instances": self.instances, "shards": {s: self.ids[i * 2:i * 2 + 2] for i, s in enumerate("abcde")}}
        self.write(self.root / "cohort.json", self.cohort)
        (self.root / "baseline.py").write_text("# synthetic provenance fixture\n")
        self.dataset = self.write(self.root / "gold.json", [{**r, "patch": "private-gold", "test_patch": "private-test",
                    "version": "1", "FAIL_TO_PASS": ["hidden-test"], "PASS_TO_PASS": []} for r in self.instances])
        self.repair = self.root / "runs/repair"
        self.write(self.repair / "manifest.json", {"schema": 1, "cohort_sha256": common.fingerprint(self.cohort)})
        self.execution = self.root / "runs/execution"
        self.rows = []
        for i, iid in enumerate(self.ids):
            patch = f"original-A-{i}"
            self.rows.append({"instance_id": iid, "original_eligible": i < 9, "repair_eligible": i < 2,
                "selected": "A" if i < 9 else "missing", "changed": False,
                "A_sha256": g.digest(patch.encode()) if i < 9 else None,
                "selected_patch_sha256": g.digest(patch.encode()) if i < 9 else None,
                "prediction": {"instance_id": iid, "model_name_or_path": "synthetic-model", "model_patch": patch} if i < 9 else None,
                "repair_result": None})

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(g.json_bytes(value))
        return path

    def freeze(self, changed=(0,), patches=None):
        for i in changed:
            submitted = patches[i] if patches is not None else f"repaired-B-{i}"
            self.rows[i].update(selected="B", changed=True, repair_result={"attempted": True, "private_review": "never-to-harness"},
                selected_patch_sha256=g.digest(submitted.encode()),
                prediction={"instance_id": self.ids[i], "model_name_or_path": "repair-model", "model_patch": submitted})
        self.export = g.export_predictions(self.execution, self.rows)
        self.selection = self.write(self.execution / "final-selection.json", {"schema": 1, "mode": "conditional_repair",
                "repair_bundle": str(self.repair), "repair_manifest_sha256": g.digest((self.repair / "manifest.json").read_bytes()),
                "cohort_sha256": common.fingerprint(self.cohort), "rows": self.rows})
        return self.selection

    def prepare(self, changed=(0,), name="eval", **kwargs):
        if not hasattr(self, "selection"):
            self.freeze(changed)
        output = self.root / "runs" / name
        with redirect_stdout(io.StringIO()):
            result = g.prepare(self.selection, output, **kwargs)
        return output, result

    def provenance(self, bundle, raw_report):
        _, manifest = g.e.load_bundle(bundle)
        return {"manifest_sha256": g.digest((bundle / "manifest.json").read_bytes()),
                "selected_patch_sha256": g._patches(bundle, manifest), "report_sha256": g.digest(raw_report.read_bytes())}

    def collect(self, bundle, statuses):
        raw_report = self.write(bundle / "offline-report.json", {iid: {"resolved": status} for iid, status in statuses.items()})
        provenance = self.provenance(bundle, raw_report)
        with redirect_stdout(io.StringIO()):
            return g.collect(bundle, raw_report, provenance)

    def archive(self):
        """Existing unmodified run-group preparation/collection, not repair prepare."""
        for i, iid in enumerate(self.ids[:9]):
            directory = self.root / "runs" / ("abcde"[i // 2] + "-original")
            path = directory / "preds.json"
            predictions = json.loads(path.read_text()) if path.exists() else {}
            predictions[iid] = {"instance_id": iid, "model_name_or_path": "synthetic-model", "model_patch": f"original-A-{i}"}
            self.write(path, predictions)
            self.write(directory / iid / f"{iid}.traj.json", {"info": {"exit_status": "Submitted", "model_stats": {"api_calls": 1}},
                "messages": [{"role": "assistant", "extra": {"cost_known": True, "cost_usd": .1}}]})
        output = self.root / "runs/archive-eval"
        with redirect_stdout(io.StringIO()):
            g.e.command_prepare(argparse.Namespace(run_group="original", output=str(output), runs_dir="runs", instance_id=None,
                    replacement_preds=[], confirm_missing_generation=[], model_name=None, download_dataset=False, dataset_json=str(self.dataset)))
            raw_report = self.write(output / "offline-report.json", {self.ids[0]: {"resolved": True}, self.ids[1]: {"resolved": False}})
            g.e.command_collect(argparse.Namespace(bundle=str(output), report=str(raw_report)))
        performance = g._read(output / "performance.json")
        performance["offline_report_provenance"] = self.provenance(output, raw_report)
        self.write(output / "performance.json", performance)
        return output

    def report(self, bundle, *args, **kwargs):
        with redirect_stdout(io.StringIO()):
            return g.report(bundle, *args, **kwargs)

    def test_sparse_export_preserves_A_and_missing_and_refuses_overwrite(self):
        self.freeze((0, 1))
        changed = g._read(self.execution / "changed-preds.json")
        final = g._read(self.execution / "final-preds.json")
        self.assertEqual(list(changed), self.ids[:2])
        self.assertEqual(len(final), 9)
        self.assertNotIn(self.ids[-1], final)
        self.assertEqual(final[self.ids[2]]["model_patch"], "original-A-2")
        for name, sha in self.export["files"].items():
            self.assertEqual(g.digest((self.execution / name).read_bytes()), sha)
        with self.assertRaises(ValueError):
            g.export_predictions(self.execution, self.rows)

    def test_selection_type_hash_nochange_and_eligibility_invariants(self):
        self.freeze()
        original = g._read(self.selection)
        mutations = [("changed", False), ("original_eligible", False), ("repair_eligible", False),
                     ("selected_patch_sha256", "0" * 64), ("A_sha256", self.rows[0]["selected_patch_sha256"]),
                     ("selected", "A"), ("selected", "missing"), ("changed", 1)]
        for key, value in mutations:
            with self.subTest(key=key, value=value):
                invalid = deepcopy(original)
                invalid["rows"][0][key] = value
                self.write(self.selection, invalid)
                with self.assertRaises(ValueError):
                    g.prepare(self.selection, self.root / "runs/invalid", self.dataset)
        invalid = deepcopy(original)
        invalid["rows"].reverse()
        self.write(self.selection, invalid)
        with self.assertRaisesRegex(ValueError, "cohort order"):
            g.prepare(self.selection, self.root / "runs/invalid", self.dataset)

    def test_source_cohort_repair_manifest_and_prediction_map_tampering(self):
        self.freeze()
        for path, value in ((self.execution / "changed-preds.json", {}), (self.execution / "final-preds.json", {}),
                            (self.repair / "manifest.json", {"tampered": True}), (self.root / "cohort.json", {**self.cohort, "note": "changed"})):
            with self.subTest(path=path):
                raw = path.read_bytes()
                self.write(path, value)
                with self.assertRaises(ValueError):
                    g.prepare(self.selection, self.root / "runs/invalid", self.dataset)
                path.write_bytes(raw)

    def test_zero_changes_never_reads_dataset_or_probes_harness_even_execute(self):
        self.freeze(())
        for index, kwargs in enumerate(({"dataset_json": "/nonexistent/dataset"}, {"download_dataset": True}, {})):
            bundle, info = self.prepare(name=f"zero-{index}", **kwargs)
            self.assertTrue(info["empty_plan"])
            self.assertEqual((bundle / "predictions.jsonl").read_bytes(), b"")
            self.assertEqual((bundle / "dataset.jsonl").read_bytes(), b"")
            with mock.patch.object(g.e, "command_grade", side_effect=AssertionError("must not launch")):
                self.assertEqual(g.grade(bundle, execute=True)["mode"], "empty_plan")
            with redirect_stdout(io.StringIO()):
                # The old evaluator entry point is also safe for a compatible empty bundle.
                self.assertEqual(g.e.command_grade(argparse.Namespace(bundle=bundle)), 0)
                perf = g.collect(bundle)
            self.assertEqual(perf["selected_denominator"], 0)
            self.assertIsNone(perf["observed_resolved_rate"])
            self.assertEqual(perf["observed_resolved_rate_kind"], "empty_plan")
            result = self.report(bundle)
            self.assertEqual(len(result["tasks"]), 10)
            self.assertEqual(result["counts"], {"missing": 1, "reuse_pending": 9})
        self.process.assert_not_called()

    def test_changed_requires_dataset_and_only_changed_native_fields_reach_harness(self):
        self.freeze((0, 1))
        with self.assertRaisesRegex(ValueError, "requires full dataset"):
            self.prepare()
        bundle, info = self.prepare(dataset_json=self.dataset)
        self.assertEqual(info["changed_count"], 2)
        predictions = g.e.rows_from_bytes((bundle / "predictions.jsonl").read_bytes())
        self.assertEqual(predictions, [r["prediction"] for r in self.rows[:2]])
        self.assertNotIn("private_review", (bundle / "predictions.jsonl").read_text())
        self.assertNotIn("original-A", (bundle / "predictions.jsonl").read_text())
        self.assertEqual(len(g.e.rows_from_bytes((bundle / "dataset.jsonl").read_bytes())), 2)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(g.grade(bundle, "/synthetic/python"), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["mode"], "plan_only")
        self.assertIn(self.ids[0], plan["command"])
        self.assertNotIn(self.ids[2], plan["command"])
        self.process.assert_not_called()

    def test_dataset_source_repo_base_commit_and_fields_checked(self):
        self.freeze()
        original = g._read(self.dataset)
        for key, value in (("repo", "wrong/repo"), ("base_commit", "e" * 40), ("test_patch", ""), ("FAIL_TO_PASS", "{}")):
            with self.subTest(key=key):
                rows = deepcopy(original)
                rows[0][key] = value
                self.write(self.dataset, rows)
                with self.assertRaises(ValueError):
                    self.prepare(dataset_json=self.dataset)
        self.write(self.dataset, original[1:])
        with self.assertRaisesRegex(ValueError, "missing selected"):
            self.prepare(dataset_json=self.dataset)

    def test_bundle_and_source_tamper_fail_before_grader(self):
        bundle, _ = self.prepare(dataset_json=self.dataset)
        for path in (bundle / "predictions.jsonl", self.selection, self.dataset):
            raw = path.read_bytes()
            path.write_bytes(raw + b" ")
            with self.assertRaises(ValueError):
                g.grade(bundle, "/synthetic/python", execute=True)
            path.write_bytes(raw)
        self.process.assert_not_called()

    def test_explicit_report_requires_bound_task_patch_and_raw_report_hash(self):
        bundle, _ = self.prepare(dataset_json=self.dataset)
        raw_report = self.write(bundle / "raw.json", {self.ids[0]: {"resolved": True}})
        with self.assertRaisesRegex(ValueError, "requires manifest/patch"):
            g.collect(bundle, raw_report)
        original = self.provenance(bundle, raw_report)
        for key, value in (("manifest_sha256", "0" * 64), ("selected_patch_sha256", {self.ids[1]: self.rows[0]["selected_patch_sha256"]}),
                           ("selected_patch_sha256", {self.ids[0]: self.rows[0]["A_sha256"]}), ("report_sha256", "0" * 64)):
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError, "provenance mismatch"):
                    g.collect(bundle, raw_report, {**original, key: value})
        with redirect_stdout(io.StringIO()):
            perf = g.collect(bundle, raw_report, original)
        self.assertEqual(perf["counts"]["resolved"], 1)

    def test_full_ten_report_reuses_only_same_patch_and_keeps_regressed_B(self):
        old = self.archive()
        bundle, _ = self.prepare(changed=(0, 1), dataset_json=self.dataset)
        self.collect(bundle, {self.ids[0]: False, self.ids[1]: True})
        immutable = {p: p.read_bytes() for p in old.rglob("*") if p.is_file()}
        result = self.report(bundle, [old], costs={"archived_review": [{"cost_known": True, "cost_usd": .2}],
                "attempted_repair": [{"cost_known": True, "cost_usd": .3}, {"cost_known": False, "known_cost_subtotal_usd": .1}]})
        self.assertEqual(result["cohort_denominator"], 10)
        self.assertEqual(len(result["tasks"]), 10)
        self.assertEqual(result["comparisons"], {"gain": 1, "regression": 1, "unchanged": 0, "unknown": 8})
        self.assertEqual(result["tasks"][0]["selected"], "B")
        self.assertEqual(result["tasks"][0]["grading_status"], "unresolved")
        self.assertEqual(result["tasks"][-1]["grading_status"], "missing")
        self.assertEqual(result["observed_resolved_rate"], .1)
        self.assertIsNone(result["accounting"]["cost_usd"])
        self.assertAlmostEqual(result["accounting"]["known_cost_subtotal_usd"], .6)
        self.assertEqual(result["accounting"]["attempted_repair"]["attempt_count"], 2)
        self.assertEqual(immutable, {p: p.read_bytes() for p in old.rglob("*") if p.is_file()})

    def test_A_only_matching_patch_is_reused_and_missing_stays_missing(self):
        old = self.archive()
        self.freeze(())
        # A provenance for task 0 is real, but a different patch must not reuse it.
        selection = g._read(self.selection)
        row = selection["rows"][0]
        row["prediction"]["model_patch"] = "different-A"
        row["selected_patch_sha256"] = row["A_sha256"] = g.digest(b"different-A")
        self.write(self.selection, selection)
        predictions = g._read(self.execution / "final-preds.json")
        predictions[self.ids[0]] = row["prediction"]
        self.write(self.execution / "final-preds.json", predictions)
        bundle, _ = self.prepare()
        result = self.report(bundle, [old])
        self.assertEqual(result["tasks"][0]["grading_status"], "reuse_pending")
        self.assertEqual(result["tasks"][1]["grading_status"], "unresolved")
        self.assertEqual(result["tasks"][-1]["grading_status"], "missing")
        self.assertIsNone(result["accounting"]["cost_usd"])
        self.assertIsNone(result["accounting"]["archived_review"]["attempt_count"])

    def test_reject_swapped_task_grades_in_mutable_performance_summary(self):
        bundle, _ = self.prepare(changed=(0, 1), dataset_json=self.dataset)
        self.collect(bundle, {self.ids[0]: True, self.ids[1]: False})
        path = bundle / "performance.json"
        perf = g._read(path)
        perf["tasks"][0]["grading_status"], perf["tasks"][1]["grading_status"] = "unresolved", "resolved"
        self.write(path, perf)
        with self.assertRaisesRegex(ValueError, "task grades differ"):
            self.report(bundle)

    def test_reject_A_wrong_setup_revision_and_unbound_reports(self):
        old = self.archive()
        bundle, _ = self.prepare(dataset_json=self.dataset)
        manifest = g._read(old / "manifest.json")
        manifest["dataset"]["revision"] = "e" * 40
        raw = g.json_bytes(manifest)
        (old / "manifest.json").write_bytes(raw)
        (old / "manifest.sha256").write_text(g.digest(raw) + "\n")
        perf = g._read(old / "performance.json")
        perf["manifest_sha256"] = g.digest(raw)
        perf["offline_report_provenance"]["manifest_sha256"] = g.digest(raw)
        self.write(old / "performance.json", perf)
        result = self.report(bundle, [old])
        self.assertEqual(len(result["rejected_A_provenance"]), 1)
        self.assertIn("revision mismatch", result["rejected_A_provenance"][0]["reason"])
        self.assertEqual(result["tasks"][0]["A_grading_status"], "reuse_pending")
        del perf["offline_report_provenance"]
        self.write(old / "performance.json", perf)
        result = self.report(bundle, [old])
        self.assertIn("unverified grading execution", result["rejected_A_provenance"][0]["reason"])

    def test_original_grading_without_new_provenance_fields_uses_verified_execution(self):
        old = self.archive()
        _, manifest = g.e.load_bundle(old)
        work = old / "evaluation/offline"
        raw_report = self.write(work / "report.json", {self.ids[0]: {"resolved": True}})
        command = ["/synthetic/python", "-I", "-B", "-m", "swebench.harness.run_evaluation", "--dataset_name", str(old / "dataset.jsonl"),
                   "--split", "test", "--predictions_path", str(old / "predictions.jsonl"), "--instance_ids", *self.ids,
                   "--max_workers", "1", "--run_id", "offline"]
        self.write(old / "evaluation.json", {"command": command, "cwd": str(work), "run_id": "offline", "mode": "execute",
            "harness_commit": g.e.HARNESS_COMMIT, "returncode": 0,
            "installed_harness": {"direct_url": {"vcs_info": {"commit_id": g.e.HARNESS_COMMIT}}}})
        with redirect_stdout(io.StringIO()):
            g.e.command_collect(argparse.Namespace(bundle=old, report=None))
        bundle, _ = self.prepare(changed=())
        self.assertEqual(self.report(bundle, [old])["tasks"][0]["grading_status"], "resolved")
        evaluation = g._read(old / "evaluation.json")
        evaluation["command"].insert(-1, "--unapproved-option")
        self.write(old / "evaluation.json", evaluation)
        with redirect_stdout(io.StringIO()):
            g.e.command_collect(argparse.Namespace(bundle=old, report=None))
        result = self.report(bundle, [old])
        self.assertEqual(result["tasks"][0]["grading_status"], "reuse_pending")
        self.assertTrue(result["rejected_A_provenance"])

    def test_unknown_costs_not_zero_and_explicit_empty_phase_is_zero(self):
        bundle, _ = self.prepare(changed=())
        unknown = self.report(bundle)
        self.assertIsNone(unknown["accounting"]["known_cost_subtotal_usd"])
        result = self.report(bundle, costs={"archived_review": [], "attempted_repair": []})
        self.assertEqual(result["accounting"]["cost_usd"], 0)
        self.assertTrue(result["accounting"]["cost_known"])

    def test_phase_query_counts_are_not_lost_in_reporting_schema(self):
        accounting = g._costs([{'cost_known': True, 'cost_usd': .2, 'logical_model_queries': 3},
                               {'cost_known': True, 'cost_usd': .1, 'logical_model_calls': 2}])
        self.assertEqual(accounting['logical_model_calls'], 5)

    def test_same_declared_revision_but_different_grading_contents_cannot_reuse_A(self):
        old = self.archive()
        altered = g._read(self.dataset)
        altered[0]['test_patch'] = 'different-hidden-grading-input'
        changed_dataset = self.write(self.root / 'different-snapshot.json', altered)
        bundle, _ = self.prepare(dataset_json=changed_dataset)
        self.collect(bundle, {self.ids[0]: True})
        result = self.report(bundle, [old])
        self.assertEqual(result['tasks'][0]['A_grading_status'], 'reuse_pending')
        self.assertEqual(result['tasks'][0]['comparison'], 'unknown')
        self.assertEqual(result['tasks'][0]['grading_status'], 'resolved')
        self.assertEqual(result['tasks'][1]['grading_status'], 'unresolved')
        self.assertTrue(any(r.get('instance_id') == self.ids[0] for r in result['rejected_A_provenance']))

    def source_inventory(self):
        """Match the parent's data-only sparse-repair artifact layout."""
        payloads = {"cohort.json": g.json_bytes(self.cohort), "cohort-status.json": g.json_bytes([
            {"instance_id": r["instance_id"], "eligible": r["original_eligible"], "repair_eligible": r["repair_eligible"],
             "A_sha256": r["A_sha256"], "review_metrics": {"cost_known": True, "cost_usd": .1} if r["original_eligible"] else None}
            for r in self.rows])}
        for i, iid in enumerate(self.ids[:9]):
            prediction = {"instance_id": iid, "model_name_or_path": "synthetic-model", "model_patch": f"original-A-{i}"}
            payloads[f"seeds/{iid}/A.patch"] = prediction["model_patch"].encode()
            payloads[f"seeds/{iid}/prediction.json"] = g.json_bytes(prediction)
        for name, raw in payloads.items():
            path = self.repair / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
        self.write(self.repair / "manifest.json", {"schema": 1, "artifacts": {
            name: {"sha256": g.digest(raw), "bytes": len(raw)} for name, raw in payloads.items()}})
        selection = g._read(self.selection)
        selection["repair_manifest_sha256"] = g.digest((self.repair / "manifest.json").read_bytes())
        self.write(self.selection, selection)

    def test_frozen_source_A_routing_and_all_attempt_costs_are_checked(self):
        self.freeze()
        selection = g._read(self.selection)
        selection["rows"][0]["repair_result"] = {"accounting": {"cost_known": True, "cost_usd": .3}}
        # A failed/unselected repair still contributes its partial recorded cost.
        selection["rows"][1]["repair_result"] = {"accounting": {"cost_known": False, "known_cost_subtotal_usd": .2}}
        self.write(self.selection, selection)
        self.source_inventory()
        bundle, _ = self.prepare(dataset_json=self.dataset)
        result = self.report(bundle)
        self.assertEqual(result["accounting"]["archived_review"]["attempt_count"], 9)
        self.assertEqual(result["accounting"]["attempted_repair"]["attempt_count"], 2)
        self.assertAlmostEqual(result["accounting"]["known_cost_subtotal_usd"], 1.4)
        self.assertIsNone(result["accounting"]["cost_usd"])
        source = self.repair / "seeds" / self.ids[0] / "A.patch"
        source.write_text("tampered")
        with self.assertRaises(ValueError):
            g.prepare(self.selection, self.root / "runs/invalid", self.dataset)

    def test_reject_consistent_export_with_wrong_original_A_identity(self):
        self.freeze(())
        self.source_inventory()
        selection = g._read(self.selection)
        selection["rows"][0]["prediction"]["model_patch"] = "different-A"
        selection["rows"][0]["A_sha256"] = selection["rows"][0]["selected_patch_sha256"] = g.digest(b"different-A")
        self.write(self.selection, selection)
        predictions = g._read(self.execution / "final-preds.json")
        predictions[self.ids[0]] = selection["rows"][0]["prediction"]
        self.write(self.execution / "final-preds.json", predictions)
        with self.assertRaisesRegex(ValueError, "original A/routing"):
            self.prepare()

    def native_execution(self, patches, *, stop=False, mutate=None):
        """Synthetic native run_one contract, without validation/replay artifacts."""
        self.freeze(tuple(patches), patches)
        self.source_inventory()
        manifest = g._read(self.repair / 'manifest.json')
        manifest.update(mode='offline_prepared_sparse_repair', schema=2,
                        policy_sha256=common.fingerprint(repair_archive.POLICY),
                        submission_policy='native_submission_no_post_checks')
        self.write(self.repair / 'manifest.json', manifest)
        selection = g._read(self.selection)
        selection['repair_manifest_sha256'] = g.digest((self.repair / 'manifest.json').read_bytes())
        for i, submitted in patches.items():
            iid = self.ids[i]
            native_exit = {'exit_status': 'Submitted', 'submission': submitted}
            trajectory = {'instance_id': iid, 'info': {'native_exit': deepcopy(native_exit),
                          'exit_status': 'Submitted', 'submission': submitted},
                          'messages': [{'role': 'exit', 'content': submitted, 'extra': deepcopy(native_exit)}]}
            if mutate:
                mutate(trajectory)
            # These deliberately failed legacy checks must not be selection gates.
            checks = [{'kind': 'old_reproduction', 'returncode': 1}, {'kind': 'old_public_check', 'returncode': 1}]
            accounting = {'cost_known': not stop, 'cost_usd': None if stop else .3,
                          'logical_model_queries': None if stop else 1}
            result = {'instance_id': iid, 'status': 'submitted_B', 'changed': True,
                      'selected_patch': submitted, 'A_sha256': self.rows[i]['A_sha256'],
                      'campaign_stop_required': stop, 'failure_code': 'accounting_failure' if stop else None,
                      'checks': checks, 'accounting': accounting, 'artifact_hashes': {}}
            directory = self.execution / iid
            directory.mkdir(parents=True)
            payloads = {'submitted.patch': submitted.encode(), 'repair.traj.json': g.json_bytes(trajectory),
                        'checks.json': g.json_bytes(checks), 'accounting.json': g.json_bytes(accounting)}
            for name, raw in payloads.items():
                (directory / name).write_bytes(raw)
                result['artifact_hashes'][name] = {'sha256': g.digest(raw), 'bytes': len(raw)}
            result_raw = g.json_bytes(result)
            (directory / 'result.json').write_bytes(result_raw)
            result['artifact_hashes']['result.json'] = {'sha256': g.digest(result_raw), 'bytes': len(result_raw)}
            selection['rows'][i]['repair_result'] = result
        self.write(self.selection, selection)
        (self.execution / 'final-selection.sha256').write_text(g.digest(self.selection.read_bytes()) + '\n')
        self.write(self.execution / 'preflight.json', {'settings': {'query_limit': 5, 'model_overrides': {}}})
        names = ('preflight.json', 'final-selection.json', 'final-selection.sha256', 'changed-preds.json', 'final-preds.json')
        self.write(self.execution / 'execution-manifest.json', {'schema': 1,
            'repair_manifest_sha256': selection['repair_manifest_sha256'], 'artifacts': {
                name: {'sha256': g.digest((self.execution / name).read_bytes()), 'bytes': (self.execution / name).stat().st_size}
                for name in names}})

    def test_native_changed_B_ignores_failed_legacy_checks_and_is_graded_without_replay(self):
        self.native_execution({0: 'invalid native patch', 1: ''}, stop=True)
        with mock.patch.object(repair_archive, 'load_bundle'):
            bundle, info = self.prepare(dataset_json=self.dataset)
            self.assertEqual(info['changed_count'], 2)
            manifest = g._read(bundle / 'manifest.json')
            self.assertTrue(manifest['tasks'][self.ids[0]]['attempts'][0]['patch_nonempty'])
            self.assertFalse(manifest['tasks'][self.ids[1]]['attempts'][0]['patch_nonempty'])
            self.assertEqual(g.e.rows_from_bytes((bundle / 'predictions.jsonl').read_bytes())[1]['model_patch'], '')
            perf = self.collect(bundle, {self.ids[0]: False})
            self.assertEqual(perf['selected_denominator'], 2)
            self.assertEqual(perf['tasks'][1]['generation_status'], 'empty_patch')
            result = self.report(bundle)
        self.assertEqual(result['cohort_denominator'], 10)
        self.assertEqual(result['tasks'][0]['selected'], 'B')
        self.assertEqual(result['tasks'][0]['grading_status'], 'unresolved')
        self.assertEqual(result['tasks'][1]['selected'], 'B')
        self.assertEqual(result['tasks'][1]['generation_status'], 'empty_patch')
        self.assertIsNone(result['accounting']['attempted_repair']['cost_usd'])
        self.process.assert_not_called()

    def test_native_submission_provenance_checks_exit_and_task_not_patch_semantics(self):
        mutations = (lambda t: t['messages'][-1]['extra'].update(exit_status='Error'),
                     lambda t: t['info']['native_exit'].update(submission='different'),
                     lambda t: t.update(instance_id=self.ids[1]))
        for index, mutate in enumerate(mutations):
            self.execution = self.root / 'runs' / ('bad-native-' + str(index))
            self.native_execution({0: 'not a diff'}, mutate=mutate)
            with mock.patch.object(repair_archive, 'load_bundle'), self.assertRaises(ValueError):
                g.prepare(self.selection, self.root / 'runs/invalid', self.dataset)

    def test_native_submission_artifacts_are_hash_bound(self):
        self.native_execution({0: 'not a diff'})
        for name in ('submitted.patch', 'repair.traj.json', 'accounting.json', 'checks.json', 'result.json'):
            path = self.execution / self.ids[0] / name
            raw = path.read_bytes()
            path.write_bytes(raw + b' ')
            with mock.patch.object(repair_archive, 'load_bundle'), self.assertRaisesRegex(ValueError, 'artifact hash'):
                g.prepare(self.selection, self.root / 'runs/invalid', self.dataset)
            path.write_bytes(raw)

    def test_whitespace_native_B_is_exported_with_empty_generation_status(self):
        self.freeze((0,), {0: ' \n'})
        bundle, _ = self.prepare(dataset_json=self.dataset)
        self.assertEqual(g.e.rows_from_bytes((bundle / 'predictions.jsonl').read_bytes())[0]['model_patch'], ' \n')
        self.assertFalse(g._read(bundle / 'manifest.json')['tasks'][self.ids[0]]['attempts'][0]['patch_nonempty'])
        raw_report = self.write(bundle / 'empty-report.json', {'resolved_ids': [], 'unresolved_ids': []})
        with redirect_stdout(io.StringIO()):
            performance = g.collect(bundle, raw_report, self.provenance(bundle, raw_report))
        self.assertEqual(performance['tasks'][0]['generation_status'], 'empty_patch')

    def test_cli_zero_plan_prepare_collect_report_and_grade_are_offline(self):
        self.freeze(())
        output = self.root / "runs/cli"
        commands = [["prepare", "--selection-manifest", str(self.selection), "--output", str(output)],
                    ["grade", "--bundle", str(output), "--execute"], ["collect", "--bundle", str(output)],
                    ["report", "--bundle", str(output)]]
        for command in commands:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(g.main(command), 0)
        self.process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
