"""Offline context-mode and strict freezer tests, including native tool pairing."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from . import common, pilot, pilot_review as review, pilot_runtime as runtime
from ._review_test_support import native_trajectory
from .history import normalize_history
from .review_context import HANDOFF, MODE_ARTIFACT
from .test_pilot_failures import fake_review
from .test_pilot_model_options import staged_bundle


def replace_frozen(fixture, name, value):
    path = fixture.bundle / name
    path.chmod(0o644)
    raw = common.json_bytes(value)
    path.write_bytes(raw)
    manifest = common.read_json(fixture.bundle / "manifest.json")
    manifest["artifacts"][name] = {"sha256": common.digest(raw), "bytes": len(raw)}
    (fixture.bundle / "manifest.json").write_bytes(common.json_bytes(manifest))
    return manifest


class ContextTests(unittest.TestCase):
    def test_exact_paired_history_and_identical_reviewer_boundaries(self):
        trajectory = native_trajectory("django__django-1")
        original = deepcopy(trajectory)
        fresh = pilot.initial_context(trajectory, "synthetic A")
        history = pilot.initial_context(trajectory, "synthetic A", "history")
        self.assertEqual(fresh[:2], history[:2])
        self.assertEqual(fresh[-1], history[-1])
        self.assertEqual(fresh[-1], {"role": "user", "content": HANDOFF.format(**pilot.POLICY)})
        self.assertEqual(history[2:-1], normalize_history(trajectory)["messages"][2:])
        self.assertEqual([m["role"] for m in history], ["system", "user", "assistant", "tool", "tool", "user"])
        self.assertNotIn('"terminal0"', json.dumps(history))
        self.assertNotIn("terminal saved result", json.dumps(history))
        self.assertNotIn("Native solver", json.dumps(history))
        self.assertNotIn("historical reasoning", json.dumps(fresh))
        self.assertEqual(trajectory, original)
        history[2]["extra"]["actions"][0]["command"] = "changed"
        self.assertEqual(trajectory, original)

    def test_handoff_uses_nondefault_policy_identically_in_both_modes(self):
        trajectory = native_trajectory("django__django-1")
        with patch.dict(pilot.POLICY, max_queries_per_seed=20, finalization_queries=2):
            fresh = pilot.initial_context(trajectory, "synthetic A")
            history = pilot.initial_context(trajectory, "synthetic A", "history")
        self.assertEqual(fresh[-1], history[-1])
        self.assertIn("0 queries used and a 20-query budget", fresh[-1]["content"])
        self.assertIn("2 submission-only slots", fresh[-1]["content"])

    def test_direct_preflight_reports_frozen_mode_and_blocks_conflicts_before_prepared(self):
        from types import SimpleNamespace
        with staged_bundle(review_context="history") as f:
            for requested in (None, "history", "fresh"):
                args = SimpleNamespace(bundle=f.bundle, review_context=requested, model=pilot.MODEL,
                    prepared_dir=f.root / ".runtime/prepared", execution_output=f.bundle / "execution")
                with self.subTest(requested=requested), \
                     patch.object(runtime.baseline, "validate_prepared", side_effect=ValueError("fixture stop")) as prepared, \
                     patch.object(runtime, "quota_gate", side_effect=ValueError("offline quota")), \
                     patch.dict(runtime.os.environ, {}, clear=True):
                    report = runtime.preflight(args)
                self.assertEqual(report.get("review_context"), "history")
                if requested == "fresh":
                    prepared.assert_not_called()
                    self.assertIn("conflicts with frozen bundle", " ".join(report["blockers"]))
                else:
                    prepared.assert_called_once()

    def test_invalid_native_history_is_not_flattened_or_repaired(self):
        for mutate in (lambda t: t["messages"].pop(3),
                       lambda t: t["messages"][4].update(tool_call_id="orphan"),
                       lambda t: t["messages"][2]["extra"]["actions"].pop(),
                       lambda t: t["messages"][-1]["extra"].update(submission="different")):
            trajectory = native_trajectory("django__django-1")
            mutate(trajectory)
            with self.assertRaises(ValueError):
                pilot.initial_context(trajectory, "synthetic A", "history")

    def test_freeze_default_and_history_mode_and_immutable_original(self):
        for mode in ("fresh", "history"):
            with self.subTest(mode=mode), staged_bundle(review_context=mode) as f:
                original = {p: p.read_bytes() for p in f.bundle.glob("seeds/*/original.traj.json")}
                manifest, _ = pilot.load_bundle(f.bundle)
                raw = (f.bundle / MODE_ARTIFACT).read_bytes()
                self.assertEqual(manifest["review_context"], mode)
                self.assertEqual(manifest["artifacts"][MODE_ARTIFACT], {"sha256": common.digest(raw), "bytes": len(raw)})
                self.assertEqual(pilot.frozen_review_context(f.bundle, manifest), mode)
                self.assertEqual((f.bundle / MODE_ARTIFACT).stat().st_mode & 0o222, 0)
                with self.assertRaisesRegex(ValueError, "conflicts"):
                    pilot.frozen_review_context(f.bundle, manifest, "history" if mode == "fresh" else "fresh")
                self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_mode_hash_tampering_is_rejected_before_reading_contexts(self):
        with staged_bundle(review_context="history") as f:
            path = f.bundle / MODE_ARTIFACT
            path.chmod(0o644)
            path.write_bytes(common.json_bytes({"mode": "fresh"}))
            with self.assertRaisesRegex(ValueError, "context hash mismatch"):
                pilot.frozen_review_context(f.bundle, f.manifest)
            with self.assertRaisesRegex(ValueError, "artifact hash mismatch"):
                pilot.load_bundle(f.bundle)
        for mode in ("history-retaining", "FRESH", "", None, True):
            with self.subTest(mode=mode), patch.object(pilot, "read_regular") as read:
                with self.assertRaises(ValueError):
                    pilot.prepare("runs/never-created", review_context=mode)
                read.assert_not_called()

    def test_missing_mode_and_source_list_have_no_legacy_exemption(self):
        for mutation in ("mode", "missing-source", "extra-source", "source-drift"):
            with self.subTest(mutation=mutation), staged_bundle() as f:
                manifest = deepcopy(f.manifest)
                if mutation == "mode":
                    manifest["artifacts"].pop(MODE_ARTIFACT)
                elif mutation == "missing-source":
                    manifest["source_identity"]["baseline"].pop("research/review_context.py")
                elif mutation == "extra-source":
                    manifest["source_identity"]["baseline"]["../../injected.py"] = "0" * 64
                else:
                    (f.root / "research/review_context.py").write_text("# changed")
                (f.bundle / "manifest.json").write_bytes(common.json_bytes(manifest))
                with self.assertRaises(ValueError):
                    pilot.load_bundle(f.bundle)

    def test_context_tampering_rejected_even_if_inventory_rehashed(self):
        with staged_bundle(review_context="history") as f:
            iid = next(r["instance_id"] for r in f.rows if r["eligible"])
            name = f"seeds/{iid}/review-context.json"
            context = common.read_json(f.bundle / name)
            context[2]["tool_calls"][0]["function"]["arguments"] = '{"command":"injected"}'
            replace_frozen(f, name, context)
            with self.assertRaisesRegex(ValueError, "context differs"):
                pilot.load_bundle(f.bundle)

    def test_cli_conflict_before_any_dispatch_and_default_reuses_frozen_mode(self):
        with staged_bundle(review_context="history") as f:
            for mode in ("--plan", "--execute"):
                with self.subTest(mode=mode), patch.object(runtime, "preflight") as preflight, \
                     patch.object(runtime, "execute") as execute, patch("builtins.print") as printed:
                    self.assertEqual(pilot.main([mode, "--bundle", str(f.bundle), "--review-context", "fresh"]), 2)
                    self.assertEqual(json.loads(printed.call_args.args[0])["review_context"], "history")
                    preflight.assert_not_called()
                    execute.assert_not_called()
                with patch.object(runtime, "preflight", return_value={"blockers": ["offline"]}) as preflight, \
                     patch("builtins.print"):
                    self.assertEqual(pilot.main([mode, "--bundle", str(f.bundle)]), 2)
                    self.assertIsNone(preflight.call_args.args[0].review_context)
            self.assertEqual(pilot.frozen_review_context(f.bundle, f.manifest), "history")

    def test_history_prefix_does_not_charge_A_responses_or_seed_new_agent_counter(self):
        with staged_bundle(review_context="history", reasoning_effort="high", max_output_tokens=16384) as f:
            iid = next(r["instance_id"] for r in f.rows if r["eligible"])
            prefix = common.read_json(f.bundle / "seeds" / iid / "review-context.json")
            self.assertEqual(sum(m["role"] == "assistant" for m in prefix), 1)
            original = (f.bundle / "seeds" / iid / "original.traj.json").read_bytes()
            output = f.root / "runs/review-output"
            output.mkdir()
            with fake_review(f.root) as state:
                with patch.object(review, "load_bundle", wraps=pilot.load_bundle), \
                     patch.object(review, "read_regular", side_effect=lambda p: p.read_bytes()), \
                     patch.object(review, "read_json", side_effect=common.read_json):
                    result = review.review_one(f.bundle, iid, "a" * 40, "image", output, None)
                self.assertEqual(state.agents[0].messages[:len(prefix)], prefix)
            self.assertEqual(result["accounting"]["logical_model_queries"], 2)
            self.assertEqual(result["accounting"]["provider_responses_recorded"], 2)
            self.assertIsNone(result["accounting"]["usage"]["prompt_tokens"])
            self.assertEqual((f.bundle / "seeds" / iid / "original.traj.json").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
