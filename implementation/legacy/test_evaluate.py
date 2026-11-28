"""Offline synthetic fixtures only; real sockets, providers, Docker and harnesses are blocked."""
import argparse
import builtins
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("evaluate_under_test", ROOT / "evaluate.py")
e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e)
MODEL = "openai/gpt-synthetic"


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        (ROOT / ".runtime").mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(prefix="evaluate-tests-", dir=ROOT / ".runtime")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for obj in (e, e.b):
            patch = mock.patch.object(obj, "BASE", self.root)
            patch.start()
            self.addCleanup(patch.stop)
        for obj, name in ((socket, "socket"), (subprocess, "run")):
            patch = mock.patch.object(obj, name, side_effect=AssertionError("external execution blocked"))
            value = patch.start()
            self.addCleanup(patch.stop)
            if name == "run":
                self.process = value
        self.instances = [{"instance_id": f"repo{i}__proj-{i}", "repo": f"repo{i}/proj", "base_commit": f"{i:040x}"} for i in range(10)]
        self.ids = [r["instance_id"] for r in self.instances]
        cohort = {"dataset": {"name": "SWE-bench/SWE-bench_Lite", "revision": "f" * 40, "split": "test"},
                  "instances": self.instances, "shards": {s: self.ids[i * 2:i * 2 + 2] for i, s in enumerate("abcde")}}
        self.write(self.root / "cohort.json", cohort)
        self.gold = [{**r, "patch": "gold-only", "test_patch": "gold-tests-only", "version": "1.0",
                      "FAIL_TO_PASS": '["test_new"]', "PASS_TO_PASS": ["test_old"], "problem_statement": "synthetic task",
                      "extra_official_field": "preserved"} for r in self.instances]
        self.dataset = self.root / "full.json"
        self.write(self.dataset, self.gold)
        # Trusted helper code was imported before fixture-root patching; this is provenance only.
        (self.root / "baseline.py").write_text("# synthetic provenance fixture\n")

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
        return path

    def invoke(self, *argv, expected=0, error=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = e.main(list(argv))
        self.assertEqual(code, expected, err.getvalue())
        if error is not None:
            self.assertIn(error, err.getvalue())
        return out.getvalue()

    def prepare(self, *extra, name="eval-001", expected=0, error=None):
        self.invoke("prepare", "--run-group", "001", "--output", "runs/" + name,
                    "--dataset-json", str(self.dataset), *extra, expected=expected, error=error)
        return self.root / "runs" / name

    def generation(self, iid=None, patch="diff", status="Submitted", model=MODEL, parent=None, messages=None, calls=1,
                   trajectory=True):
        iid = iid or self.ids[0]
        shard = "abcde"[self.ids.index(iid) // 2]
        parent = parent or self.root / "runs" / f"{shard}-001"
        path = parent / "preds.json"
        predictions = json.loads(path.read_text()) if path.exists() else {}
        predictions[iid] = {"instance_id": iid, "model_name_or_path": model, "model_patch": patch}
        self.write(path, predictions)
        if trajectory:
            self.write(parent / iid / f"{iid}.traj.json", {"info": {"exit_status": status, "model_stats": {"api_calls": calls}},
                       "messages": messages if messages is not None else [{"role": "assistant", "extra": {"cost": 0.2}}]})
        return path

    def evaluation(self, bundle, returncode=0, **extra):
        work = bundle / "evaluation/offline"
        work.mkdir(parents=True, exist_ok=True)
        self.write(bundle / "evaluation.json", {"cwd": str(work), "returncode": returncode, **extra})
        return work

    def collect(self, bundle, report=None, expected=0):
        args = ["collect", "--bundle", str(bundle)] + (["--report", str(report)] if report else [])
        self.invoke(*args, expected=expected)
        return json.loads((bundle / "performance.json").read_text()) if expected == 0 else None

    def test_missing_groups_preserve_all_ids_and_unknown_accounting(self):
        bundle = self.prepare("--model-name", MODEL)
        manifest = e.b.read_json(bundle / "manifest.json")
        self.assertEqual(len(manifest["groups"]), 5)
        self.assertTrue(all(g["status"] == "missing_directory" for g in manifest["groups"]))
        predictions = e.rows_from_bytes((bundle / "predictions.jsonl").read_bytes())
        self.assertEqual([p["instance_id"] for p in predictions], self.ids)
        self.assertTrue(all(p["model_patch"] == "" for p in predictions))
        result = self.collect(bundle)
        self.assertEqual(result["counts"]["not_graded"], 10)
        self.assertEqual(result["valid_graded_count"], 0)
        self.assertIsNone(result["accounting"]["selected_candidates"]["cost_usd"])
        self.assertIsNone(result["accounting"]["all_source_attempts"]["known_cost_subtotal_usd"])
        self.assertFalse(any(t["generation_completed"] for t in result["tasks"]))
        self.assertFalse((self.root / ".runtime/prepared").exists())
        self.prepare("--model-name", MODEL, expected=2)

    def test_targeted_native_openai_model_and_full_gold_snapshot(self):
        self.generation()
        bundle = self.prepare("--instance-id", self.ids[0])
        manifest = e.b.read_json(bundle / "manifest.json")
        self.assertEqual((manifest["selected_denominator"], manifest["cohort_denominator"]), (1, 10))
        self.assertEqual(manifest["model_name_or_path"], MODEL)
        self.assertEqual(e.rows_from_bytes((bundle / "dataset.jsonl").read_bytes()), [self.gold[0]])
        self.assertEqual(len(e.rows_from_bytes((bundle / "predictions.jsonl").read_bytes())), 1)
        self.assertEqual(self.collect(bundle)["counts"]["not_graded"], 1)

    def test_reject_models_keys_ids_and_duplicate_selection(self):
        path = self.root / "runs/a-001/preds.json"
        row = {"instance_id": self.ids[0], "model_name_or_path": MODEL, "model_patch": "diff"}
        for value in ({"unknown": row}, {self.ids[0]: {**row, "instance_id": self.ids[1]}},
                      {self.ids[2]: {**row, "instance_id": self.ids[2]}}):
            with self.subTest(value=value):
                self.write(path, value)
                self.prepare(expected=2)
        path.write_text('{"x": {}, "x": {}}')
        self.prepare(expected=2)
        path.unlink()
        self.prepare(expected=2)  # No identity is guessed from profile.json.
        self.generation()
        self.generation(self.ids[2], model="gemini/other")
        self.prepare(expected=2)
        self.prepare("--instance-id", self.ids[0], "--instance-id", self.ids[0], expected=2)

    def test_replacements_preserve_original_format_error_and_failed_cost(self):
        messages = [{"role": "user", "extra": {"response": {"role": "assistant", "extra": {"cost": 0.3, "usage": {"input_tokens": 7}}}}},
                    {"role": "assistant", "extra": {"cost": 0.2}}]
        self.generation(patch="", status="RuntimeError", messages=messages, calls=3)
        replacement = self.generation(parent=self.root / "replacement")
        bundle = self.prepare("--instance-id", self.ids[0], "--replacement-preds", str(replacement))
        task = e.b.read_json(bundle / "manifest.json")["tasks"][self.ids[0]]
        self.assertEqual(task["selected_attempt"], 1)
        self.assertEqual(task["attempts"][0]["known_cost_subtotal_usd"], 0.5)
        self.assertFalse(task["attempts"][0]["cost_known"])
        self.assertEqual(task["attempts"][0]["responses"][0]["usage"], {"input_tokens": 7})
        self.assertEqual(task["attempts"][0]["provider_responses"], 2)
        costs = self.collect(bundle)["accounting"]
        self.assertEqual(costs["selected_candidates"]["cost_usd"], 0.2)
        self.assertAlmostEqual(costs["selected_task_all_attempts"]["known_cost_subtotal_usd"], 0.7)
        self.assertIsNone(costs["selected_task_all_attempts"]["cost_usd"])

    def test_replacement_restrictions(self):
        replacement = self.generation(parent=self.root / "replacement")
        for patch, status in (("", "Submitted"), ("diff", "LimitsExceeded"), ("", None)):
            self.generation(patch=patch, status=status)
            self.prepare("--replacement-preds", str(replacement), expected=2)
        self.generation(patch="", status="LimitsExceeded")
        self.prepare("--replacement-preds", str(replacement), "--replacement-preds", str(replacement), expected=2)
        second = self.generation(parent=self.root / "second")
        self.prepare("--replacement-preds", str(replacement), "--replacement-preds", str(second), expected=2)
        original = self.root / "runs/a-001/preds.json"
        original.unlink()
        bundle = self.prepare("--replacement-preds", str(replacement))
        self.assertEqual(e.b.read_json(bundle / "manifest.json")["tasks"][self.ids[0]]["selected_attempt"], 1)

    def test_native_startup_failures_accept_repeatable_operator_confirmation_and_keep_provenance(self):
        # Native Docker startup can leave actual empty predictions with no trajectory at all.
        for iid in self.ids[:2]:
            original = self.generation(iid, patch="", trajectory=False)
        self.generation(self.ids[2])  # Unselected source accounting must also survive.
        replacement = self.generation(parent=self.root / "replacement")
        self.generation(self.ids[1], patch="", parent=replacement.parent)
        source_bytes = {path: path.read_bytes() for path in (original, replacement)}
        bundle = self.prepare("--instance-id", self.ids[0], "--instance-id", self.ids[1],
                              "--replacement-preds", str(replacement),
                              "--confirm-missing-generation", self.ids[0],
                              "--confirm-missing-generation", self.ids[1])
        manifest = e.b.read_json(bundle / "manifest.json")
        manifest_bytes = (bundle / "manifest.json").read_bytes()
        sources = {s["path"]: s for s in manifest["sources"]}
        self.assertEqual(manifest["selected_ids"], self.ids[:2])
        self.assertEqual(len(manifest["tasks"]), 10)
        for iid in self.ids[:2]:
            task = manifest["tasks"][iid]
            self.assertEqual((task["selected_attempt"], len(task["attempts"])), (1, 2))
            before, after = task["attempts"]
            self.assertTrue(before["operator_confirmed_missing_generation"])
            self.assertTrue(before["prediction_present"])
            self.assertEqual(before["source_status"], "present")
            self.assertFalse(before["patch_nonempty"])
            self.assertFalse(before["trajectory_present"])
            self.assertIsNone(before["exit_status"])
            for field in ("logical_model_calls", "provider_responses", "cost_usd", "known_cost_subtotal_usd"):
                self.assertIsNone(before[field])
            self.assertFalse(before["cost_known"])
            self.assertEqual(before["prediction_source"], str(original))
            self.assertEqual(after["prediction_source"], str(replacement))
            self.assertTrue(after["trajectory_present"])
            self.assertEqual(after["exit_status"], "Submitted")
            self.assertNotIn("operator_confirmed_missing_generation", after)
            missing = original.parent / iid / f"{iid}.traj.json"
            self.assertFalse(missing.exists())
            self.assertEqual(before["trajectory_source"], str(missing))
            self.assertEqual(sources[str(missing)], {"path": str(missing), "status": "missing", "sha256": None})
            trajectory = replacement.parent / iid / f"{iid}.traj.json"
            self.assertEqual(after["trajectory_source"], str(trajectory))
            self.assertEqual(sources[str(trajectory)]["sha256"], e.b.digest(trajectory.read_bytes()))
        predictions = e.rows_from_bytes((bundle / "predictions.jsonl").read_bytes())
        self.assertEqual([(p["instance_id"], p["model_patch"]) for p in predictions],
                         [(self.ids[0], "diff"), (self.ids[1], "")])
        result = self.collect(bundle)
        self.assertEqual(len(result["tasks"]), 10)
        self.assertEqual([r["grading_status"] for r in result["tasks"][:3]],
                         ["not_graded", "empty_patch", "not_selected"])
        self.assertEqual(result["generation_counts"], {"missing_generation": 0, "empty_patch": 1, "nonempty_patch": 1})
        for row in result["tasks"][:2]:
            self.assertTrue(row["generation_completed"])
            self.assertEqual(row["selected_candidate"], manifest["tasks"][row["instance_id"]]["attempts"][1])
            self.assertEqual(row["all_attempts"]["attempt_count"], 2)
            self.assertIsNone(row["all_attempts"]["cost_usd"])
        costs = result["accounting"]
        self.assertEqual(costs["selected_candidates"]["attempt_count"], 2)
        self.assertEqual(costs["selected_candidates"]["cost_usd"], 0.4)
        self.assertEqual(costs["selected_candidates"]["logical_model_calls"], 2)
        self.assertEqual(costs["selected_task_all_attempts"]["attempt_count"], 4)
        self.assertEqual(costs["selected_task_all_attempts"]["known_cost_subtotal_usd"], 0.4)
        self.assertEqual(costs["all_source_attempts"]["attempt_count"], 5)
        self.assertAlmostEqual(costs["all_source_attempts"]["known_cost_subtotal_usd"], 0.6)
        for scope in ("selected_task_all_attempts", "all_source_attempts"):
            self.assertIsNone(costs[scope]["cost_usd"])
            self.assertIsNone(costs[scope]["logical_model_calls"])
        self.assertEqual(result["manifest_sha256"], e.b.digest(manifest_bytes))
        self.assertEqual((bundle / "manifest.json").read_bytes(), manifest_bytes)
        for path, raw in source_bytes.items():
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(sources[str(path)]["sha256"], e.b.digest(raw))

    def test_unknown_empty_original_requires_confirmation_and_confirmations_must_be_unique_known_used(self):
        original = self.generation(patch="", trajectory=False)
        replacement = self.generation(parent=self.root / "replacement")
        replace = ("--replacement-preds", str(replacement))
        confirm = ("--confirm-missing-generation", self.ids[0])
        cases = (
            (replace, "empty original has unknown submission status"),
            (replace + confirm + confirm, "duplicate/unknown confirmed missing-generation ID"),
            (replace + ("--confirm-missing-generation", "unknown"), "duplicate/unknown confirmed missing-generation ID"),
            (replace + confirm + ("--confirm-missing-generation", self.ids[1]), "only for replaced empty originals"),
            (confirm, "only for replaced empty originals"),
        )
        for index, (args, error) in enumerate(cases):
            with self.subTest(args=args):
                bundle = self.prepare(*args, name=f"invalid-confirmation-{index}", expected=2, error=error)
                self.assertFalse(bundle.exists())
        # A known failed attempt needs no assertion; an absent prediction is already known missing.
        self.generation(patch="", status="LimitsExceeded")
        self.prepare(*replace, *confirm, expected=2, error="only for replaced empty originals")
        original.unlink()
        (original.parent / self.ids[0] / f"{self.ids[0]}.traj.json").unlink()
        self.prepare(*replace, *confirm, expected=2, error="only for replaced empty originals")

    def test_confirmation_never_overrides_nonempty_or_submitted_originals(self):
        replacement = self.generation(parent=self.root / "replacement")
        cases = (("diff", None, False), ("diff", "LimitsExceeded", True), ("diff", "Submitted", True),
                 ("", "Submitted", True), (None, "Submitted", True))
        for index, (patch, status, trajectory) in enumerate(cases):
            with self.subTest(patch=patch, status=status, trajectory=trajectory):
                original = self.generation(patch=patch, status=status, trajectory=trajectory)
                raw = original.read_bytes()
                bundle = self.prepare("--replacement-preds", str(replacement),
                                      "--confirm-missing-generation", self.ids[0],
                                      name=f"invalid-override-{index}", expected=2,
                                      error="cannot replace a nonempty patch or Submitted original")
                self.assertFalse(bundle.exists())
                self.assertEqual(original.read_bytes(), raw)

    def test_explicit_submitted_empty_replacements_are_selected_and_keep_failed_attempt_costs(self):
        for iid in self.ids[:2]:
            self.generation(iid, patch="", status="RuntimeError", calls=2)
        replacement = self.generation(patch="", parent=self.root / "replacement")
        self.generation(self.ids[1], patch=None, parent=replacement.parent)
        bundle = self.prepare("--instance-id", self.ids[0], "--instance-id", self.ids[1],
                              "--replacement-preds", str(replacement))
        manifest = e.b.read_json(bundle / "manifest.json")
        predictions = e.rows_from_bytes((bundle / "predictions.jsonl").read_bytes())
        self.assertEqual([p["instance_id"] for p in predictions], self.ids[:2])
        self.assertEqual([p["model_patch"] for p in predictions], ["", ""])
        for iid in self.ids[:2]:
            task = manifest["tasks"][iid]
            self.assertEqual((task["selected_attempt"], len(task["attempts"])), (1, 2))
            self.assertEqual(task["attempts"][0]["exit_status"], "RuntimeError")
            self.assertEqual(task["attempts"][0]["known_cost_subtotal_usd"], 0.2)
            self.assertFalse(task["attempts"][0]["cost_known"])
            self.assertEqual(task["attempts"][1]["exit_status"], "Submitted")
            self.assertFalse(task["attempts"][1]["patch_nonempty"])
            self.assertEqual(task["attempts"][1]["prediction_source"], str(replacement))
        result = self.collect(bundle)
        self.assertEqual(result["counts"]["empty_patch"], 2)
        self.assertEqual(result["counts"]["not_graded"], 0)
        self.assertTrue(all(r["generation_completed"] for r in result["tasks"][:2]))
        self.assertEqual(result["accounting"]["selected_candidates"]["cost_usd"], 0.4)
        for scope in ("selected_task_all_attempts", "all_source_attempts"):
            self.assertEqual(result["accounting"][scope]["attempt_count"], 4)
            self.assertEqual(result["accounting"][scope]["known_cost_subtotal_usd"], 0.8)
            self.assertEqual(result["accounting"][scope]["logical_model_calls"], 6)
            self.assertIsNone(result["accounting"][scope]["cost_usd"])

    def test_empty_replacement_requires_explicit_submitted_status(self):
        self.generation(patch="", status="LimitsExceeded")
        for index, (status, trajectory) in enumerate((("LimitsExceeded", True), (None, True), (None, False))):
            with self.subTest(status=status, trajectory=trajectory):
                replacement = self.generation(patch="", status=status, trajectory=trajectory,
                                              parent=self.root / f"replacement-{index}")
                self.prepare("--replacement-preds", str(replacement), name=f"invalid-empty-{index}", expected=2,
                             error="replacement must provide a patch or an explicitly Submitted empty result")

    def test_cost_metadata_zero_unknown_and_explicit_flags(self):
        for extra, known, amount in (({"cost": 0}, False, None), ({"cost": 0.5}, True, 0.5),
                                     ({"cost_known": True, "cost_usd": 0}, True, 0),
                                     ({"cost_known": False, "cost": 1}, False, None), ({}, False, None)):
            result = e.trajectory_stats({"info": {"exit_status": "Submitted", "model_stats": {"api_calls": 1}},
                                         "messages": [{"role": "assistant", "extra": extra}]})
            self.assertEqual((result["cost_known"], result["cost_usd"]), (known, amount))
        self.assertIsNone(e.trajectory_stats({})["logical_model_calls"])
        self.assertIsNone(e.trajectory_stats({})["known_cost_subtotal_usd"])

    def test_grade_default_is_process_import_and_key_free(self):
        bundle = self.prepare("--model-name", MODEL, "--instance-id", self.ids[0])
        original_import = builtins.__import__
        def guarded(name, *args, **kwargs):
            self.assertFalse(name.startswith(("datasets", "swebench", "minisweagent")))
            return original_import(name, *args, **kwargs)
        with mock.patch("builtins.__import__", side_effect=guarded):
            plan = json.loads(self.invoke("grade", "--bundle", str(bundle), "--harness-python", "/synthetic/python", "--run-id", "smoke"))
        self.process.assert_not_called()
        self.assertEqual(plan["harness_commit"], "02e7a74ffd0b707aab73d203fe87bdc7c76afc8e")
        self.assertIn("swebench.harness.run_evaluation", plan["command"])
        self.assertIn(str(bundle / "dataset.jsonl"), plan["command"])
        self.assertIn(self.ids[0], plan["command"])
        self.assertFalse(Path(plan["cwd"]).exists())
        self.invoke("grade", "--bundle", str(bundle), "--harness-python", "relative", expected=2)
        self.invoke("grade", "--bundle", str(bundle), "--harness-python", "/python", "--run-id", "../bad", expected=2)

    def test_execute_metadata_pin_before_mocked_grading_and_collect(self):
        self.generation()
        bundle = self.prepare("--instance-id", self.ids[0])
        metadata = {"python": [3, 12, 0], "version": "synthetic", "direct_url": {"vcs_info": {"commit_id": "wrong"}}}
        args = ["grade", "--bundle", str(bundle), "--harness-python", "/synthetic/python", "--execute", "--run-id", "offline"]
        with mock.patch.object(subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout=json.dumps(metadata))) as process:
            self.invoke(*args, expected=2)
            self.assertEqual(process.call_count, 1)
        self.assertFalse((bundle / "evaluation.json").exists())
        metadata["direct_url"]["vcs_info"]["commit_id"] = e.HARNESS_COMMIT
        def fake_process(command, **kwargs):
            if "-c" in command:
                return types.SimpleNamespace(returncode=0, stdout=json.dumps(metadata))
            self.write(Path(kwargs["cwd"]) / "logs/offline/results.json", {"resolved_ids": [self.ids[0]], "unresolved_ids": []})
            return types.SimpleNamespace(returncode=0)
        with mock.patch.object(subprocess, "run", side_effect=fake_process) as process:
            self.invoke(*args)
            self.assertEqual(process.call_count, 2)
        self.assertEqual(e.b.read_json(bundle / "performance.json")["valid_graded_count"], 1)
        self.assertGreaterEqual(e.b.read_json(bundle / "evaluation.json")["evaluation_wall_seconds"], 0)
        self.invoke(*args, expected=2)

    def test_aggregate_discovery_uses_schema_not_json_basename(self):
        for iid in self.ids[:2]:
            self.generation(iid)
        bundle = self.prepare("--instance-id", self.ids[0], "--instance-id", self.ids[1])
        work = self.evaluation(bundle)
        self.write(work / "results.json", {"resolved_ids": self.ids[:2]})  # Not an aggregate schema.
        self.write(work / "logs/metadata.json", {"message": "not a score"})
        (work / "broken.json").write_text("{")
        report = self.write(work / "model.run.json", {"resolved_ids": [self.ids[0]], "unresolved_ids": [self.ids[1]]})
        result = self.collect(bundle)
        self.assertEqual([r["grading_status"] for r in result["tasks"][:2]], ["resolved", "unresolved"])
        self.assertEqual(result["valid_graded_count"], 2)
        self.assertEqual(result["reports"], [{"path": str(report), "sha256": e.b.digest(report.read_bytes())}])
        self.write(work / "nested/other.summary.json", {"resolved_ids": [], "unresolved_ids": self.ids[:2]})
        self.collect(bundle, expected=2)
        self.assertEqual(self.collect(bundle, report)["valid_graded_count"], 2)
        self.process.assert_not_called()

    def test_persisted_failure_without_reports_marks_actual_nonempty_candidates_infrastructure(self):
        self.generation()
        self.generation(self.ids[1], status="LimitsExceeded")
        self.generation(self.ids[2], trajectory=False)
        bundle = self.prepare(*(arg for iid in self.ids[:3] for arg in ("--instance-id", iid)))
        for state in ({"returncode": 17}, {"returncode": -9}, {"returncode": None, "error": "synthetic startup error"}):
            with self.subTest(state=state):
                self.evaluation(bundle, **state)
                result = self.collect(bundle)
                self.assertEqual(result["counts"]["grading_infra_error"], 3)
                self.assertEqual(result["counts"]["not_graded"], 0)
                self.assertEqual(result["valid_graded_count"], 0)
                self.assertEqual(result["reports"], [])
                self.assertEqual(result["generation_counts"]["nonempty_patch"], 3)
                self.assertEqual([r["generation_completed"] for r in result["tasks"][:3]], [True, False, False])
                self.assertEqual(result["evaluation"]["returncode"], state["returncode"])
                self.assertEqual(result["evaluation_sha256"], e.b.digest((bundle / "evaluation.json").read_bytes()))
        self.process.assert_not_called()

    def test_mocked_harness_oserror_without_reports_is_persisted_and_collected(self):
        self.generation()
        bundle = self.prepare("--instance-id", self.ids[0])
        metadata = {"python": [3, 12, 0], "version": "synthetic",
                    "direct_url": {"vcs_info": {"commit_id": e.HARNESS_COMMIT}}}
        def fake_process(command, **kwargs):
            if "-c" in command:
                return types.SimpleNamespace(returncode=0, stdout=json.dumps(metadata))
            raise OSError("synthetic harness startup failure")
        with mock.patch.object(subprocess, "run", side_effect=fake_process) as process:
            self.invoke("grade", "--bundle", str(bundle), "--harness-python", "/synthetic/python",
                        "--run-id", "offline", "--execute", expected=2)
            self.assertEqual(process.call_count, 2)
        record = e.b.read_json(bundle / "evaluation.json")
        self.assertIsNone(record["returncode"])
        self.assertEqual(record["error"], "synthetic harness startup failure")
        self.assertEqual(record["installed_harness"], metadata)
        self.assertGreaterEqual(record["evaluation_wall_seconds"], 0)
        self.assertEqual(process.call_args.args[0], record["command"])
        self.assertEqual(str(process.call_args.kwargs["cwd"]), record["cwd"])
        result = e.b.read_json(bundle / "performance.json")
        self.assertEqual(result["counts"]["grading_infra_error"], 1)
        self.assertEqual(result["counts"]["not_graded"], 0)
        self.assertEqual(result["reports"], [])
        self.assertEqual(result["evaluation"], record)
        self.assertEqual(self.collect(bundle)["evaluation_sha256"], result["evaluation_sha256"])

    def test_completed_reports_survive_later_mocked_harness_failure(self):
        for iid in self.ids[:3]:
            self.generation(iid)
        metadata = {"python": [3, 12, 0], "version": "synthetic",
                    "direct_url": {"vcs_info": {"commit_id": e.HARNESS_COMMIT}}}
        for schema in ("aggregate", "per_instance"):
            for failure in ("nonzero", "oserror"):
                with self.subTest(schema=schema, failure=failure):
                    bundle = self.prepare(*(arg for iid in self.ids[:3] for arg in ("--instance-id", iid)),
                                          name=f"completed-{schema}-{failure}")
                    def fake_process(command, **kwargs):
                        if "-c" in command:
                            return types.SimpleNamespace(returncode=0, stdout=json.dumps(metadata))
                        work = Path(kwargs["cwd"])
                        if schema == "aggregate":
                            self.write(work / "model.run.json", {"resolved_ids": [self.ids[0]],
                                       "unresolved_ids": [self.ids[1]], "completed_ids": self.ids[:2]})
                        else:
                            self.write(work / "logs/task/report.json", {self.ids[0]: {"resolved": True},
                                       self.ids[1]: {"resolved": False}})
                        if failure == "oserror":
                            raise OSError("synthetic failure after completed reports")
                        return types.SimpleNamespace(returncode=17)
                    with mock.patch.object(subprocess, "run", side_effect=fake_process) as process:
                        self.invoke("grade", "--bundle", str(bundle), "--harness-python", "/synthetic/python",
                                    "--run-id", "offline", "--execute", expected=17 if failure == "nonzero" else 2)
                        self.assertEqual(process.call_count, 2)
                    result = e.b.read_json(bundle / "performance.json")
                    self.assertEqual([r["grading_status"] for r in result["tasks"][:3]],
                                     ["resolved", "unresolved", "grading_infra_error"])
                    self.assertEqual(result["valid_graded_count"], 2)
                    self.assertEqual(result["counts"]["resolved"], 1)
                    self.assertEqual(result["counts"]["unresolved"], 1)
                    self.assertEqual(result["counts"]["grading_infra_error"], 1)
                    self.assertEqual(result["observed_resolved_rate_kind"], "lower_bound_pipeline_metric")
                    self.assertEqual(result["evaluation"]["returncode"], 17 if failure == "nonzero" else None)
                    report = bundle / "evaluation/offline" / ("model.run.json" if schema == "aggregate" else "logs/task/report.json")
                    self.assertEqual(result["reports"], [{"path": str(report), "sha256": e.b.digest(report.read_bytes())}])

    def test_empty_non_submitted_attempts_stay_missing_generation_even_if_grading_fails(self):
        for iid, status in zip(self.ids[:4], ("LimitsExceeded", "RuntimeError", "FormatError", "Submitted")):
            self.generation(iid, patch="", status=status)
        bundle = self.prepare(*(arg for iid in self.ids[:4] for arg in ("--instance-id", iid)))
        work = self.evaluation(bundle, returncode=17)
        for has_report in (False, True):
            with self.subTest(has_report=has_report):
                if has_report:
                    self.write(work / "model.run.json", {"resolved_ids": self.ids[:4], "unresolved_ids": [],
                               "completed_ids": self.ids[:4], "empty_patch_ids": self.ids[:4], "error_ids": self.ids[:3]})
                result = self.collect(bundle)
                self.assertEqual([r["generation_status"] for r in result["tasks"][:4]],
                                 ["missing_generation"] * 3 + ["empty_patch"])
                self.assertEqual([r["grading_status"] for r in result["tasks"][:4]], ["not_graded"] * 3 + ["empty_patch"])
                self.assertEqual([r["generation_completed"] for r in result["tasks"][:4]], [False] * 3 + [True])
                self.assertEqual(result["counts"]["grading_infra_error"], 0)
                self.assertEqual(result["valid_graded_count"], 0)
                self.assertEqual(result["accounting"]["selected_task_all_attempts"]["attempt_count"], 4)
                self.assertEqual(result["accounting"]["selected_task_all_attempts"]["known_cost_subtotal_usd"], 0.8)

    def test_failed_grading_with_incomplete_ids_is_infrastructure_for_submitted_candidate(self):
        self.generation()
        bundle = self.prepare("--instance-id", self.ids[0])
        work = self.evaluation(bundle)
        self.write(work / "model.run.json", {"resolved_ids": [], "unresolved_ids": [self.ids[0]],
                   "incomplete_ids": [self.ids[0]]})
        for code, expected in ((0, "not_graded"), (17, "grading_infra_error"), (None, "grading_infra_error")):
            with self.subTest(returncode=code):
                self.evaluation(bundle, returncode=code)
                result = self.collect(bundle)
                self.assertTrue(result["tasks"][0]["generation_completed"])
                self.assertEqual(result["tasks"][0]["grading_status"], expected)
                self.assertEqual(result["valid_graded_count"], 0)

    def test_official_aggregate_error_precedence_missing_empty_and_incomplete(self):
        for iid in self.ids[:3]:
            self.generation(iid, patch="" if iid == self.ids[2] else "diff")
        bundle = self.prepare()
        report = self.write(self.root / "report.json", {"resolved_ids": [self.ids[0]], "unresolved_ids": [*self.ids[:2], self.ids[3]],
                            "error_ids": [self.ids[0], self.ids[3]], "empty_patch_ids": [self.ids[2]], "completed_ids": self.ids[:3]})
        result = self.collect(bundle, report)
        self.assertEqual([r["grading_status"] for r in result["tasks"][:4]], ["grading_infra_error", "unresolved", "empty_patch", "not_graded"])
        self.assertEqual(result["valid_graded_count"], 1)
        self.assertEqual(result["observed_resolved_rate_kind"], "lower_bound_pipeline_metric")
        self.assertEqual(len((bundle / "performance.csv").read_text().splitlines()), 11)
        self.write(report, {"resolved_ids": ["unknown"], "unresolved_ids": []})
        self.collect(bundle, report, expected=2)

    def test_discovery_isolated_schema_checked_ambiguity_and_per_instance(self):
        self.generation()
        bundle = self.prepare("--instance-id", self.ids[0])
        work = bundle / "evaluation/offline"
        self.write(bundle / "evaluation.json", {"cwd": str(work), "returncode": 0})
        self.write(work / "arbitrary/results.json", {"message": "not a score"})
        self.write(bundle / "outside/results.json", {"resolved_ids": [self.ids[0]], "unresolved_ids": []})
        self.assertEqual(self.collect(bundle)["valid_graded_count"], 0)
        self.write(work / "logs/task/report.json", {self.ids[0]: {"resolved": True, "infra_failure": True}})
        self.assertEqual(self.collect(bundle)["counts"]["grading_infra_error"], 1)
        report = self.write(work / "logs/results.json", {"resolved_ids": [], "unresolved_ids": [], "completed_ids": [self.ids[0]]})
        self.assertEqual(self.collect(bundle)["counts"]["not_graded"], 1)
        self.write(work / "other/results.json", {"resolved_ids": [self.ids[0]], "unresolved_ids": []})
        self.collect(bundle, expected=2)
        self.assertEqual(self.collect(bundle, report)["valid_graded_count"], 0)

    def test_input_hashes_and_gold_validation_and_output_boundaries(self):
        source = self.generation()
        bundle = self.prepare()
        for path in (source, bundle / "predictions.jsonl", bundle / "dataset.jsonl", bundle / "manifest.json"):
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            self.collect(bundle, expected=2)
            path.write_bytes(original)
        for key in ("repo", "base_commit", "test_patch", "FAIL_TO_PASS", "version"):
            bad = [dict(r) for r in self.gold]
            bad[0].pop(key)
            self.write(self.dataset, bad)
            self.prepare(name="invalid", expected=2)
        self.write(self.dataset, self.gold + [self.gold[0]])
        self.prepare(name="invalid", expected=2)
        self.write(self.dataset, self.gold)
        self.prepare(name="../.runtime/prepared/grades", expected=2)
        self.write(self.root / ".runtime/custom/manifest.json", {"safe_fields": ["instance_id"]})
        self.prepare(name="../.runtime/custom/grades", expected=2)
        self.invoke("prepare", "--run-group", "../bad", "--output", "runs/new", "--dataset-json", str(self.dataset), expected=2)


    def test_explicit_download_is_deferred_pinned_and_mocked(self):
        loader = mock.Mock(return_value=self.gold)
        with mock.patch.dict(sys.modules, {"datasets": types.SimpleNamespace(load_dataset=loader)}):
            self.invoke("prepare", "--run-group", "001", "--output", "runs/download", "--model-name", MODEL, "--download-dataset")
        loader.assert_called_once()
        self.assertEqual(loader.call_args.args, ("SWE-bench/SWE-bench_Lite",))
        self.assertEqual(loader.call_args.kwargs["revision"], "f" * 40)
        self.assertEqual(loader.call_args.kwargs["split"], "test")
        self.assertIs(loader.call_args.kwargs["token"], False)

    def test_nulls_blank_identity_unknown_install_and_no_provider_key_reads(self):
        for field in ("provider_responses", "assistant_responses", "failed_dispatch_billing_unknown"):
            self.assertIsNone(e.trajectory_stats({})[field])
        self.prepare("--model-name", " ", expected=2)
        bundle = self.prepare("--model-name", MODEL, "--instance-id", self.ids[0])
        metadata = {"python": [3, 12, 0], "version": "synthetic", "direct_url": None}
        with mock.patch.object(subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout=json.dumps(metadata))) as process:
            self.invoke("grade", "--bundle", str(bundle), "--harness-python", "/synthetic/python", "--execute", expected=2)
            self.assertEqual(process.call_count, 1)
        getter = e.b.os.environ.get
        def guarded(key, *args):
            self.assertNotIn(key, ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY"))
            return getter(key, *args)
        with mock.patch.object(e.b.os.environ, "get", side_effect=guarded):
            self.invoke("grade", "--bundle", str(bundle), "--harness-python", "/synthetic/python")


if __name__ == "__main__":
    unittest.main()
