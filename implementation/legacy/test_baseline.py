#!/usr/bin/env python3
"""Offline orchestration tests. Run directly with python3 -I; no optional packages."""

import copy
import importlib.util
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("offline_baseline", HERE / "baseline.py")
baseline = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(baseline)
SOCKET_PATCHES = []


def setUpModule():
    for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo"):
        patch = mock.patch(name, side_effect=AssertionError("network is forbidden in offline tests"))
        patch.start()
        SOCKET_PATCHES.append(patch)


def tearDownModule():
    for patch in reversed(SOCKET_PATCHES):
        patch.stop()


def synthetic_cohort():
    instances = [{"instance_id": f"org__project-{n}", "repo": "org/project", "base_commit": f"{n:040x}"}
                 for n in range(1, 11)]
    return {"dataset": {"name": "SWE-bench/SWE-bench_Lite", "split": "test", "revision": "a" * 40},
            "instances": instances,
            "shards": {s: [r["instance_id"] for r in instances[i * 2:i * 2 + 2]]
                       for i, s in enumerate("abcde")}}


def synthetic_profile():
    return {"mini": {"version": "2.4.6", "commit": "b" * 40},
            "model": {"model_name": "gemini/gemini-3.5-flash-lite",
                      "model_class": "free_tier_model.FreeTierModel", "cost_tracking": "ignore_errors",
                      "model_kwargs": {"drop_params": True, "num_retries": 0, "timeout": 300}},
            "agent": {"step_limit": 60, "cost_limit": 0, "wall_time_limit_seconds": 0},
            "environment": {"environment_class": "docker", "cwd": "/testbed", "timeout": 180,
                            "pull_timeout": 3600, "container_timeout": "48h", "forward_env": []},
            "retry": {"allowance": 450, "max_attempts": 30, "wait_seconds": 10, "min_interval_seconds": 4}}


def synthetic_template():
    return {"agent": {"system_template": "NATIVE SYSTEM", "instance_template": "NATIVE {{task}}",
                      "step_limit": 250, "cost_limit": 3},
            "environment": {"cwd": "/testbed", "timeout": 60, "interpreter": ["bash", "-c"],
                            "env": {"BASH_ENV": "/root/.bashrc", "PAGER": "cat"}, "environment_class": "docker"},
            "model": {"model_name": "native/model", "observation_template": "NATIVE OBSERVATION {{output}}",
                      "format_error_template": "NATIVE FORMAT {{error}}",
                      "model_kwargs": {"parallel_tool_calls": True, "drop_params": True,
                                       "native_option": {"preserve": [1, 2]}}},
            "run": {"native_setting": True}}


class NoEnvironmentAccess(dict):
    def get(self, *args, **kwargs):
        raise AssertionError("planning must not access runtime environment or credentials")

    def __getitem__(self, key):
        raise AssertionError("planning must not access runtime environment or credentials")

    def __iter__(self):
        raise AssertionError("planning must not enumerate runtime environment")

    def copy(self):
        raise AssertionError("planning must not copy runtime environment")


