"""Offline paired REVIEW comparison; real freezer/loader, synthetic completed traces."""
from contextlib import contextmanager
from copy import deepcopy
import builtins
import importlib
import json
import unittest
from unittest.mock import patch

from . import common, pilot, pilot_runtime as runtime, review_compare as comparison, study
from ._review_test_support import assistant
from .metrics import phase_metrics
from .test_pilot_model_options import staged_bundle
from .test_review_context import replace_frozen


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(common.json_bytes(value))


def execution(bundle, rows, mode):
    output = bundle / "execution-001"
    results, images = [], {}
    for row in rows:
        if not row["eligible"]:
            continue
        iid = row["instance_id"]
        seed, target = bundle / "seeds" / iid, output / iid
        context = common.read_json(seed / "review-context.json")
        response = assistant("review", ["pilot-submit-review"], cost=.1 if mode == "fresh" else .2, cached=None)
        accounting = phase_metrics([response], logical_queries=1, elapsed_seconds=2)
        accounting["actual_usage_priced_cost_usd"] = accounting["cost_usd"]
        budget = {"logical_queries_used": 1, "logical_query_limit": 30, "finalization_slots": 3}
        result = {"instance_id": iid, "A_sha256": common.digest((seed / "A.patch").read_bytes()),
                  "image_id": "sha256:" + "a" * 64, "task_budget_summary": budget,
                  "accounting": accounting, "stop_reason": "runtime_error" if len(results) == 8 else "explicit_abstention",
                  "gate": {"structural_gate_passed": False, "trusted_semantic_oracle": False}}
        images[iid] = result["image_id"]
        results.append(result)
        write_json(target / "review.traj.json", {"instance_id": iid, "messages": context + [response]})
        manifest = common.read_json(bundle / "manifest.json")
        write_json(target / "effective-model-config.json", pilot.effective_model_config(
            common.read_json(seed / "native-config.json"), pilot.frozen_model_overrides(bundle, manifest)))
        write_json(target / "result.json", result)
        write_json(target / "accounting.json", accounting)
    write_json(output / "preflight.json", {"blockers": [], "model": pilot.MODEL, "bounds": runtime.BOUNDS,
        "images": images, "retry_settings": {"MINI_MAX_ATTEMPTS": "90", "MINI_RETRY_WAIT_SECONDS": "10"},
        "prepared_manifest_sha256": "b" * 64,
        "shared_quota": {"ledger": str(bundle.parent / "quota.jsonl"), "version": 1,
                         "scope": "same-project", "window": "same-window", "allowance": 450,
                         "min_interval_seconds": 4, "reservations_last_known": 10,
                         "remaining_last_known": 440}})
    write_json(output / "results.json", {"mode": "review_only", "phase2": False, "results": results,
        "campaign_budget": {"logical_query_limit": 270, "task_query_limit": 30,
                            "tasks_planned": 9, "tasks_processed": 9, "tasks_remaining": 0,
                            "logical_queries_used": 9}})
    return output


@contextmanager
def paired():
    with staged_bundle(reasoning_effort="high", max_output_tokens=16384) as fixture:
        history = fixture.root / "runs/history"
        pilot.prepare(history, fixture.archive, review_context="history", reasoning_effort="high", max_output_tokens=16384)
        fresh_execution = execution(fixture.bundle, fixture.rows, "fresh")
        history_execution = execution(history, fixture.rows, "history")
        yield fixture, history, fresh_execution, history_execution


