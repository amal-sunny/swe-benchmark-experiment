"""Offline archive boundary tests. Archived scripts are data, never executed.

Real H2/minimal data is copied to private runtime fixtures, never modified in
place. Prepared fixture tasks are recovered from native public task templates;
the unavailable non-A task uses placeholder PUBLIC prose, not a claimed solve.
"""
from contextlib import contextmanager
from copy import deepcopy
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import repair_archive as archive
from .common import BASE, digest, fingerprint, json_bytes, read_json

HIGH = BASE / "runs/review-pilot-high-q30-fresh20261125-161509"
MINIMAL = BASE / "runs/review-pilot-minimal-q30-fresh20261125-174138"
ACCEPTED = {"django__django-11001", "pydata__xarray-4094"}
IID = "django__django-11001"


def write(path, value, *, raw=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.chmod(0o644)
    path.write_bytes(value if raw else json_bytes(value))


def replace_input(bundle, name, value, *, raw=False):
    write(bundle / name, value, raw=raw)
    manifest = read_json(bundle / "manifest.json")
    manifest["artifacts"][name] = archive._meta((bundle / name).read_bytes())
    write(bundle / "manifest.json", manifest)


def change_result(execution, iid, edit):
    report = read_json(execution / "results.json")
    result = next(r for r in report["results"] if r["instance_id"] == iid)
    edit(result)
    write(execution / iid / "result.json", result)
    write(execution / "results.json", report)
    return result


def refresh_report(execution):
    report = read_json(execution / "results.json")
    results, budget = report["results"], report["campaign_budget"]
    used = sum(r["accounting"]["logical_model_queries"] for r in results)
    budget.update(tasks_processed=len(results), tasks_remaining=budget["tasks_planned"] - len(results),
                  logical_queries_used=used, logical_queries_remaining=270 - used)
    for key in ("reservations", "responses", "errors"):
        budget["pilot_dispatch_counters"][key] = sum(r["accounting"]["pilot_dispatch_counters"][key] for r in results)
    for key in ("inspection_phase_queries", "submission_only_phase_queries"):
        budget[key] = sum(r["task_budget_summary"][key] for r in results)
    report["terminal_counts"] = archive.terminal_counts(results)
    values = [r["accounting"]["actual_usage_priced_cost_usd"] for r in results]
    report["actual_usage_priced_cost_usd"] = sum(values) if all(v is not None for v in values) else None
    write(execution / "results.json", report)


def public_tasks(bundle, cohort):
    tasks = []
    for row in cohort["instances"]:
        iid = row["instance_id"]
        path = bundle / "seeds" / iid / "original.traj.json"
        if path.exists():
            trajectory = read_json(path)
            template = trajectory["info"]["config"]["agent"]["instance_template"].removesuffix("\n")
            before, after = re.split(r"\{\{\s*task\s*\}\}", template)
            content = trajectory["messages"][1]["content"]
            assert content.startswith(before) and content.endswith(after)
            problem = content[len(before):len(content) - len(after)] if after else content[len(before):]
        else:
            problem = "Public test fixture: no selected A or native prediction exists."
        tasks.append(dict(row, version="offline-fixture", problem_statement=problem))
    return tasks


@contextmanager
def fixture(source=HIGH, mode="fresh"):
    root = BASE / "runs/.repair-archive-tests"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        temp = Path(temp)
        bundle, prepared, output = temp / "review", temp / "prepared", temp / "repair"
        shutil.copytree(source, bundle)
        cohort = read_json(bundle / "cohort.json")
        shards = archive.baseline.prepare_rows(public_tasks(bundle, cohort), cohort)
        archive.baseline.write_prepared(shards, cohort, prepared)
        execution = bundle / "execution-001"
        preflight = read_json(execution / "preflight.json")
        preflight["prepared_manifest_sha256"] = digest((prepared / "manifest.json").read_bytes())
        if mode != "fresh":
            manifest = read_json(bundle / "manifest.json")
            manifest["review_context"] = mode
            write(bundle / "manifest.json", manifest)
            replace_input(bundle, archive.pilot.MODE_ARTIFACT, {"mode": mode})
            for row in read_json(bundle / "cohort-status.json"):
                if not row["eligible"]:
                    continue
                iid = row["instance_id"]
                seed = bundle / "seeds" / iid
                old = read_json(seed / "review-context.json")
                new = archive.pilot.initial_context(read_json(seed / "original.traj.json"), (seed / "A.patch").read_text(), mode)
                replace_input(bundle, f"seeds/{iid}/review-context.json", new)
                trajectory = read_json(execution / iid / "review.traj.json")
                trajectory["messages"] = new + trajectory["messages"][len(old):]
                write(execution / iid / "review.traj.json", trajectory)
            preflight["review_context"] = mode
        write(execution / "preflight.json", preflight)
        settings = {"query_limit": 12, "model_overrides": {}}
        # Parent integration files need not exist yet. This replaces ONLY the
        # new consumer's identity, never the trusted historical producer checks.
        identity = {"mini": archive.pilot.code_identity(), "baseline": {name: "a" * 64 for name in archive.CONSUMER_SOURCES}}
        with patch.object(archive, "source_identity", return_value=identity), \
             patch.object(archive.pilot, "load_bundle", side_effect=AssertionError("source-bound loader forbidden")), \
             patch.object(subprocess, "Popen", side_effect=AssertionError("dispatch forbidden")):
            yield bundle, execution, output, prepared, settings
    try:
        root.rmdir()
    except OSError:
        pass


@unittest.skipUnless(HIGH.is_dir() and MINIMAL.is_dir(), "read-only real archive fixtures unavailable")
class ArchiveTests(unittest.TestCase):
    def prepare(self, values):
        return archive.prepare(*values)

    def test_real_H2_full_cohort_cost_and_sparse_evidence(self):
        before = {p: digest(p.read_bytes()) for p in HIGH.rglob("*") if p.is_file()}
        with fixture() as values:
            bundle, execution, output, prepared, settings = values
            manifest = self.prepare(values)
            loaded, rows = archive.load_bundle(output)
            self.assertEqual(manifest, loaded)
            self.assertEqual(manifest["schema"], 2)
            self.assertEqual(manifest["submission_policy"], "native_submission_no_post_checks")
            self.assertEqual(manifest["post_submission_checks"], 0)
            self.assertEqual(archive.SUPPORTED_PRODUCERS, {"93c105a96565ee50eee6ae1ea514534341797fcff47c483e2588b95e1563ee9c"})
            self.assertEqual((len(rows), manifest["eligible_count"], manifest["reviewed_count"]), (10, 9, 9))
            self.assertEqual({r["instance_id"] for r in rows if r["repair_eligible"]}, ACCEPTED)
            self.assertEqual(sum(r["review_metrics"] is not None for r in rows), 9)
            self.assertAlmostEqual(read_json(output / "review-metrics.json")["cost_usd"], .40320705)
            original = read_json(output / 'source-audit.json')['original_accounting']
            self.assertGreater(len(original['attempts']), 10)
            self.assertIsNone(original['aggregate']['cost_usd'])
            self.assertAlmostEqual(original['aggregate']['known_cost_subtotal_usd'], 1.68695807)
            failed = [a['metrics'] for a in original['attempts']
                      if a['instance_id'] == 'scikit-learn__scikit-learn-13142']
            self.assertEqual(failed[0]['logical_model_queries'], 439)
            self.assertAlmostEqual(failed[0]['known_cost_subtotal_usd'], .71190029)
            self.assertEqual(read_json(output / "settings.json"), settings)
            self.assertEqual(read_json(bundle / "run-model-overrides.json")["reasoning_effort"], "high")
            for iid in ACCEPTED:
                seed = output / "seeds" / iid
                self.assertEqual((seed / "native-config.json").read_bytes(), (bundle / "seeds" / iid / "native-config.json").read_bytes())
                evidence = read_json(seed / "evidence.json")
                self.assertEqual(evidence["candidate"]["semantic_assessment"], "model_assessed")
                self.assertNotIn("stop_reason", evidence["candidate"])
                self.assertEqual(len(evidence["replays"]), 2)
                old_result = read_json(output / "archive/execution" / iid / "result.json")
                self.assertIs(old_result["gate"]["repair_authorized"], False)
                self.assertIs(old_result["gate"]["trusted_semantic_oracle"], False)
            missing = next(r for r in rows if not r["eligible"])
            self.assertIsNone(missing["A_sha256"])
            self.assertIsNone(missing["image_id"])
            self.assertFalse((output / "seeds" / missing["instance_id"]).exists())
            # Frozen loading must not consult mutable archives/prepared data.
            shutil.rmtree(bundle)
            for p in prepared.rglob("*"):
                p.chmod(0o755 if p.is_dir() else 0o644)
            prepared.chmod(0o755)
            shutil.rmtree(prepared)
            self.assertEqual(archive.load_bundle(output)[1], rows)
        self.assertEqual({p: digest(p.read_bytes()) for p in before}, before)

    def test_minimal_zero_eligibility_both_context_modes(self):
        for mode in ("fresh", "history"):
            with self.subTest(mode=mode), fixture(MINIMAL, mode) as values:
                manifest = self.prepare(values)
                _, rows = archive.load_bundle(values[2])
                self.assertEqual(manifest["repair_eligible_count"], 0)
                self.assertEqual(len(rows), 10)
                self.assertEqual(manifest["review_context"], mode)
                self.assertTrue(all(not r["repair_eligible"] for r in rows))

    def test_high_history_uses_same_routing_and_new_only_metrics(self):
        with fixture(mode="history") as values:
            self.prepare(values)
            _, rows = archive.load_bundle(values[2])
            self.assertEqual({r["instance_id"] for r in rows if r["repair_eligible"]}, ACCEPTED)
            self.assertEqual(sum(r["review_metrics"]["logical_model_queries"] for r in rows if r["review_metrics"]), 184)

    def test_partial_campaign_retains_all_missing_rows_as_fallback(self):
        with fixture() as values:
            bundle, execution, output, _, _ = values
            report = read_json(execution / "results.json")
            report["results"] = report["results"][:2]
            report["termination_reason"] = report["campaign_budget"]["termination_reason"] = "interrupted"
            write(execution / "results.json", report)
            refresh_report(execution)
            self.prepare(values)
            manifest, rows = archive.load_bundle(output)
            self.assertEqual((len(rows), manifest["reviewed_count"], manifest["repair_eligible_count"]), (10, 2, 1))
            self.assertEqual(sum(r["routing_reason"] == "missing_review_keep_A" for r in rows), 7)
            self.assertTrue(all(r["review_metrics"] is None and not r["repair_eligible"]
                                for r in rows[2:] if r["eligible"]))

    def test_partial_query_price_remains_unknown_not_zero(self):
        with fixture() as values:
            _, execution, output, _, _ = values
            iid = read_json(execution / "results.json")["results"][0]["instance_id"]
            target = execution / iid
            trajectory = read_json(target / "review.traj.json")
            # A task with a failed final dispatch has fewer recorded responses
            # than logical queries; preserve the observed subtotal, not a zero.
            index = next(i for i in range(len(trajectory["messages"]) - 1, -1, -1)
                         if trajectory["messages"][i]["role"] == "assistant")
            trajectory["messages"][index]["extra"].pop("response")
            trajectory["messages"][index]["extra"]["cost_known"] = False
            write(target / "review.traj.json", trajectory)
            report = read_json(execution / "results.json")
            result = report["results"][0]
            context = read_json(values[0] / "seeds" / iid / "review-context.json")
            phase = archive.phase_metrics(trajectory["messages"][len(context):],
                logical_queries=result["accounting"]["logical_model_queries"], elapsed_seconds=result["accounting"]["elapsed_seconds"])
            result["accounting"].update(phase, actual_usage_priced_cost_usd=None)
            write(target / "accounting.json", result["accounting"])
            write(target / "result.json", result)
            write(execution / "results.json", report)
            refresh_report(execution)
            self.prepare(values)
            _, rows = archive.load_bundle(output)
            self.assertIsNone(rows[0]["review_metrics"]["cost_usd"])
            self.assertGreater(rows[0]["review_metrics"]["known_cost_subtotal_usd"], 0)
            self.assertIsNone(read_json(output / "review-metrics.json")["cost_usd"])

    def test_input_manifest_tampering_fails_before_output(self):
        for mutation in ("hash", "inventory_missing", "inventory_extra", "producer", "mini", "policy", "counts"):
            with self.subTest(mutation=mutation), fixture() as values:
                bundle, _, output, _, _ = values
                manifest = read_json(bundle / "manifest.json")
                if mutation == "hash":
                    manifest["artifacts"]["cohort.json"]["sha256"] = "0" * 64
                elif mutation == "inventory_missing":
                    del manifest["artifacts"]["cohort-status.json"]
                elif mutation == "inventory_extra":
                    write(bundle / "extra.json", {})
                    manifest["artifacts"]["extra.json"] = archive._meta((bundle / "extra.json").read_bytes())
                elif mutation == "producer":
                    manifest["source_identity"]["baseline"]["research/study.py"] = "0" * 64
                elif mutation == "mini":
                    manifest["source_identity"]["mini"].clear()
                elif mutation == "policy":
                    manifest["policy_sha256"] = "0" * 64
                else:
                    manifest["eligible_count"] = 8
                write(bundle / "manifest.json", manifest)
                with self.assertRaises(ValueError):
                    self.prepare(values)
                self.assertFalse(output.exists())

    def test_artifact_paths_are_never_executed_or_traversed(self):
        for name in ("../evil", "/tmp/evil", "a/../evil", "C:\\evil", "a//b"):
            with self.subTest(name=name), fixture() as values:
                manifest = read_json(values[0] / "manifest.json")
                manifest["artifacts"][name] = {"sha256": "0" * 64, "bytes": 0}
                write(values[0] / "manifest.json", manifest)
                with self.assertRaisesRegex(ValueError, "unsafe artifact"):
                    self.prepare(values)
                self.assertFalse(values[2].exists())

    def test_candidate_replays_A_report_and_accounting_tampering(self):
        for mutation in ("A", "candidate", "replays", "report", "script_hash", "same_restore", "citation", "image", "accounting", "source_hash"):
            with self.subTest(mutation=mutation), fixture() as values:
                bundle, execution, output, _, _ = values
                target = execution / IID
                if mutation == "A":
                    replace_input(bundle, f"seeds/{IID}/A.patch", b"changed A", raw=True)
                elif mutation == "candidate":
                    candidate = read_json(target / "candidate.json")
                    candidate["explanation"] = "changed"
                    write(target / "candidate.json", candidate)
                elif mutation == "replays":
                    replay = read_json(target / "replays.json")
                    replay[0]["output"] = "passing"
                    write(target / "replays.json", replay)
                elif mutation == "report":
                    report = read_json(execution / "results.json")
                    report["actual_usage_priced_cost_usd"] += 1
                    write(execution / "results.json", report)
                elif mutation in ("script_hash", "same_restore", "citation", "image"):
                    def edit(result):
                        if mutation == "script_hash":
                            result["replays"][0]["script_sha256"] = "0" * 64
                        elif mutation == "same_restore":
                            result["replays"][0]["restore_id"] = result["replays"][1]["restore_id"]
                        elif mutation == "citation":
                            result["replays"][0]["citation_check"]["path"] = "other.py"
                        else:
                            result["replays"][0]["image_id"] = "sha256:" + "0" * 64
                    result = change_result(execution, IID, edit)
                    write(target / "replays.json", result["replays"])
                elif mutation == "accounting":
                    data = read_json(target / "accounting.json")
                    data["logical_model_queries"] += 1
                    write(target / "accounting.json", data)
                else:
                    data = read_json(bundle / "manifest.json")
                    data["source_hashes"][next(iter(data["source_hashes"]))] = "0" * 64
                    write(bundle / "manifest.json", data)
                with self.assertRaises(ValueError):
                    self.prepare(values)
                self.assertFalse(output.exists())

    def test_replay_checks_not_just_saved_gate_are_required(self):
        for mutation in ("cleanup", "mount", "script_hash", "output", "base", "A_hash", "citation"):
            with self.subTest(mutation=mutation), fixture() as values:
                target = values[1] / IID / "checks.json"
                checks = read_json(target)
                group = [c for c in checks if c.get("source_stage") == "replay" and c.get("replay_index") == 1]
                if mutation == "cleanup":
                    next(c for c in group if c["kind"] == "cleanup")["cleanup_succeeded"] = False
                elif mutation == "mount":
                    next(c for c in group if c["kind"] == "container_mount_check")["output"] = '[{"Source":"/host"}]'
                elif mutation == "base":
                    next(c for c in group if c["kind"] == "base_restoration")["restored_head"] = "0" * 40
                elif mutation in ("script_hash", "A_hash"):
                    arg = "/tmp/pilot-repro.py" if mutation == "script_hash" else "/tmp/pilot-A.patch"
                    next(c for c in group if c.get("argv") == ["sha256sum", arg])["output"] = "0" * 64 + "  " + arg
                elif mutation == "output":
                    next(c for c in group if c.get("command") == "PYTHONPATH=/testbed python -B /tmp/pilot-repro.py")["output"] = "different failure"
                else:
                    next(c for c in group if c.get("argv", [])[-4:-3] == ["django/db/models/sql/compiler.py"])["output"] = '{"evidence_found":false,"reason_code":"citation_evidence_mismatch"}'
                write(target, checks)
                with self.assertRaises(ValueError):
                    self.prepare(values)
                self.assertFalse(values[2].exists())

    def test_frozen_hash_drift_settings_inventory_and_routing(self):
        for mutation in ("hash", "consumer", "routing", "settings", "evidence", "inventory", "counts", "old_policy"):
            with self.subTest(mutation=mutation), fixture() as values:
                self.prepare(values)
                output = values[2]
                manifest = read_json(output / "manifest.json")
                if mutation == "hash":
                    write(output / "settings.json", {})
                elif mutation == "consumer":
                    manifest["source_identity"]["baseline"]["research/repair_native.py"] = "b" * 64
                elif mutation == "old_policy":
                    manifest["schema"] = 1
                    manifest["policy_sha256"] = fingerprint(dict(archive.POLICY, schema=1))
                elif mutation == "inventory":
                    del manifest["artifacts"][f"seeds/{IID}/A.patch"]
                elif mutation == "counts":
                    manifest["repair_eligible_count"] = 3
                else:
                    name = {"routing": "cohort-status.json", "settings": "settings.json", "evidence": f"seeds/{IID}/evidence.json"}[mutation]
                    value = read_json(output / name)
                    if mutation == "routing":
                        value[0]["repair_eligible"] = True
                    elif mutation == "settings":
                        value["public_checks"] = {}
                    else:
                        value["candidate"]["explanation"] = "changed"
                    write(output / name, value)
                    manifest["artifacts"][name] = archive._meta((output / name).read_bytes())
                write(output / "manifest.json", manifest)
                with self.assertRaises(ValueError):
                    archive.load_bundle(output)

    def test_safe_tasks_required_before_output(self):
        for mutation in ("task", "prepared"):
            with self.subTest(mutation=mutation), fixture() as values:
                if mutation == "task":
                    task = read_json(values[0] / "seeds" / IID / "original.traj.json")
                    task["messages"][1]["content"] = "not prepared task"
                    replace_input(values[0], f"seeds/{IID}/original.traj.json", task)
                else:
                    values[3].chmod(0o755)
                    write(values[3] / "hidden.json", {"test_results": {}})
                with self.assertRaises(ValueError):
                    self.prepare(values)
                self.assertFalse(values[2].exists())

    def test_unresolved_fault_never_authorizes_even_reproduced_candidate(self):
        with fixture() as values:
            _, execution, output, _, _ = values
            def edit(result):
                result.update(runtime_error="RuntimeError", failure_stage="ledger_after", failure_scope="campaign",
                              failure_code="accounting_failure", accounting_error="RuntimeError", campaign_stop_required=True)
            result = change_result(execution, IID, edit)
            for name in ("failure-checkpoint.json", "failure-diagnostics.json"):
                write(execution / IID / name, {k: result[k] for k in archive.DIAGNOSTICS})
            refresh_report(execution)
            self.prepare(values)
            _, rows = archive.load_bundle(output)
            row = next(r for r in rows if r["instance_id"] == IID)
            self.assertFalse(row["repair_eligible"])
            self.assertEqual(row["routing_reason"], "review_fault_keep_A")
            self.assertGreater(row["review_metrics"]["cost_usd"], 0)
            self.assertIsNone(read_json(output / "seeds" / IID / "evidence.json"))

    def test_unknown_query_and_dispatch_accounting_is_fallback_not_zero(self):
        with fixture() as values:
            bundle, execution, output, _, _ = values
            report = read_json(execution / "results.json")
            result = report["results"][0]
            iid = result["instance_id"]
            result.update(runtime_error="RuntimeError", failure_stage="phase_metrics", failure_scope="campaign",
                          failure_code="accounting_failure", accounting_error="RuntimeError", campaign_stop_required=True)
            result["task_budget_summary"].update(logical_queries_used=None, logical_queries_remaining=None)
            context = read_json(bundle / "seeds" / iid / "review-context.json")
            trajectory = read_json(execution / iid / "review.traj.json")
            phase = archive.phase_metrics(trajectory["messages"][len(context):], logical_queries=None,
                                           elapsed_seconds=result["accounting"]["elapsed_seconds"])
            result["accounting"].update(phase, actual_usage_priced_cost_usd=None,
                                       pilot_dispatch_counters=dict.fromkeys(("reservations", "responses", "errors")))
            for name in ("failure-checkpoint.json", "failure-diagnostics.json"):
                write(execution / iid / name, {k: result[k] for k in archive.DIAGNOSTICS})
            write(execution / iid / "accounting.json", result["accounting"])
            write(execution / iid / "dispatch-events.json", None)
            write(execution / iid / "result.json", result)
            report["campaign_budget"].update(logical_queries_used=None, logical_queries_remaining=None,
                pilot_dispatch_counters=dict.fromkeys(("reservations", "responses", "errors")))
            report["actual_usage_priced_cost_usd"] = None
            report["terminal_counts"] = archive.terminal_counts(report["results"])
            write(execution / "results.json", report)
            self.prepare(values)
            _, rows = archive.load_bundle(output)
            self.assertIsNone(rows[0]["review_metrics"]["logical_model_queries"])
            self.assertIsNone(rows[0]["review_metrics"]["cost_usd"])
            self.assertFalse(rows[0]["repair_eligible"])

    def test_grading_fields_never_enter_routing_or_frozen_model_inputs(self):
        with fixture() as values:
            bundle, _, output, _, _ = values
            manifest = read_json(bundle / "manifest.json")
            opaque = read_json(archive._mapped(manifest["manifest_source"]))
            for task in opaque["tasks"].values():
                task.update(resolved="DO_NOT_ROUTE_ON_THIS_LABEL", reward="DO_NOT_ROUTE_ON_THIS_LABEL")
            path = bundle.parent / "opaque-eval/manifest.json"
            write(path, opaque)
            manifest.update(manifest_source=str(path.relative_to(BASE)), manifest_sha256=digest(path.read_bytes()))
            write(bundle / "manifest.json", manifest)
            self.prepare(values)
            _, rows = archive.load_bundle(output)
            self.assertEqual({r["instance_id"] for r in rows if r["repair_eligible"]}, ACCEPTED)
            self.assertFalse(any(b"DO_NOT_ROUTE_ON_THIS_LABEL" in p.read_bytes() for p in output.rglob("*") if p.is_file()))
            for p in output.glob("seeds/*/task.json"):
                self.assertEqual(set(read_json(p)), set(archive.baseline.SAFE_FIELDS))

    def test_saved_dispatch_linkage_and_native_exit_not_only_costs(self):
        for mutation in ("reservation", "ledger", "native_exit", "native_model", "clock_summary"):
            with self.subTest(mutation=mutation), fixture() as values:
                target = values[1] / IID
                if mutation == "reservation":
                    events = read_json(target / "dispatch-events.json")
                    events[1]["reservation"] += 1
                    write(target / "dispatch-events.json", events)
                elif mutation in ("native_exit", "native_model"):
                    trajectory = read_json(target / "review.traj.json")
                    if mutation == "native_exit":
                        trajectory["messages"][-1]["extra"]["review_submission"]["explanation"] = "unbound candidate"
                    else:
                        trajectory["info"]["config"]["model"]["model_kwargs"]["max_tokens"] = 1
                    write(target / "review.traj.json", trajectory)
                else:
                    def edit(result):
                        if mutation == "ledger":
                            result["accounting"]["physical_gate_counters"]["delta"]["reservations"] += 1
                        else:
                            result["accounting"]["quota_clock_summary"]["recoveries"] += 1
                    result = change_result(values[1], IID, edit)
                    write(target / "accounting.json", result["accounting"])
                with self.assertRaises(ValueError):
                    self.prepare(values)
                self.assertFalse(values[2].exists())

    def test_historical_producer_does_not_read_current_producer_source_bytes(self):
        with fixture() as values:
            original_read = archive.read_regular
            def read_without_producer_paths(path):
                if path in {BASE / name for name in archive.PRODUCER_SOURCES}:
                    raise AssertionError("current producer source read during archived ingestion")
                return original_read(path)
            with patch.object(archive, "read_regular", side_effect=read_without_producer_paths), \
                 patch.object(archive.pilot, "baseline_sources", side_effect=AssertionError("mutable producer set")):
                self.prepare(values)
                self.assertEqual(archive.load_bundle(values[2])[0]["repair_eligible_count"], 2)

    def test_empty_partial_campaign_retains_ten_rows_and_no_repair(self):
        with fixture() as values:
            _, execution, output, _, settings = values
            report = read_json(execution / "results.json")
            report["results"] = []
            report["termination_reason"] = report["campaign_budget"]["termination_reason"] = "interrupted"
            write(execution / "results.json", report)
            refresh_report(execution)
            self.prepare(values)
            manifest, rows = archive.load_bundle(output)
            self.assertEqual((manifest["reviewed_count"], manifest["repair_eligible_count"], len(rows)), (0, 0, 10))
            self.assertTrue(all(r["review_metrics"] is None and not r["repair_eligible"] for r in rows))

    def test_source_output_overlap_and_symlinks_refused(self):
        with fixture() as values:
            bundle, execution, _, prepared, settings = values
            for output in (bundle / "repair", prepared / "repair", bundle.parent):
                with self.subTest(output=output), self.assertRaises(ValueError):
                    archive.prepare(bundle, execution, output, prepared, settings)
            linked = bundle.parent / "linked"
            linked.symlink_to(bundle, target_is_directory=True)
            with self.assertRaises(ValueError):
                archive.prepare(linked, linked / "execution-001", values[2], prepared, settings)


class SettingsTests(unittest.TestCase):
    def test_exact_settings_validation(self):
        valid = {"query_limit": 12, "model_overrides": {}}
        invalid = [{}, dict(valid, extra=True), {k: v for k, v in valid.items() if k != "model_overrides"}]
        invalid += [dict(valid, query_limit=v) for v in (True, False, 0, -1, 1.5, "12", None)]
        invalid += [dict(valid, model_overrides=v) for v in (None, {"model": "other"}, {"max_output_tokens": True}, {"max_output_tokens": 65537}, {"reasoning_effort": "auto"})]
        invalid += [dict(valid, public_checks=v) for v in ({}, None, [], {IID: "pytest"})]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                archive.validate_settings(value)
        self.assertEqual(archive.validate_settings(valid), valid)
        value = dict(valid, model_overrides={"reasoning_effort": "minimal", "max_output_tokens": 16384})
        self.assertEqual(archive.validate_settings(value), value)
        with self.assertRaises(ValueError):
            archive.validate_settings(dict(valid, public_checks={"unknown": [["true"]]}), {IID})

    def test_current_consumer_set_is_static_and_includes_integrations(self):
        self.assertEqual(len(archive.CONSUMER_SOURCES), len(set(archive.CONSUMER_SOURCES)))
        self.assertTrue({"research/repair_archive.py", "research/repair_native.py", "research/repair_sandbox.py", "research/conditional_repair.py", "research/repair_grading.py", "research/study.py"} <= set(archive.CONSUMER_SOURCES))

    def test_policy_is_native_submission_without_post_checks(self):
        self.assertEqual(archive.POLICY["schema"], 2)
        self.assertEqual(archive.POLICY["submission_policy"], "native_submission_no_post_checks")
        self.assertEqual(archive.POLICY["post_submission_checks"], 0)

    def test_windows_mapping_and_runtime_boundary(self):
        self.assertEqual(archive._mapped(r"E:\H2Loop\experiments\swebench_lite_baseline\runs\a-001\preds.json"), BASE / "runs/a-001/preds.json")
        for value in ("/tmp/unsafe", "runs/../evil", "other/source.py"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                archive._mapped(value)


if __name__ == "__main__":
    unittest.main()