class OfflineCase(unittest.TestCase):
    def setUp(self):
        parent = HERE / ".runtime/test-baseline"
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.root = Path(self.temp.name)
        self.addCleanup(self.clean_workspace)
        self.base_patch = mock.patch.object(baseline, "BASE", self.root)
        self.base_patch.start()
        self.addCleanup(self.base_patch.stop)
        self.process = mock.patch.object(baseline.subprocess, "run", side_effect=AssertionError("no subprocesses"))
        self.process_mock = self.process.start()
        self.addCleanup(self.process.stop)
        self.cohort = synthetic_cohort()
        self.profile = synthetic_profile()
        self.template = synthetic_template()
        self.rows = [{**r, "version": "1.0", "problem_statement": f"Fix {r['instance_id']}",
                      "patch": "GOLD PATCH MUST NOT LEAK", "test_patch": "HIDDEN TEST",
                      "FAIL_TO_PASS": ["secret_test"], "hints_text": "not allowlisted",
                      "image_name": "untrusted/image", "created_at": "not allowlisted"}
                     for r in self.cohort["instances"]]
        self.put_json(self.root / "cohort.json", self.cohort)
        self.put_json(self.root / "profile.json", self.profile)

    def clean_workspace(self):
        # prepare intentionally makes dataset directories read-only.
        for path in self.root.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
            elif path.is_file():
                path.chmod(0o644)
        self.temp.cleanup()

    def put_json(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(baseline.json_bytes(data))
        return path

    def prepare(self):
        path = self.root / ".runtime/prepared"
        baseline.write_prepared(baseline.prepare_rows(self.rows, self.cohort), self.cohort, path)
        return path

    def configure(self):
        path = self.root / ".runtime/config/complete.yaml"
        config = baseline.merge_config(self.template, self.profile)
        self.put_json(path, config)
        provenance, dependencies = baseline.config_sidecars(path)
        self.put_json(dependencies, {"synthetic-dependency": "1.2.3"})
        self.put_json(provenance, {"schema": 1, "mini": self.profile["mini"],
                                  "profile_sha256": baseline.fingerprint(self.profile),
                                  "config_sha256": baseline.digest(path.read_bytes()),
                                  "dependencies_sha256": baseline.digest(dependencies.read_bytes())})
        return path

    def run_args(self, *extra):
        return baseline.parser().parse_args(["run", "--shard", "a", "--quota-scope", "project-one",
                                            "--quota-window", "provider-reset-17", "--output", "runs/shard-a",
                                            *extra])

    def prediction(self, index, patch="synthetic patch"):
        iid = self.cohort["instances"][index]["instance_id"]
        return {iid: {"instance_id": iid, "model_name_or_path": self.profile["model"]["model_name"],
                      "model_patch": patch}}


class PreparationTests(OfflineCase):
    def test_safe_columns_only_and_shard_order(self):
        shards = baseline.prepare_rows(list(reversed(self.rows)) + [{"instance_id": "not-selected"}], self.cohort)
        self.assertEqual(set(shards), set("abcde"))
        for shard, rows in shards.items():
            self.assertEqual([r["instance_id"] for r in rows], self.cohort["shards"][shard])
            for row in rows:
                self.assertEqual(set(row), set(baseline.SAFE_FIELDS))
        encoded = json.dumps(shards)
        self.assertNotIn("GOLD", encoded)
        self.assertNotIn("HIDDEN", encoded)
        self.assertNotIn("image_name", encoded)

    def test_selected_duplicate_missing_repo_and_commit_mismatch_rejected(self):
        invalid = [self.rows + [self.rows[0]], self.rows[:-1]]
        for field, value in (("repo", "wrong/repo"), ("base_commit", "c" * 40), ("version", None)):
            rows = copy.deepcopy(self.rows)
            rows[0][field] = value
            invalid.append(rows)
        for rows in invalid:
            with self.subTest(rows=len(rows)), self.assertRaises(baseline.BaselineError):
                baseline.prepare_rows(rows, self.cohort)

    def test_cohort_duplicates_and_bad_shard_partition_rejected(self):
        duplicate = copy.deepcopy(self.cohort)
        duplicate["instances"][-1] = duplicate["instances"][0]
        bad_partition = copy.deepcopy(self.cohort)
        bad_partition["shards"]["e"] = bad_partition["shards"]["a"]
        for cohort in (duplicate, bad_partition):
            with self.assertRaises(baseline.BaselineError):
                baseline.prepare_rows(self.rows, cohort)

    def test_prepared_immutable_layout_hashes_and_no_overwrite(self):
        path = self.prepare()
        manifest = baseline.validate_prepared(path, self.cohort)
        self.assertEqual({p.name for p in path.iterdir()}, {*"abcde", "manifest.json"})
        for shard in "abcde":
            directory = path / shard
            self.assertEqual([p.name for p in directory.iterdir()], ["test.jsonl"])
            self.assertEqual(directory.stat().st_mode & 0o222, 0)
            self.assertEqual((directory / "test.jsonl").stat().st_mode & 0o222, 0)
            self.assertEqual(manifest["shards"][shard]["sha256"], baseline.digest((directory / "test.jsonl").read_bytes()))
        with self.assertRaises(baseline.BaselineError):
            baseline.write_prepared(baseline.prepare_rows(self.rows, self.cohort), self.cohort, path)

    def test_extra_datafile_or_script_is_fail_closed(self):
        path = self.prepare()
        (path / "a").chmod(0o755)
        for extra in ("train.jsonl", "dataset.py", "README.md"):
            planted = path / "a" / extra
            planted.write_text("synthetic")
            with self.subTest(extra=extra), self.assertRaises(baseline.BaselineError):
                baseline.validate_prepared(path, self.cohort)
            planted.unlink()
        path.chmod(0o755)
        (path / "extra.json").write_text("{}")
        with self.assertRaises(baseline.BaselineError):
            baseline.validate_prepared(path, self.cohort)

    def test_data_tamper_and_symlinks_are_rejected(self):
        path = self.prepare()
        datafile = path / "a/test.jsonl"
        datafile.chmod(0o644)
        datafile.write_bytes(datafile.read_bytes().replace(b"Fix", b"Bad"))
        with self.assertRaises(baseline.BaselineError):
            baseline.validate_prepared(path, self.cohort)
        (path / "a").chmod(0o755)
        datafile.unlink()
        datafile.symlink_to(path / "b/test.jsonl")
        with self.assertRaises(baseline.BaselineError):
            baseline.validate_prepared(path, self.cohort)

    def test_prepare_download_uses_only_canonical_pinned_dataset_with_mock(self):
        args = baseline.parser().parse_args(["prepare", "--download"])
        datasets = types.ModuleType("datasets")
        datasets.load_dataset = mock.Mock(return_value=self.rows)
        with mock.patch.dict(sys.modules, {"datasets": datasets}), redirect_stdout(io.StringIO()):
            self.assertEqual(baseline.command_prepare(args), 0)
        datasets.load_dataset.assert_called_once_with(
            "SWE-bench/SWE-bench_Lite", revision="a" * 40, split="test",
            cache_dir=str(self.root / ".runtime/cache/huggingface/datasets"))
        baseline.validate_prepared(self.root / ".runtime/prepared", self.cohort)
        self.process_mock.assert_not_called()

    def test_prepare_without_download_consent_never_imports_datasets(self):
        args = baseline.parser().parse_args(["prepare"])
        with mock.patch.dict(sys.modules, {"datasets": None}), self.assertRaises(baseline.BaselineError):
            baseline.command_prepare(args)
        self.assertFalse((self.root / ".runtime/prepared").exists())


class ConfigurationTests(OfflineCase):
    def test_deep_copy_native_kwargs_prompts_observations_and_bash_env(self):
        original_template, original_profile = copy.deepcopy(self.template), copy.deepcopy(self.profile)
        config = baseline.merge_config(self.template, self.profile)
        kwargs = config["model"]["model_kwargs"]
        self.assertEqual(kwargs, {**self.template["model"]["model_kwargs"], **baseline.KNOWN_KWARGS})
        self.assertTrue(kwargs["parallel_tool_calls"])
        self.assertEqual(config["model"]["cost_tracking"], "ignore_errors")
        for section in ("agent", "model"):
            for key, value in self.template[section].items():
                if key.endswith("_template"):
                    self.assertEqual(config[section][key], value)
        self.assertEqual(config["environment"]["env"], {"BASH_ENV": "/root/.bashrc", "PAGER": "cat"})
        self.assertEqual(config["agent"]["step_limit"], 60)
        self.assertEqual(config["environment"]["container_timeout"], "48h")
        self.assertEqual(config["run"], self.template["run"])
        kwargs["native_option"]["preserve"].append(3)
        self.assertEqual(self.template, original_template)
        self.assertEqual(self.profile, original_profile)

    def test_unproven_profile_parameters_or_drop_params_false_rejected(self):
        for key, value in (("temperature", 0), ("max_tokens", 100), ("reasoning_effort", "low"), ("drop_params", False)):
            profile = copy.deepcopy(self.profile)
            profile["model"]["model_kwargs"][key] = value
            with self.subTest(key=key), self.assertRaises(baseline.BaselineError):
                baseline.merge_config(self.template, profile)

    def test_secrets_headers_and_prompt_overrides_rejected(self):
        for key in ("api_key", "Authorization", "extra_headers", "secret"):
            template = copy.deepcopy(self.template)
            template["model"]["model_kwargs"][key] = {"nested": "SYNTHETIC-NOT-A-KEY"}
            with self.subTest(key=key), self.assertRaises(baseline.BaselineError):
                baseline.merge_config(template, self.profile)
        for section, key, value in (("agent", "system_template", "replacement"),
                                    ("model", "observation_template", "replacement"),
                                    ("environment", "env", {"BASH_ENV": "/tmp/other"}),
                                    ("environment", "forward_env", ["GEMINI_API_KEY"])):
            profile = copy.deepcopy(self.profile)
            profile[section][key] = value
            with self.subTest(key=key), self.assertRaises(baseline.BaselineError):
                baseline.merge_config(self.template, profile)

    def test_native_loader_uses_builtin_template_and_verifies_source_pin(self):
        native_dir = self.root / ".runtime/synthetic-native-config"
        self.put_json(native_dir / "benchmarks/swebench.yaml", self.template)
        yaml = types.ModuleType("yaml")
        yaml.safe_load = mock.Mock(side_effect=lambda data: json.loads(data))
        mini = types.ModuleType("minisweagent")
        mini.__version__ = "2.4.6"
        config_module = types.ModuleType("minisweagent.config")
        config_module.builtin_config_dir = native_dir
        dist = types.SimpleNamespace(version="2.4.6", metadata={"Name": "mini-swe-agent"},
                                     read_text=lambda _: json.dumps({"vcs_info": {"commit_id": "b" * 40}}))
        with mock.patch.dict(sys.modules, {"yaml": yaml, "minisweagent": mini, "minisweagent.config": config_module}), \
                mock.patch.object(baseline.importlib.metadata, "distribution", return_value=dist), \
                mock.patch.object(baseline.importlib.metadata, "distributions", return_value=[dist]):
            template, provenance, dependencies = baseline.native_template(self.profile)
            self.assertEqual(template, self.template)
            self.assertEqual(provenance["template_path"], str(native_dir / "benchmarks/swebench.yaml"))
            self.assertEqual(dependencies, {"mini-swe-agent": "2.4.6"})
            wrong = copy.deepcopy(self.profile)
            wrong["mini"]["commit"] = "c" * 40
            with self.assertRaises(baseline.BaselineError):
                baseline.native_template(wrong)
        yaml.safe_load.assert_called_once()

    def test_configure_writes_complete_json_yaml_and_separate_provenance_dependencies(self):
        args = baseline.parser().parse_args(["configure"])
        native = (self.template, {**self.profile["mini"], "template_sha256": "synthetic"}, {"litellm": "observed"})
        with mock.patch.object(baseline, "native_template", return_value=native), redirect_stdout(io.StringIO()):
            self.assertEqual(baseline.command_configure(args), 0)
            with self.assertRaises(baseline.BaselineError):
                baseline.command_configure(args)
        path = self.root / ".runtime/config/complete.yaml"
        baseline.validate_config(path, self.profile)
        provenance, deps = baseline.config_sidecars(path)
        self.assertEqual(baseline.read_json(deps), {"litellm": "observed"})
        self.assertNotIn("litellm", baseline.read_json(provenance))
        self.assertTrue(baseline.read_json(path)["model"]["model_kwargs"]["parallel_tool_calls"])


class PlanTests(OfflineCase):
    def test_plan_never_executes_imports_optional_packages_or_accesses_key(self):
        self.prepare()
        self.configure()
        stdout = io.StringIO()
        args = self.run_args()  # argparse/gettext may read locale variables, not credentials.
        self.assertEqual(args.instance_id, [])
        with mock.patch.object(baseline.os, "environ", NoEnvironmentAccess()), \
                mock.patch.dict(sys.modules, {"yaml": None, "minisweagent": None, "datasets": None}), \
                redirect_stdout(stdout):
            self.assertEqual(baseline.command_run(args), 0)
        plan = json.loads(stdout.getvalue())
        self.assertEqual(plan["mode"], "plan_only")
        self.assertEqual(plan["allowance"], 450)
        self.assertEqual(plan["effective_allowance"], 450)
        self.assertEqual(plan["environment"]["MINI_REQUEST_ALLOWANCE"], "450")
        self.assertEqual(plan["instance_ids"], self.cohort["shards"]["a"])
        self.assertEqual(plan["command"], ["mini-extra", "swebench", "--subset", str(self.root / ".runtime/prepared/a"),
                                           "--split", "test", "--workers", "1", "--environment-class", "docker",
                                           "-c", str(self.root / ".runtime/config/complete.yaml"),
                                           "-o", str(self.root / "runs/shard-a")])
        self.assertEqual(baseline.read_json(plan["plan_file"]), plan)
        self.assertNotIn("GEMINI_API_KEY", stdout.getvalue())
        self.assertFalse((self.root / "runs/shard-a").exists())
        self.process_mock.assert_not_called()

    def test_select_second_instance_filters_only_that_task(self):
        self.prepare()
        self.configure()
        first, second = self.cohort["shards"]["a"]
        original = baseline.build_plan(self.run_args(), self.cohort, self.profile)
        args = self.run_args("--instance-id", second)
        plan = baseline.build_plan(args, self.cohort, self.profile)
        self.assertEqual(plan["instance_ids"], [second])
        self.assertEqual(plan["command"][:-2], original["command"])
        self.assertEqual(plan["command"][-2], "--filter")
        pattern = plan["command"][-1]
        self.assertEqual(pattern, r"^(?:" + baseline.re.escape(second) + r")\Z")
        self.assertRegex(second, pattern)
        for other in (first, "prefix-" + second, second + "-suffix", second + "\n"):
            with self.subTest(other=other):
                self.assertNotRegex(other, pattern)
        self.assertEqual(plan["environment"], original["environment"])
        self.assertEqual(plan["datafile_sha256"], original["datafile_sha256"])
        self.assertFalse((self.root / "runs/shard-a").exists())
        self.process_mock.assert_not_called()

    def test_repeated_instance_selection_uses_canonical_shard_order(self):
        self.prepare()
        self.configure()
        first, second = self.cohort["shards"]["a"]
        args = self.run_args("--instance-id", second, "--instance-id", first)
        self.assertEqual(args.instance_id, [second, first])
        plan = baseline.build_plan(args, self.cohort, self.profile)
        self.assertEqual(plan["instance_ids"], [first, second])
        pattern = plan["command"][-1]
        self.assertEqual(plan["command"][-2], "--filter")
        for instance_id in (first, second):
            self.assertRegex(instance_id, pattern)
        self.assertNotRegex(self.cohort["shards"]["b"][0], pattern)

    def test_outside_shard_and_duplicate_instance_selections_rejected(self):
        self.prepare()
        self.configure()
        first = self.cohort["shards"]["a"][0]
        outside = self.cohort["shards"]["b"][0]
        for selected, message in (([outside], "--shard"), ([first, outside], "--shard"),
                                  (["unknown-instance"], "--shard"), ([first, first], "duplicate")):
            extra = [part for instance_id in selected for part in ("--instance-id", instance_id)]
            with self.subTest(selected=selected), self.assertRaisesRegex(baseline.BaselineError, message):
                baseline.build_plan(self.run_args(*extra), self.cohort, self.profile)
        self.process_mock.assert_not_called()

    def test_execute_only_mocked_propagates_key_privately_and_nonsecret_overrides(self):
        self.prepare()
        self.configure()
        inherited = {"GEMINI_API_KEY": "[REDACTED:EXPORT]", "PYTHONPATH": "/untrusted/data",
                     "HTTPS_PROXY": "https://synthetic.invalid", "SSL_CERT_FILE": "/synthetic/cert"}
        original = inherited.copy()
        stdout = io.StringIO()
        with mock.patch.object(baseline.os, "environ", inherited), \
                mock.patch.object(baseline.subprocess, "run", return_value=types.SimpleNamespace(returncode=7)) as child, \
                redirect_stdout(stdout):
            self.assertEqual(baseline.command_run(self.run_args("--execute", "--other-consumption", "50")), 7)
        self.assertEqual(inherited, original)
        child.assert_called_once()
        env = child.call_args.kwargs["env"]
        for key, value in original.items():
            if key != "PYTHONPATH":
                self.assertEqual(env[key], value)
        expected = {"MINI_QUOTA_LEDGER": str(self.root / ".runtime/quota/project-one/provider-reset-17.jsonl"),
                    "MINI_QUOTA_SCOPE": "project-one", "MINI_QUOTA_WINDOW": "provider-reset-17",
                    "MINI_REQUEST_ALLOWANCE": "400", "MINI_MIN_INTERVAL_SECONDS": "4",
                    "MINI_RETRY_WAIT_SECONDS": "10", "MINI_MAX_ATTEMPTS": "30",
                    "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1", "PYTHONPATH": str(self.root)}
        for key, value in expected.items():
            self.assertEqual(env[key], value)
        self.assertEqual(child.call_args.kwargs["cwd"], self.root)
        persisted = stdout.getvalue() + "".join(p.read_text() for p in (self.root / "runs/shard-a").iterdir())
        self.assertNotIn("SYNTHETIC-PRIVATE-VALUE", persisted)
        self.assertNotIn("HTTPS_PROXY", persisted)
        self.assertEqual(baseline.read_json(self.root / "runs/shard-a/process-status.json"), {"returncode": 7})
        self.assertTrue(Path(expected["MINI_QUOTA_LEDGER"]).parent.is_dir())
        self.assertFalse(Path(expected["MINI_QUOTA_LEDGER"]).exists())  # Adapter alone creates/reserves the ledger.

    def test_execute_without_key_refuses_before_claiming_output(self):
        self.prepare()
        self.configure()
        with mock.patch.object(baseline.os, "environ", {}), redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(baseline.BaselineError, "GEMINI_API_KEY"):
            baseline.command_run(self.run_args("--execute"))
        self.assertFalse((self.root / "runs/shard-a").exists())
        self.process_mock.assert_not_called()

    def test_zero_allowance_plans_uncapped_without_dispatch_or_ledger_reset(self):
        self.prepare()
        self.configure()
        ledger = self.put_json(self.root / ".runtime/quota/project-one/provider-reset-17.jsonl",
                               {"event": "metadata", "version": 1, "scope": "project-one",
                                "window": "provider-reset-17", "allowance": 450,
                                "min_interval_seconds": 4.0})
        original_ledger = ledger.read_bytes()
        args = self.run_args("--allowance", "0")
        stdout = io.StringIO()
        with mock.patch.object(baseline.os, "environ", NoEnvironmentAccess()), \
                mock.patch.dict(sys.modules, {"yaml": None, "minisweagent": None, "datasets": None,
                                              "free_tier_model": None, "litellm": None}), \
                redirect_stdout(stdout):
            self.assertEqual(baseline.command_run(args), 0)
        plan = json.loads(stdout.getvalue())
        self.assertEqual(plan["mode"], "plan_only")
        # Zero is the uncapped sentinel, not an exhausted finite allowance.
        self.assertEqual(plan["allowance"], 0)
        self.assertEqual(plan["effective_allowance"], 0)
        self.assertEqual(plan["other_consumption_outside_ledger"], 0)
        self.assertEqual(plan["environment"]["MINI_REQUEST_ALLOWANCE"], "0")
        self.assertEqual(plan["environment"]["MINI_QUOTA_LEDGER"], str(ledger))
        self.assertEqual(baseline.read_json(plan["plan_file"]), plan)
        self.assertEqual(ledger.read_bytes(), original_ledger)
        self.assertFalse((self.root / "runs/shard-a").exists())
        self.process_mock.assert_not_called()
        with self.assertRaisesRegex(baseline.BaselineError, "not applicable with an uncapped allowance"):
            baseline.build_plan(self.run_args("--allowance", "0", "--other-consumption", "1"),
                                self.cohort, self.profile)

    def test_existing_output_invalid_scope_window_and_exhausted_allowance_rejected(self):
        self.prepare()
        self.configure()
        for field, value in (("quota_scope", "../escape"), ("quota_window", "UTC assumed!"),
                             ("other_consumption", 450), ("other_consumption", -1),
                             ("allowance", 451)):
            args = self.run_args()
            setattr(args, field, value)
            with self.subTest(field=field), self.assertRaises(baseline.BaselineError):
                baseline.build_plan(args, self.cohort, self.profile)
        with mock.patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit) as malformed:
            self.run_args("--other-consumption", "malformed")
        self.assertEqual(malformed.exception.code, 2)
        (self.root / "runs/shard-a").mkdir(parents=True)
        for extra in ((), ("--instance-id", self.cohort["shards"]["a"][1])):
            with self.subTest(extra=extra), self.assertRaisesRegex(baseline.BaselineError, "already exists"):
                baseline.build_plan(self.run_args(*extra), self.cohort, self.profile)

    def test_config_hash_tamper_and_runtime_escape_fail_closed(self):
        self.prepare()
        path = self.configure()
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(baseline.BaselineError):
            baseline.build_plan(self.run_args(), self.cohort, self.profile)
        for path in ("../elsewhere", "baseline.py", str(self.root.parent / "escape")):
            with self.subTest(path=path), self.assertRaises(baseline.BaselineError):
                baseline.runtime_path(path)

    def test_planning_cannot_place_artifacts_in_inputs_or_occupy_ledger(self):
        self.prepare()
        self.configure()
        args = self.run_args()
        args.output = ".runtime/prepared/a/output"
        with self.assertRaises(baseline.BaselineError):
            baseline.build_plan(args, self.cohort, self.profile)
        for path in (".runtime/prepared/a/plan.json", ".runtime/quota/project-one/provider-reset-17.jsonl"):
            args = self.run_args("--plan-file", path)
            with self.subTest(path=path), self.assertRaises(baseline.BaselineError):
                baseline.command_run(args)
        self.assertFalse((self.root / ".runtime/quota").exists())
        baseline.validate_prepared(self.root / ".runtime/prepared", self.cohort)

    def test_plan_output_collisions_rejected_without_file_side_effects(self):
        self.prepare()
        self.configure()
        before = set(self.root.rglob("*"))
        stdout = io.StringIO()
        for execute in ((), ("--execute",)):
            for path in ("runs/collision", "runs/collision/shard-a", "runs/collision/shard-a/plan.json"):
                args = self.run_args("--plan-file", path, *execute)
                args.output = "runs/collision/shard-a"
                with self.subTest(path=path, execute=bool(execute)), \
                        mock.patch.object(baseline.os, "environ", NoEnvironmentAccess()), \
                        mock.patch.object(baseline, "write_new", wraps=baseline.write_new) as write, \
                        redirect_stdout(stdout):
                    with self.assertRaisesRegex(baseline.BaselineError, "must not overlap"):
                        baseline.command_run(args)
                write.assert_not_called()
                self.assertEqual(set(self.root.rglob("*")), before)
        self.assertEqual(stdout.getvalue(), "")
        self.process_mock.assert_not_called()

    def test_sockets_are_blocked(self):
        with self.assertRaisesRegex(AssertionError, "network is forbidden"):
            socket.create_connection(("example.invalid", 443))


