"""Offline run-local generation intent regressions; no provider or Docker startup."""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from . import common, pilot, pilot_review as review, pilot_runtime as runtime
from .common import ResearchError, digest
from .test_pilot_failures import fake_review


@contextmanager
def staged_bundle(**options):
    """Prepare fresh synthetic A inputs through the real freezer and loader."""
    source = pilot.BASE
    cohort = json.loads((source / "cohort.json").read_bytes())
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory).resolve()
        for module in (pilot, common, common.baseline):
            stack.enter_context(patch.object(module, "BASE", root))
        # Source identity is real and remains enforced, not bypassed by the fixture.
        for name in pilot.baseline_sources():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source / name).read_bytes())
        (root / "cohort.json").write_text(json.dumps(cohort))
        archive = root / "runs/archive/manifest.json"
        archive.parent.mkdir(parents=True)
        from ._review_test_support import native_trajectory
        tasks, sources = {}, []
        for index, row in enumerate(cohort["instances"]):
            iid = row["instance_id"]
            trajectory = native_trajectory(iid)
            config = trajectory["info"]["config"]
            paths = [archive.parent / (iid + suffix) for suffix in (".traj.json", ".preds.json")]
            prediction = {iid: {"instance_id": iid, "model_name_or_path": pilot.MODEL,
                                "model_patch": trajectory["info"]["submission"]}}
            for path, value in zip(paths, (trajectory, prediction)):
                raw = common.json_bytes(value)
                path.write_bytes(raw)
                sources.append({"path": str(path), "sha256": digest(raw)})
            tasks[iid] = {"selected_attempt": 0 if index < 9 else None, "attempts": [{
                "trajectory_source": str(paths[0]), "prediction_source": str(paths[1])}]}
        archive.write_bytes(common.json_bytes({"tasks": tasks, "sources": sources}))
        with patch.object(runtime, "host", side_effect=AssertionError("no Docker")), \
             patch.object(review, "runtime_imports", side_effect=AssertionError("no model runtime")):
            manifest = pilot.prepare("runs/frozen", archive, **options)
        yield SimpleNamespace(root=root, bundle=root / "runs/frozen", manifest=manifest,
                              config=config, archive=archive, rows=pilot.load_bundle(root / "runs/frozen")[1])


def rewrite_artifact(fixture, value, *, listed=True):
    """Change synthetic bytes, optionally updating the synthetic inventory."""
    path = fixture.bundle / pilot.RUN_MODEL_OVERRIDES
    path.chmod(0o644)
    raw = common.json_bytes(value)
    path.write_bytes(raw)
    manifest = deepcopy(fixture.manifest)
    if listed:
        manifest["artifacts"][pilot.RUN_MODEL_OVERRIDES] = {"sha256": digest(raw), "bytes": len(raw)}
    else:
        manifest["artifacts"].pop(pilot.RUN_MODEL_OVERRIDES, None)
    (fixture.bundle / "manifest.json").write_bytes(common.json_bytes(manifest))
    return manifest