class CompareTests(unittest.TestCase):
    def test_actual_A_shared_once_both_increments_and_failures_retained(self):
        with paired() as (fixture, history, _, _):
            originals = {p: p.read_bytes() for p in fixture.bundle.glob("seeds/*/original.traj.json")}
            result = comparison.compare(fixture.bundle, history)
            totals = result["actual_response_pricing"]
            self.assertEqual(result["eligible_tasks"], 9)
            self.assertEqual(len(result["ineligible_tasks"]), 1)
            self.assertFalse(result["semantic_grades"])
            self.assertEqual(result["tasks"][-1]["structural_outcomes"]["fresh"]["stop_reason"], "runtime_error")
            for key, expected in (("original_A_shared_once", 18), ("additional_fresh", .9),
                                  ("additional_history", 1.8), ("standalone_A_plus_fresh", 18.9),
                                  ("standalone_A_plus_history", 19.8), ("shared_A_plus_both_reviews", 20.7)):
                self.assertAlmostEqual(totals[key]["cost_usd"], expected)
            self.assertEqual(totals["original_A_shared_once"]["logical_model_queries"], 18)
            self.assertEqual(totals["additional_history"]["logical_model_queries"], 9)
            self.assertIsNone(totals["additional_history"]["usage"]["cached_tokens"])
            self.assertEqual({p: p.read_bytes() for p in originals}, originals)
            task = result["tasks"][0]
            self.assertEqual(task["original_A_cache_coverage"]["hit_fraction"], .5)
            self.assertEqual(task["original_A_cache_coverage"]["paired_responses"], 2)
            self.assertEqual(task["cache_model_inputs"]["history"]["eligible_prefix_tokens"], {"history": [None]})
            self.assertIsNone(task["cache_model_inputs"]["history"]["rates"])
            self.assertIn("pending_explicit", result["cache_models"]["status"])
            self.assertTrue(result["input_artifact_audit"])

    def test_unknown_failed_response_price_and_usage_stay_unknown(self):
        with paired() as (f, h, _, he):
            report = common.read_json(he / "results.json")
            result = report["results"][-1]
            target = he / result["instance_id"]
            trajectory = common.read_json(target / "review.traj.json")
            trajectory["messages"][-1]["extra"] = {}
            phase = phase_metrics(trajectory["messages"][-1:], logical_queries=1, elapsed_seconds=2)
            accounting = dict(phase, actual_usage_priced_cost_usd=phase["cost_usd"])
            result["accounting"] = accounting
            for path, value in ((target / "review.traj.json", trajectory),
                                (target / "accounting.json", accounting), (target / "result.json", result),
                                (he / "results.json", report)):
                write_json(path, value)
            compared = comparison.compare(f.bundle, h)
            totals = compared["actual_response_pricing"]
            self.assertIsNone(totals["additional_history"]["cost_usd"])
            self.assertIsNone(totals["standalone_A_plus_history"]["cost_usd"])
            self.assertIsNone(totals["shared_A_plus_both_reviews"]["cost_usd"])
            self.assertAlmostEqual(totals["additional_history"]["known_cost_subtotal_usd"], 1.6)
            self.assertIsNone(totals["additional_history"]["usage"]["prompt_tokens"])
            self.assertEqual(totals["original_A_shared_once"]["cost_usd"], 18)

    def test_quota_identity_policy_must_match_but_consumption_snapshots_may_differ(self):
        for key, changed in (("ledger", "/different/ledger.jsonl"), ("version", 2),
                             ("scope", "other-project"), ("window", "other-window"),
                             ("allowance", 449), ("min_interval_seconds", 5), (None, None)):
            with self.subTest(key=key), paired() as (f, h, _, he):
                path = he / "preflight.json"
                preflight = common.read_json(path)
                if key is None:
                    preflight.pop("shared_quota")
                else:
                    preflight["shared_quota"][key] = changed
                write_json(path, preflight)
                with self.assertRaisesRegex(ValueError, "quota"):
                    comparison.compare(f.bundle, h)
        with paired() as (f, h, _, he):
            path = he / "preflight.json"
            preflight = common.read_json(path)
            preflight["shared_quota"].update(reservations_last_known=100, remaining_last_known=350)
            write_json(path, preflight)
            self.assertEqual(comparison.compare(f.bundle, h)["eligible_tasks"], 9)

    def test_counterpart_modes_are_required(self):
        with paired() as (fixture, history, _, _):
            with self.assertRaisesRegex(ValueError, "counterpart"):
                comparison.compare(fixture.bundle, fixture.bundle)
            with self.assertRaisesRegex(ValueError, "counterpart"):
                comparison.compare(history, fixture.bundle)

    def test_refuse_native_config_generation_context_source_or_A_tampering(self):
        for kind in ("A", "config", "context", "generation", "source"):
            with self.subTest(kind=kind), paired() as (f, h, _, _):
                iid = next(r["instance_id"] for r in f.rows if r["eligible"])
                # Point the test helper at the history bundle but preserve the shared root.
                other = deepcopy(f)
                other.bundle = h
                if kind == "source":
                    manifest = common.read_json(h / "manifest.json")
                    manifest["source_identity"]["baseline"].pop("research/review_compare.py")
                    write_json(h / "manifest.json", manifest)
                elif kind == "generation":
                    replace_frozen(other, pilot.RUN_MODEL_OVERRIDES,
                                   {"reasoning_effort": "high", "max_output_tokens": 8192})
                elif kind == "A":
                    path = h / "seeds" / iid / "A.patch"
                    path.chmod(0o644)
                    path.write_bytes(b"different A")
                else:
                    name = f"seeds/{iid}/" + ("native-config.json" if kind == "config" else "review-context.json")
                    value = common.read_json(h / name)
                    if kind == "config":
                        value["model"]["model_kwargs"]["temperature"] = .9
                    else:
                        value[-1]["content"] = "untrusted new instructions"
                    replace_frozen(other, name, value)
                with self.assertRaises(ValueError):
                    comparison.compare(f.bundle, h)

    def test_refuse_execution_budgets_models_kwargs_source_injection_and_usage(self):
        for kind in ("campaign-budget", "task-budget", "model", "kwargs", "source-injection", "context", "usage", "runtime"):
            with self.subTest(kind=kind), paired() as (f, h, _, he):
                iid = next(r["instance_id"] for r in f.rows if r["eligible"])
                if kind in {"campaign-budget", "task-budget", "usage"}:
                    path = he / "results.json"
                elif kind in {"kwargs", "source-injection"}:
                    path = he / iid / "effective-model-config.json"
                elif kind == "context":
                    path = he / iid / "review.traj.json"
                else:
                    path = he / "preflight.json"
                value = common.read_json(path)
                if kind == "campaign-budget":
                    value["campaign_budget"]["task_query_limit"] = 31
                elif kind == "task-budget":
                    value["results"][0]["task_budget_summary"]["logical_query_limit"] = 31
                    write_json(he / iid / "result.json", value["results"][0])
                elif kind == "model":
                    value["model"] = "other/model"
                elif kind == "kwargs":
                    value["model_kwargs"]["max_tokens"] = 8192
                elif kind == "source-injection":
                    value["model_class"] = "/untrusted/provider.py"
                elif kind == "context":
                    value["messages"][0]["content"] = "injected"
                elif kind == "usage":
                    value["results"][0]["accounting"]["usage"]["prompt_tokens"] = 1
                    write_json(he / iid / "result.json", value["results"][0])
                else:
                    value["bounds"]["output_bytes"] = 1
                write_json(path, value)
                with self.assertRaises(ValueError):
                    comparison.compare(f.bundle, h)

    def test_missing_malformed_duplicate_or_truncated_results_never_skip_tasks(self):
        for kind in ("missing", "malformed", "truncated", "duplicate"):
            with self.subTest(kind=kind), paired() as (f, h, _, he):
                path = he / "results.json"
                value = common.read_json(path)
                if kind == "missing":
                    path.unlink()
                elif kind == "malformed":
                    path.write_text('{"results":[],"results":[]}')
                else:
                    if kind == "truncated":
                        value["results"].pop()
                    else:
                        value["results"][-1] = deepcopy(value["results"][0])
                    write_json(path, value)
                with self.assertRaises((ValueError, OSError)):
                    comparison.compare(f.bundle, h)

    def test_exclusive_output_and_no_native_provider_imports(self):
        with paired() as (f, h, _, _):
            output = f.root / "runs/comparison.json"
            argv = ["--fresh-bundle", str(f.bundle), "--history-bundle", str(h), "--output", str(output)]
            original_import = builtins.__import__
            def guarded(name, *args, **kwargs):
                if name.split(".")[0] in {"minisweagent", "litellm", "docker", "google", "dotenv", "openai"}:
                    raise AssertionError("offline comparison imported " + name)
                return original_import(name, *args, **kwargs)
            with patch.object(builtins, "__import__", side_effect=guarded), patch("builtins.print"):
                self.assertEqual(comparison.main(argv), 0)
            raw = output.read_bytes()
            with self.assertRaisesRegex(ValueError, "fresh comparison"):
                comparison.main(argv)
            self.assertEqual(output.read_bytes(), raw)
            for path in (f.bundle / "seeds/new.json", h / "new.json", f.root / ".runtime/prepared/new.json"):
                with self.assertRaises(ValueError):
                    comparison.main([*argv[:-1], str(path)])
            with patch.object(study, "package", return_value=pilot.__package__), \
                 patch.object(comparison, "main", return_value=0) as dispatch:
                self.assertEqual(study.main(["review-compare", *argv]), 0)
                dispatch.assert_called_once_with(argv)


if __name__ == "__main__":
    unittest.main()