class ExportTests(OfflineCase):
    def test_disjoint_union_always_ten_with_null_missing_and_failed_rows(self):
        first, second = self.prediction(0), self.prediction(1, None)
        rows = baseline.merge_predictions([first, second], self.cohort, self.profile["model"]["model_name"])
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["model_patch"], "synthetic patch")
        self.assertTrue(all(row["model_patch"] == "" for row in rows[1:]))
        self.assertEqual([r["instance_id"] for r in rows], [r["instance_id"] for r in self.cohort["instances"]])

    def test_duplicates_unknown_ids_model_and_id_mismatches_rejected(self):
        valid = self.prediction(0)
        bad_model = copy.deepcopy(valid)
        next(iter(bad_model.values()))["model_name_or_path"] = "wrong/model"
        bad_id = copy.deepcopy(valid)
        next(iter(bad_id.values()))["instance_id"] = "wrong__instance-1"
        for maps in ([valid, valid], [{"unknown__instance-1": {}}], [bad_model], [bad_id]):
            with self.subTest(maps=maps), self.assertRaises(baseline.BaselineError):
                baseline.merge_predictions(maps, self.cohort, self.profile["model"]["model_name"])
        with self.assertRaises(baseline.BaselineError):
            baseline.parse_json('{"same": {}, "same": {}}')

    def test_zero_fallback_is_unknown_and_logical_calls_are_not_dispatch_counts(self):
        summary = baseline.trajectory_summary({"info": {"exit_status": "LimitsExceeded",
                                                         "model_stats": {"api_calls": 2, "instance_cost": 0}},
                                                "messages": [{"role": "assistant", "extra": {"cost": 0}}]})
        self.assertFalse(summary["cost_known"])
        self.assertIsNone(summary["cost_usd"])
        self.assertEqual(summary["logical_model_calls"], 2)
        self.assertIsNone(summary["sdk_dispatch_reservations"])
        self.assertEqual(summary["exit_status"], "LimitsExceeded")
        self.assertEqual(summary["actual_eligibility"], "unknown")

    def test_per_response_flags_known_unknown_and_invalid_amounts(self):
        known = {"role": "assistant", "extra": {"cost_known": True, "cost_usd": 0.25, "free_tier_eligible": False}}
        summary = baseline.trajectory_summary({"messages": [known]})
        self.assertTrue(summary["cost_known"])
        self.assertEqual(summary["cost_usd"], 0.25)
        self.assertEqual(summary["actual_eligibility"], "reported_ineligible")
        for amount in (None, -1, float("nan"), False):
            bad = {"role": "assistant", "extra": {"cost_known": True, "cost_usd": amount}}
            result = baseline.trajectory_summary({"messages": [known, bad]})
            self.assertFalse(result["cost_known"])
            self.assertIsNone(result["cost_usd"])
            self.assertEqual(result["known_cost_subtotal_usd"], 0.25)

    def test_user_role_format_errors_count_provider_responses_and_costs(self):
        assistant = {"role": "assistant", "extra": {"response": {}, "cost_known": True,
                                                    "cost_usd": 0.25, "free_tier_eligible": True}}
        known_error = {"role": "user", "content": "bad format", "extra": {
            "response": {}, "cost": 0.5, "cost_known": True, "cost_usd": 0.5, "free_tier_eligible": False}}
        unknown_error = {"role": "user", "content": "bad format", "extra": {
            "response": {}, "cost": 0, "cost_known": False, "cost_usd": None}}
        for errors, known in (([known_error], True), ([known_error, unknown_error], False)):
            with self.subTest(cost_known=known):
                summary = baseline.trajectory_summary({
                    "info": {"model_stats": {"api_calls": 7}},
                    "messages": [{"role": "user", "content": "offline prompt"}, assistant, *errors],
                })
                self.assertEqual(summary["provider_responses"], 1 + len(errors))
                self.assertEqual(summary["assistant_responses"], 1)
                self.assertEqual(summary["logical_model_calls"], 7)
                self.assertIs(summary["cost_known"], known)
                self.assertEqual(summary["cost_usd"], 0.75 if known else None)
                self.assertEqual(summary["known_cost_subtotal_usd"], 0.75)
                self.assertEqual(summary["actual_eligibility"], "reported_ineligible")

    def test_export_reads_only_explicit_maps_retains_failures_and_writes_accounting(self):
        source = self.put_json(self.root / "runs/explicit/preds.json", self.prediction(0, None))
        iid = self.cohort["instances"][0]["instance_id"]
        self.put_json(source.parent / iid / f"{iid}.traj.json",
                      {"info": {"exit_status": "LimitsExceeded", "model_stats": {"api_calls": 60}},
                       "messages": [{"role": "assistant", "extra": {"cost_known": False, "cost_usd": None, "cost": 0}}]})
        self.put_json(self.root / "runs/ignored/preds.json", self.prediction(0, "MUST NOT SELECT THIS PATCH"))
        output = self.root / "runs/export/predictions.jsonl"
        args = baseline.parser().parse_args(["export", "--preds", str(source), "--output", str(output)])
        with mock.patch.object(baseline.os, "environ", NoEnvironmentAccess()), redirect_stdout(io.StringIO()):
            self.assertEqual(baseline.command_export(args), 0)
            with self.assertRaises(baseline.BaselineError):
                baseline.command_export(args)
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(len(rows), 10)
        self.assertTrue(all(row["model_patch"] == "" for row in rows))
        accounting = baseline.read_json(output.with_suffix(".accounting.json"))
        self.assertEqual(accounting["denominator"], 10)
        self.assertEqual(accounting["tasks"][iid]["exit_status"], "LimitsExceeded")
        self.assertEqual(accounting["tasks"][iid]["logical_model_calls"], 60)
        self.assertFalse(accounting["cost_known"])
        self.assertIsNone(accounting["cost_usd"])
        self.assertIsNone(accounting["sdk_dispatch_reservations"])
        self.assertEqual(len(accounting["sources"]), 1)
        self.assertFalse(accounting["overall_budget_enforced_across_processes"])

    def test_export_duplicate_sources_and_maps_rejected_before_writing(self):
        source = self.put_json(self.root / "runs/one/preds.json", self.prediction(0))
        other = self.put_json(self.root / "runs/two/preds.json", self.prediction(0))
        for sources in ((source, source), (source, other)):
            args = baseline.parser().parse_args(["export", "--preds", *map(str, sources),
                                                "--output", "runs/rejected/predictions.jsonl"])
            with self.assertRaises(baseline.BaselineError):
                baseline.command_export(args)
            self.assertFalse((self.root / "runs/rejected").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