class ModelConfigTests(unittest.TestCase):
    def test_defaults_preserve_native_and_missing_cap_only_gets_4096(self):
        for native in ({}, {"max_tokens": 123}, {"reasoning_effort": "medium", "max_tokens": 8192}):
            with self.subTest(native=native):
                config = {"model": {"model_kwargs": deepcopy(native)}}
                saved = deepcopy(config)
                for overrides in (None, {}):
                    kwargs = review.effective_model_config(config, overrides)["model_kwargs"]
                    self.assertEqual(kwargs["max_tokens"], native.get("max_tokens", 4096))
                    self.assertEqual("reasoning_effort" in kwargs, "reasoning_effort" in native)
                    self.assertEqual(kwargs.get("reasoning_effort"), native.get("reasoning_effort"))
                    self.assertEqual(kwargs["num_retries"], 0)
                self.assertEqual(config, saved)
        self.assertEqual(review.effective_model_config({"model": {}})["model_kwargs"]["max_tokens"], 4096)

    def test_all_efforts_and_token_boundaries_override_native_without_mutation(self):
        for effort in ("minimal", "low", "medium", "high"):
            for cap in (1, 16384, 65536):
                with self.subTest(effort=effort, cap=cap):
                    config = {"model": {"model_kwargs": {"reasoning_effort": "low", "max_tokens": 7,
                              "nested": {"keep": [1]}, "timeout": 300, "drop_params": True,
                              "parallel_tool_calls": True, "temperature": 0.7, "num_retries": 90}}}
                    overrides = {"reasoning_effort": effort, "max_output_tokens": cap}
                    saved, intent = deepcopy(config), deepcopy(overrides)
                    effective = review.effective_model_config(config, overrides)
                    kwargs = effective["model_kwargs"]
                    self.assertEqual(kwargs["reasoning_effort"], effort)
                    self.assertEqual(kwargs["max_tokens"], cap)
                    self.assertNotIn("max_output_tokens", kwargs)
                    self.assertEqual(kwargs["num_retries"], 0)
                    for key in ("timeout", "drop_params", "parallel_tool_calls", "temperature"):
                        self.assertEqual(kwargs[key], config["model"]["model_kwargs"][key])
                    kwargs["nested"]["keep"].append(2)
                    self.assertEqual((config, overrides), (saved, intent))
                    overrides["reasoning_effort"] = "minimal"
                    self.assertEqual(kwargs["reasoning_effort"], effort)

    def test_invalid_override_schemas_rejected(self):
        invalid = [[], "high", True, 1, {"unknown": 1}, {"max_tokens": 42},
                   {"reasoning_effort": None}, {"reasoning_effort": True}]
        invalid += [{"reasoning_effort": v} for v in ("HIGH", "unknown", "", 1, [])]
        invalid += [{"max_output_tokens": v} for v in (None, True, False, 0, -1, 65537,
                                                                     1.0, 16384.5, "16384")]
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    pilot.validate_model_overrides(value)
                with self.assertRaises(ValueError):
                    review.effective_model_config({"model": {}}, value)

    def test_validated_intent_is_a_copy(self):
        original = {"reasoning_effort": "high", "max_output_tokens": 16384}
        value = pilot.validate_model_overrides(original)
        self.assertEqual(value, original)
        self.assertIsNot(value, original)
        value["max_output_tokens"] = 1
        self.assertEqual(original["max_output_tokens"], 16384)


class CliTests(unittest.TestCase):
    def test_default_and_explicit_prepare_flags(self):
        for argv, expected in (([], {}), (["--prepare"], {}),
                               (["--prepare", "--reasoning-effort", "high", "--max-output-tokens", "16384"],
                                {"reasoning_effort": "high", "max_output_tokens": 16384})):
            with self.subTest(argv=argv), patch.object(pilot, "prepare", return_value={}) as prepare, \
                 patch("builtins.print"), patch.object(runtime, "preflight") as preflight:
                self.assertEqual(pilot.main(argv), 0)
                prepare.assert_called_once_with("runs/review-pilot-001",
                    reasoning_effort=expected.get("reasoning_effort"),
                    max_output_tokens=expected.get("max_output_tokens"), review_context="fresh")
                preflight.assert_not_called()

    def test_cli_rejects_invalid_options_before_preparation_or_preflight(self):
        cases = [["--max-output-tokens", value] for value in
                 ("0", "-1", "65537", "true", "False", "1.5", "nan", "inf")]
        cases += [["--reasoning-effort", value] for value in ("HIGH", "unknown", "true")]
        for mode in ("--prepare", "--plan", "--execute"):
            for argv in cases:
                with self.subTest(mode=mode, argv=argv), patch.object(pilot, "prepare") as prepare, \
                     patch.object(runtime, "preflight") as preflight, patch("sys.stderr"):
                    with self.assertRaises(SystemExit) as error:
                        pilot.main([mode, *argv])
                    self.assertEqual(error.exception.code, 2)
                    prepare.assert_not_called()
                    preflight.assert_not_called()

    def test_plan_execute_forward_optional_flags_and_do_not_execute_blocked_reports(self):
        for mode in ("--plan", "--execute"):
            for flags in ([], ["--reasoning-effort", "high", "--max-output-tokens", "16384"]):
                with self.subTest(mode=mode, flags=flags), \
                     patch.object(runtime, "preflight", return_value={"blockers": ["offline"]}) as preflight, \
                     patch.object(runtime, "execute") as execute, patch("builtins.print"):
                    self.assertEqual(pilot.main([mode, *flags]), 2)
                    args = preflight.call_args.args[0]
                    self.assertEqual(args.reasoning_effort, "high" if flags else None)
                    self.assertEqual(args.max_output_tokens, 16384 if flags else None)
                    self.assertEqual(preflight.call_args.kwargs, {"live": mode == "--execute"})
                    execute.assert_not_called()


class FrozenIntentTests(unittest.TestCase):
    def test_invalid_prepare_intent_fails_before_reading_or_creating_files(self):
        for options in ({"reasoning_effort": "unknown"}, {"max_output_tokens": True},
                        {"max_output_tokens": 0}, {"max_output_tokens": 1.5},
                        {"max_output_tokens": 65537}):
            with self.subTest(options=options), patch.object(pilot, "read_regular") as read, \
                 patch.object(Path, "mkdir") as mkdir:
                with self.assertRaises(ValueError):
                    pilot.prepare("runs/never-created", **options)
                read.assert_not_called()
                mkdir.assert_not_called()

    def test_prepare_freezes_default_and_explicit_intent_with_nine_seeds(self):
        for options in ({}, {"reasoning_effort": "high", "max_output_tokens": 16384}):
            with self.subTest(options=options), staged_bundle(**options) as fixture:
                path = fixture.bundle / pilot.RUN_MODEL_OVERRIDES
                raw = path.read_bytes()
                self.assertEqual(json.loads(raw), options)
                self.assertEqual(fixture.manifest["artifacts"][path.name],
                                 {"sha256": digest(raw), "bytes": len(raw)})
                self.assertEqual(path.stat().st_mode & 0o222, 0)
                manifest, rows = pilot.load_bundle(fixture.bundle)
                self.assertEqual(manifest["eligible_count"], 9)
                self.assertEqual(sum(row["eligible"] for row in rows), 9)
                self.assertEqual(manifest["new_model_calls"], 0)
                self.assertEqual(pilot.frozen_model_overrides(fixture.bundle, manifest), options)

    def test_tampering_rejected_by_direct_reader_and_bundle_loader(self):
        with staged_bundle(reasoning_effort="high", max_output_tokens=16384) as fixture:
            path = fixture.bundle / pilot.RUN_MODEL_OVERRIDES
            path.chmod(0o644)
            path.write_text('{"reasoning_effort":"low","max_output_tokens":16384}')
            with self.assertRaisesRegex(ValueError, "override hash mismatch"):
                pilot.frozen_model_overrides(fixture.bundle, fixture.manifest)
            with self.assertRaisesRegex(ValueError, "artifact hash mismatch"):
                pilot.load_bundle(fixture.bundle)

    def test_hash_valid_but_invalid_schema_rejected(self):
        for value in ({"endpoint": "untrusted"}, {"max_output_tokens": True},
                      {"reasoning_effort": "unknown"}, []):
            with self.subTest(value=value), staged_bundle() as fixture:
                rewrite_artifact(fixture, value)
                with self.assertRaises(ValueError):
                    pilot.load_bundle(fixture.bundle)

    def test_missing_legacy_artifact_is_empty_but_source_identity_stays_strict(self):
        with staged_bundle() as fixture:
            manifest = deepcopy(fixture.manifest)
            manifest["artifacts"].pop(pilot.RUN_MODEL_OVERRIDES)
            (fixture.bundle / pilot.RUN_MODEL_OVERRIDES).unlink()
            (fixture.bundle / "manifest.json").write_bytes(common.json_bytes(manifest))
            self.assertEqual(pilot.frozen_model_overrides(fixture.bundle, manifest), {})
            pilot.load_bundle(fixture.bundle)
            (fixture.root / "research/pilot.py").write_text("# drift")
            with self.assertRaisesRegex(ValueError, "source drift"):
                pilot.load_bundle(fixture.bundle)

    def test_unlisted_raw_file_cannot_inject_configuration(self):
        # Legacy compatibility may ignore an unlisted file, but must never consume it.
        with staged_bundle() as fixture:
            manifest = rewrite_artifact(fixture, {"reasoning_effort": "high", "max_output_tokens": 65536},
                                        listed=False)
            loaded, _ = pilot.load_bundle(fixture.bundle)
            with patch.object(pilot, "read_regular", side_effect=AssertionError("unbound file read")):
                overrides = pilot.frozen_model_overrides(fixture.bundle, loaded)
            self.assertEqual(overrides, {})
            self.assertNotIn(pilot.RUN_MODEL_OVERRIDES, manifest["artifacts"])
            kwargs = review.effective_model_config(fixture.config, overrides)["model_kwargs"]
            self.assertEqual((kwargs["reasoning_effort"], kwargs["max_tokens"]), ("low", 123))

    def test_plan_and_execute_preflight_reuse_frozen_intent_and_block_conflicts_early(self):
        with staged_bundle(reasoning_effort="high", max_output_tokens=16384) as fixture:
            for live in (False, True):
                for effort, cap in ((None, None), ("high", 16384), ("high", None),
                                    (None, 16384), ("low", None), (None, 8192)):
                    args = SimpleNamespace(bundle=fixture.bundle, prepared_dir=fixture.root / ".runtime/prepared",
                        execution_output=fixture.bundle / "execution", model=pilot.MODEL,
                        reasoning_effort=effort, max_output_tokens=cap)
                    with self.subTest(live=live, effort=effort, cap=cap), \
                         patch.object(runtime, "host", side_effect=AssertionError("no Docker")), \
                         patch.object(review, "runtime_imports", side_effect=AssertionError("no runtime")), \
                         patch.object(runtime, "live_preflight", side_effect=AssertionError("no live preflight")), \
                         patch.object(runtime.baseline, "validate_prepared", side_effect=ResearchError("fixture stop")) as prepared, \
                         patch.object(runtime, "quota_gate", side_effect=ValueError("offline quota")), \
                         patch.dict(runtime.os.environ, {}, clear=True):
                        report = runtime.preflight(args, live=live)
                    self.assertEqual(report["new_model_calls"], 0)
                    self.assertEqual(report["frozen_model_overrides"],
                                     {"reasoning_effort": "high", "max_output_tokens": 16384})
                    if effort == "low" or cap == 8192:
                        self.assertIn("conflicts with frozen bundle", " ".join(report["blockers"]))
                        prepared.assert_not_called()
                        self.assertNotIn("effective_generation_settings", report)
                    else:
                        prepared.assert_called_once()
                        settings = report["effective_generation_settings"]
                        self.assertEqual(set(settings), {r["instance_id"] for r in fixture.rows if r["eligible"]})
                        self.assertEqual(len(settings), 9)
                        for setting in settings.values():
                            self.assertEqual(setting["max_tokens"], 16384)
                            self.assertEqual(setting["reasoning_effort"], "high")
                            self.assertTrue(setting["reasoning_effort_present"])
                            self.assertEqual(setting["output_parameter"], "model_kwargs.max_tokens")

    def test_review_one_independently_loads_frozen_options_into_model_and_effective_file(self):
        with staged_bundle(reasoning_effort="high", max_output_tokens=16384) as fixture:
            iid = next(row["instance_id"] for row in fixture.rows if row["eligible"])
            output = fixture.root / "output"
            output.mkdir()
            with fake_review(fixture.root) as state:
                agent, model = review.runtime_imports(fixture.bundle)
                constructor = Mock(wraps=model)
                with patch.object(review, "load_bundle", wraps=pilot.load_bundle) as load, \
                     patch.object(review, "read_regular", side_effect=lambda p: p.read_bytes()), \
                     patch.object(review, "read_json", side_effect=lambda p: json.loads(p.read_bytes())), \
                     patch.object(review, "runtime_imports", return_value=(agent, constructor)):
                    result = review.review_one(fixture.bundle, iid, "a" * 40, "fake-image", output, None)
                self.assertGreaterEqual(load.call_count, 1)
                for call in load.call_args_list:
                    self.assertEqual(call.args, (fixture.bundle,))
                constructor.assert_called_once()
                effective = json.loads((output / iid / "effective-model-config.json").read_bytes())
                self.assertEqual(constructor.call_args.kwargs, effective)
                self.assertEqual(effective["model_kwargs"]["reasoning_effort"], "high")
                self.assertEqual(effective["model_kwargs"]["max_tokens"], 16384)
                self.assertEqual(effective["model_kwargs"]["num_retries"], 0)
                self.assertEqual(len(state.models), 1)
                self.assertEqual(len(state.boxes), 3)
                self.assertTrue(result["gate"]["structural_gate_passed"])


if __name__ == "__main__":
    unittest.main()
