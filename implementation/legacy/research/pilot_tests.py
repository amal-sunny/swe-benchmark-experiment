"""Offline pilot tests; no Docker, provider, Mini startup or installs."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import ast
import builtins
import json
import importlib.util
import shlex
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from . import pilot
from . import pilot_review as review
from . import pilot_runtime as runtime
from .common import ResearchError, digest, runtime_path

def candidate():
    return {"decision": "candidate", "semantic_assessment": "model_assessed",
            "citation": {"path": "src/example.py", "lines": "2-4", "evidence": "public contract"},
            "explanation": "model-assessed contract violation", "assertion_marker": pilot.MARKER,
            "script": "import example\nvalue = example.result()\nassert value == 3, 'PILOT_ASSERTION_V1'\n"}

def replay(identifier="one", **changes):
    value = {"restore_id": identifier, "returncode": 1, "setup_errors": False,
             "exception_info": None, "script_unchanged": True,
             "citation_check": {"evidence_found": True},
             "script_sha256": digest(candidate()["script"].encode()),
             "output": "Traceback (most recent call last):\n  assertion\nAssertionError: PILOT_ASSERTION_V1\n"}
    value.update(changes)
    return value


@contextmanager
def native_exceptions():
    """Load only inspected exception definitions, never Mini's package startup."""
    spec = importlib.util.spec_from_file_location("_pilot_test_exceptions", pilot.MINI / "exceptions.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with patch.dict(sys.modules, {"minisweagent.exceptions": module}):
        yield module

def submitted(value):
    return {"exit_status": "Submitted", "submission": json.dumps(value)}


class CandidateTests(unittest.TestCase):
    def test_only_native_terminal_envelope_is_accepted(self):
        self.assertEqual(review.parse_candidate(submitted(candidate())), candidate())
        abstain = {"decision": "abstain", "reason": "uncertain"}
        self.assertEqual(review.parse_candidate(submitted(abstain)), abstain)
        self.assertIsNone(review.parse_candidate(None))
        for value in ({"role": "assistant", "content": json.dumps(candidate())},
                      {"output": json.dumps(candidate()), "returncode": 0},
                      {"exit_status": "RepeatedFormatError", "submission": json.dumps(candidate())}):
            self.assertIsNone(review.parse_candidate(value))
        for messages in ([], [{"role": "assistant", "content": json.dumps(candidate())}]):
            with self.assertRaises(ValueError):
                review.parse_candidate(messages)

    def test_malformed_and_test_citations_are_invalid_not_abstention(self):
        for key, value in (("assertion_marker", "other"), ("semantic_assessment", "confirmed"),
                           ("citation", {"path": "tests/test_x.py", "lines": "1-2", "evidence": "x"}),
                           ("script", "assert False, 'PILOT_ASSERTION_V1'")):
            item = candidate()
            item[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                review.parse_candidate(submitted(item))
        for value in ({}, {"decision": "abstain", "reason": " "}, [candidate()]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                review.parse_candidate(submitted(value))

    def test_useful_class_function_loop_and_helper_assertions_are_allowed(self):
        script = ("import example\nclass Case:\n    def observe(self):\n"
                  "        values = []\n        for x in range(3):\n"
                  "            values.append(example.result(x))\n        return values\n"
                  "def check():\n    values = Case().observe()\n    assert len(values) == 3\n"
                  "    assert values == [1, 2, 3], 'PILOT_ASSERTION_V1'\ncheck()\n")
        self.assertEqual(review.validate_script(script), script)
        self.assertEqual(review.validate_script(candidate()["script"]), candidate()["script"])
        self.assertIn("Functions, classes, loops", pilot.PROMPT)

    def test_fake_assertion_network_and_subprocess_are_rejected(self):
        scripts = ["raise AssertionError('PILOT_ASSERTION_V1')", "print('PILOT_ASSERTION_V1')",
                   "assert True, 'PILOT_ASSERTION_V1'", "assert 1 == 2, 'PILOT_ASSERTION_V1'",
                   "exec('x')\nassert x, 'PILOT_ASSERTION_V1'",
                   "try:\n " + candidate()["script"].replace("\n", "\n ").rstrip() +
                   "\nexcept Exception:\n pass\n"]
        scripts += ["import " + name + "\n" + candidate()["script"]
                    for name in ("subprocess", "socket", "urllib.request")]
        for script in scripts:
            with self.subTest(script=script), self.assertRaises((ValueError, SyntaxError)):
                review.validate_script(script)

    def test_gate_exactly_two_independent_assertions_and_keep_A(self):
        result = review.structural_gate(candidate(), [replay(), replay("two")])
        self.assertTrue(result["structural_gate_passed"])
        self.assertEqual(result["action"], "keep_A")
        self.assertFalse(result["trusted_semantic_oracle"])
        self.assertFalse(result["repair_authorized"])

    def test_gate_ambiguous_failures_abstain(self):
        cases = ([replay()], [replay(), replay()],
                 [replay(), replay("two", returncode=0)],
                 [replay(), replay("two", returncode=-9)],
                 [replay(), replay("two", setup_errors=True)],
                 [replay(), replay("two", script_unchanged=False)],
                 [replay(), replay("two", exception_info="timeout")],
                 [replay(), replay("two", output="AssertionError: OTHER")])
        for rows in cases:
            with self.subTest(rows=rows):
                self.assertFalse(review.structural_gate(candidate(), rows)["structural_gate_passed"])

    def test_context_preserves_public_task_not_native_solving_instructions(self):
        issue = "Public issue with unicode π and {{literal}} data\nsecond line"
        template = "SOLVE AND EDIT FILES\n{{ task }}\nSUBMIT A PATCH"
        trajectory = {"info": {"config": {"agent": {"instance_template": template,
                      "system_template": "native solver system"}}},
                      "messages": [{"role": "system", "content": "native solver system"},
                                   {"role": "user", "content": template.replace("{{ task }}", issue)},
                                   {"role": "assistant", "content": "PRIVATE SOLVING REASONING"}]}
        context = pilot.initial_context(trajectory, "frozen diff")
        self.assertEqual(context[0], {"role": "system", "content": pilot.PROMPT})
        self.assertEqual(context[1]["content"], "Public issue (verbatim data):\n" + issue +
                         "\n\nFrozen immutable A patch (data):\nfrozen diff")
        for text in ("PRIVATE SOLVING", "SOLVE AND EDIT FILES", "SUBMIT A PATCH", "native solver system"):
            self.assertNotIn(text, json.dumps(context))
        self.assertEqual(len(context), 3)
        trajectory["messages"][1]["content"] = "unverified task"
        with self.assertRaises(ValueError):
            pilot.initial_context(trajectory, "diff")
        trajectory["info"]["config"]["agent"]["instance_template"] = "{{ task }} {{ other }}"
        with self.assertRaises(ValueError):
            pilot.initial_context(trajectory, "diff")


class SandboxTests(unittest.TestCase):
    def test_no_aggregate_deadline_and_wait_cleanup_even_on_error(self):
        result = dict(returncode=0, output="ok", exception_info=None, reason_code="complete", elapsed_seconds=0)
        with patch.object(runtime.time, "monotonic", return_value=100.0), \
             patch.object(runtime, "host", return_value=result) as dispatch:
            box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
            with self.assertRaises(RuntimeError), box.model_wait():
                raise RuntimeError("model failure")
            self.assertIsNone(box._wait_started)
            with patch.object(runtime.time, "monotonic", return_value=100000.0):
                box.execute({"command": "true"})
                box.execute({"command": "true"})
            self.assertEqual(dispatch.call_count, 2)
            self.assertIsNone(runtime.BOUNDS["sandbox_seconds"])
            self.assertFalse(box.health_fault)

    def test_only_container_execution_with_baseline_compute_and_fixed_trust(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        result = dict(returncode=0, output="0 tests ran", exception_info=None, reason_code="complete", elapsed_seconds=0.01)
        with patch.object(runtime, "host", return_value=result) as dispatch, box.model_wait():
            observed = box.execute({"command": "arbitrary model command"})
            self.assertIsNone(box._wait_started)
        argv = dispatch.call_args.args[0]
        self.assertEqual(argv[:2], ["docker", "exec"])
        self.assertEqual(argv[argv.index("--user") + 1], "65534:65534")
        self.assertEqual(argv[argv.index("--workdir") + 1], "/testbed")
        self.assertIn("GIT_CONFIG_KEY_0=safe.directory", argv)
        self.assertIn("GIT_CONFIG_VALUE_0=/testbed", argv)
        self.assertNotIn("GIT_CONFIG_VALUE_0=*", argv)
        index = argv.index("timeout")
        self.assertEqual(argv[index + 1:index + 4], ["-k", "2", "180"])
        self.assertEqual(dispatch.call_args.kwargs["seconds"], 187)
        self.assertEqual(argv[-5:], ["bash", "--noprofile", "--norc", "-c", "arbitrary model command"])
        self.assertNotIn("setrlimit", " ".join(argv))
        self.assertFalse(observed["extra"]["validation_accepted"])

    def test_native_submission_interrupts_without_host_or_command_charge(self):
        value = candidate()
        value["explanation"] = "A quoted 'contract' with \"JSON\" and π"
        with native_exceptions() as kinds:
            for value in (value, {"decision": "abstain", "reason": "can't establish contract"}):
                box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
                command = pilot.REVIEW_COMMAND + " " + shlex.quote(json.dumps(value))
                with self.subTest(value=value), patch.object(runtime, "host") as host:
                    with self.assertRaises(kinds.Submitted) as caught:
                        box.execute({"command": command})
                    host.assert_not_called()
                self.assertEqual(box.commands, 0)
                message, = caught.exception.messages
                self.assertEqual(message["role"], "exit")
                self.assertEqual(review.parse_candidate(message["extra"]), value)

    def test_malformed_explicit_submission_is_invalid_without_shell_dispatch(self):
        commands = [pilot.REVIEW_COMMAND, pilot.REVIEW_COMMAND + " '{'",
                    pilot.REVIEW_COMMAND + " '{", pilot.REVIEW_COMMAND + " '{}' extra",
                    pilot.REVIEW_COMMAND + " '{}' | cat", pilot.REVIEW_COMMAND + " '{}' ; true",
                    pilot.REVIEW_COMMAND + " " + "x" * (runtime.BOUNDS["submission_bytes"] + 1)]
        with native_exceptions() as kinds, patch.object(runtime, "host") as host:
            for command in commands:
                with self.subTest(command=command[:80]):
                    box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
                    result = box.execute({"command": command})
                    self.assertEqual(result["reason_code"], "invalid_submission")
                    self.assertEqual(box.invalid_submission_attempts, 1)
                    self.assertIn("validation_error", result["extra"])
                    self.assertEqual(box.commands, 0)
            host.assert_not_called()

    def test_arbitrary_tool_stdout_never_becomes_submission(self):
        output = pilot.REVIEW_COMMAND + " " + json.dumps(candidate())
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        result = dict(returncode=0, output=output, exception_info=None, reason_code="complete", elapsed_seconds=0)
        with patch.object(runtime, "host", return_value=result) as host:
            observed = box.execute({"command": "printf arbitrary"})
        host.assert_called_once()
        self.assertEqual(observed["output"], output)
        self.assertIsNone(review.parse_candidate(observed))

    def test_first_negative_result_is_contained_and_opens_circuit(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        result = {"returncode": -9, "output": "", "exception_info": None, "elapsed_seconds": 0}
        cleanup = dict(result, returncode=0)
        with patch.object(runtime, "host", side_effect=[result, cleanup]) as dispatch:
            observed = box.execute({"command": "true"})
            self.assertEqual(observed["reason_code"], "command_execution_unconfirmed")
            self.assertTrue(observed["cleanup_succeeded"])
            with self.assertRaises(ResearchError):
                box.execute({"command": "true"})
        self.assertEqual(dispatch.call_count, 2)

    def test_setup_failures_cleanup_without_model(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        bad = {"returncode": 1, "output": "", "exception_info": None, "reason_code": "container_command_error", "elapsed_seconds": 0}
        with patch.object(runtime, "host", return_value=bad) as dispatch, self.assertRaises(ResearchError):
            box.__enter__()
        run = dispatch.call_args_list[0].args[0]
        self.assertIn("core=0:0", run)
        self.assertEqual([run[i + 1] for i, v in enumerate(run) if v == "--ulimit"], ["core=0:0"])
        for flag in ("--cpus", "--memory", "--pids-limit", "--userns", "--privileged"):
            self.assertNotIn(flag, run)
        self.assertFalse(any(arg.startswith("fsize=") for arg in run))
        self.assertIn("--pull=never", run)
        self.assertIn("--network", run)
        self.assertIn("none", run)
        self.assertIn("--cap-drop", run)
        self.assertIn("ALL", run)
        self.assertIn("no-new-privileges", run)
        self.assertNotIn("--volume", run)
        self.assertNotIn("--mount", run)
        self.assertEqual(run[-3:], ["/bin/sleep", box.image, "infinity"])
        self.assertIsNone(runtime.BOUNDS["sandbox_seconds"])
        self.assertEqual(dispatch.call_args_list[-1].args[0][:3], ["docker", "rm", "--force"])

    def test_live_preflight_does_not_require_permission_probe(self):
        report = {"blockers": [], "images": {}}
        with patch.object(runtime.shutil, "which", return_value="docker"), \
             patch.object(runtime, "host", return_value={"returncode": 0, "exception_info": None}), \
             patch.object(review, "runtime_imports") as imports, \
             patch.object(runtime, "quota_gate", side_effect=AssertionError("no synthetic permission probe")):
            self.assertIs(runtime.live_preflight(Path("unused"), {}, [], report), report)
        self.assertEqual(report["blockers"], [])
        imports.assert_called_once()

    def test_missing_image_refuses_no_pull(self):
        bad = {"returncode": 1, "output": "", "exception_info": None}
        with patch.object(runtime, "host", return_value=bad) as dispatch, self.assertRaises(ResearchError):
            runtime.local_image("missing:latest")
        self.assertEqual(dispatch.call_args.args[0][1:3], ["image", "inspect"])

    def test_invalid_base_and_host_dispatch_refused(self):
        with self.assertRaises(ResearchError):
            runtime.Sandbox("tag:latest", "base;bad", b"patch")
        with self.assertRaises(ResearchError):
            runtime.host(["bash", "-c", "model command"])

    def test_base_restoration_order_and_fail_before_patch_transport(self):
        base, image_head = "a" * 40, "b" * 40
        cases = ((image_head, "dirty", "", base, ""),
                 (image_head, "", "checkout error", base, ""),
                 (image_head, "", "", image_head, ""),
                 (image_head, "", "", base, "dirty"),
                 (image_head, "", "", base, ""), (base, "", base, ""))
        for values in cases:
            box = runtime.Sandbox("sha256:" + "a" * 64, base, b"patch")
            calls, pending = [], iter(values)
            def fixed(argv, data=None):
                calls.append((argv, data))
                if data is not None:
                    raise RuntimeError("transport reached")
                value = next(pending)
                if value == "checkout error":
                    raise ResearchError(value)
                return value
            success = values[-1] == "" and values[-2] == base and values[1] == "" and "checkout error" not in values
            with self.subTest(values=values), patch.object(box, "fixed", side_effect=fixed):
                with self.assertRaises((ResearchError, RuntimeError)):
                    box.setup()
            self.assertEqual(any(data is not None for _, data in calls), success)
            for argv, _ in calls[:len(calls) - int(success)]:
                self.assertEqual(argv[:2], ["env", "-i"])
                self.assertIn("core.hooksPath=/dev/null", argv)
                self.assertNotIn("--force", argv)
            if success:
                self.assertEqual(box.checks, [{"kind": "base_restoration", "image_head": values[0],
                                              "expected_base": base, "restored_head": base}])
                self.assertEqual(calls[1][0][-3:], ["status", "--porcelain", "--untracked-files=all"])
                self.assertEqual(calls[-2][0][-3:], calls[1][0][-3:])
                if values[0] != base:
                    self.assertEqual(calls[2][0][-3:], ["checkout", "--detach", base])

    def test_restored_base_precedes_hash_check_apply_and_read_only(self):
        base = "a" * 40
        box = runtime.Sandbox("sha256:" + base + "a" * 24, base, b"patch")
        outputs = ["b" * 40, "", "", base, "", "", digest(b"patch"), "", "", "", "", "diff", ""]
        health = dict(returncode=0, exception_info=None, output='PILOT_PUBLIC_IMPORTS_V1 {"planned_public_imports": [], "checked_public_imports": [], "status": "not_applicable", "failed_public_import": null}')
        with patch.object(box, "fixed", side_effect=outputs) as fixed, \
             patch.object(box, "execute", return_value=health) as execute:
            box.setup()
        calls = fixed.call_args_list
        self.assertEqual(calls[5].args[1], b"patch")
        self.assertEqual(calls[6].args[0], ["sha256sum", "/tmp/pilot-A.patch"])
        self.assertEqual(calls[7].args[0][-3:], ["apply", "--check", "/tmp/pilot-A.patch"])
        self.assertEqual(calls[8].args[0][-2:], ["apply", "/tmp/pilot-A.patch"])
        self.assertIn("chmod -R a-w /testbed", calls[9].args[0][-1])
        self.assertEqual(box.applied_diff, "diff")
        commands = [call.args[0]["command"] for call in execute.call_args_list]
        self.assertEqual(commands[0], "git status --porcelain --untracked-files=all")
        self.assertTrue(commands[1].startswith("python -B -c "))
        program = shlex.split(commands[1])[-1]
        ast.parse(program, feature_version=(3, 5))
        self.assertIn("astropy.modeling", program)
        self.assertIn("not_applicable", program)
        self.assertEqual([c["kind"] for c in box.checks[-2:]],
                         ["unprivileged_git_preflight", "unprivileged_import_preflight"])

    def test_setup_and_start_diagnostics_are_bounded(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        bad = dict(returncode=7, output="x" * 1500 + "OMITTED", exception_info="deadline", reason_code="host_timeout", elapsed_seconds=0)
        with patch.object(runtime, "host", return_value=bad):
            with self.assertRaises(ResearchError) as error:
                box.fixed(["git", "status"])
            self.assertIn("command=['git', 'status'] rc=7 exception='deadline'", str(error.exception))
            self.assertNotIn("OMITTED", str(error.exception))
            self.assertEqual(box.checks[0]["argv"], ["git", "status"])
            with self.assertRaises(ResearchError) as error:
                box.__enter__()
            self.assertIn("image=" + box.image + " rc=7 exception='deadline'", str(error.exception))
            self.assertNotIn("OMITTED", str(error.exception))

    def test_live_setup_error_retains_bounded_details(self):
        iid = "example__project-1"
        config = {"environment": {"image": "docker.io/swebench/sweb.eval.x86_64.example_1776_project-1:latest"}}
        report = {"blockers": [], "images": {}}
        with patch.object(runtime.shutil, "which", return_value="docker"), \
             patch.object(runtime, "host", return_value={"returncode": 0, "exception_info": None}), \
             patch.object(runtime, "read_json", return_value=config), \
             patch.object(runtime, "read_regular", return_value=b"patch"), \
             patch.object(runtime, "local_image", return_value="sha256:" + "a" * 64), \
             patch.object(review, "runtime_imports"), \
             patch.object(runtime, "Sandbox", side_effect=ResearchError("x" * 3000 + "OMITTED")):
            runtime.live_preflight(Path("unused"), {iid: {"base_commit": "a" * 40}},
                                   [{"eligible": True, "instance_id": iid}], report)
        self.assertEqual(report["blockers"], ["runtime/setup: ResearchError: " + "x" * 3000])


class CorrectionTests(unittest.TestCase):
    def test_retry_defaults_are_baseline_aligned_and_do_not_mutate_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(review.retry_settings(), {
                "MINI_MAX_ATTEMPTS": "90", "MINI_RETRY_WAIT_SECONDS": "10",
                "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1"})
            self.assertEqual(dict(os.environ), {})

    def test_retry_explicit_settings_preserved_without_mutation(self):
        for attempts, wait in (("1", "0.5"), ("12", "2.5"), ("90", "10")):
            env = {"MINI_MAX_ATTEMPTS": attempts, "MINI_RETRY_WAIT_SECONDS": wait,
                   "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1"}
            saved = dict(env)
            with self.subTest(env=env), patch.dict(os.environ, {}, clear=True):
                settings = review.retry_settings(env)
                self.assertEqual(settings["MINI_MAX_ATTEMPTS"], attempts)
                self.assertEqual(float(settings["MINI_RETRY_WAIT_SECONDS"]), float(wait))
                self.assertEqual(settings["MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT"], "1")
                self.assertEqual(env, saved)
                self.assertEqual(dict(os.environ), {})
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(review.retry_settings(), settings)
                self.assertEqual(dict(os.environ), env)

    def test_retry_invalid_settings_rejected(self):
        cases = {
            "MINI_MAX_ATTEMPTS": ("0", "-1", "91", "1.5", "nan", "inf", "bad", ""),
            "MINI_RETRY_WAIT_SECONDS": ("0", "-1", "nan", "inf", "-inf", "bad", ""),
            "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": ("0", "2", "-1", "1.5", "bad", ""),
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises((ValueError, RuntimeError)):
                    review.retry_settings({key: value})

    def test_native_kwargs_deep_merge(self):
        config = {"model": {"model_name": pilot.MODEL, "model_kwargs": {
            "temperature": 0.7, "nested": {"keep": [1]}, "max_tokens": 12,
            "timeout": 300, "parallel_tool_calls": True, "drop_params": True, "num_retries": 5}}}
        saved = deepcopy(config)
        effective = review.effective_model_config(config)
        kwargs = effective["model_kwargs"]
        self.assertEqual(kwargs["temperature"], 0.7)
        self.assertEqual({k: kwargs[k] for k in ("num_retries", "timeout", "max_tokens",
                         "parallel_tool_calls", "drop_params")},
                         dict(num_retries=0, timeout=300, max_tokens=12,
                              parallel_tool_calls=True, drop_params=True))
        kwargs["nested"]["keep"].append(2)
        self.assertEqual(config, saved)

    def run_loop(self, final_at=1, abstain=False, mode="submit", initial_calls=0):
        from .mini_agent import ExceptionTypes
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        with native_exceptions() as kinds:
            class Agent:
                def __init__(self):
                    self.config = SimpleNamespace(max_consecutive_format_errors=3)
                    self.messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
                    self.n_calls, self.cost, self.n_consecutive_format_errors = initial_calls, 0, 0
                def step(self):
                    self.n_calls += 1
                    value = {"decision": "abstain", "reason": "uncertain"} if abstain else candidate()
                    self.messages.append({"role": "assistant", "content": json.dumps(value)})
                    if mode == "health":
                        box.health_fault = True
                    if mode == "format":
                        raise kinds.FormatError({"role": "user", "content": "format", "extra": {"cost": 0.25}})
                    if mode == "error":
                        raise RuntimeError("query failure")
                    if self.n_calls - initial_calls == final_at:
                        if mode == "native_exit":
                            raise kinds.LimitsExceeded({"role": "exit", "content": "limit", "extra": {"exit_status": "LimitsExceeded"}})
                        if mode != "prose":
                            payload = "{" if mode == "invalid" else json.dumps(value)
                            box.execute({"command": pilot.REVIEW_COMMAND + " " + shlex.quote(payload)})
                def add_messages(self, *messages):
                    self.messages.extend(messages)
                def handle_uncaught_exception(self, error):
                    self.add_messages({"role": "exit", "content": "error", "extra": {"exit_status": "RuntimeError"}})
                def serialize(self):
                    return {"messages": deepcopy(self.messages), "info": deepcopy(self.messages[-1].get("extra", {}))}
            agent = Agent()
            prefix = deepcopy(agent.messages)
            with patch.object(runtime, "host") as host:
                result = review.review_loop(agent, box, exceptions=ExceptionTypes(kinds.FormatError, kinds.InterruptAgentFlow, kinds.LimitsExceeded))
                host.assert_not_called()
            self.assertEqual(agent.messages[:2], prefix)
            return agent, result

    def test_final_query_and_early_native_submission_attribution(self):
        self.assertEqual(tuple(pilot.POLICY[key] for key in
            ("max_queries_per_seed", "finalization_queries", "max_logical_queries")), (30, 3, 270))
        for index in (1, 2, 27, 28, 29, 30):
            for abstain in (True, False):
                agent, (value, loop) = self.run_loop(index, abstain, initial_calls=7)
                self.assertEqual(agent.n_calls, 7 + index)
                self.assertFalse(loop.errors)
                self.assertEqual(value["decision"], "abstain" if abstain else "candidate")
                self.assertEqual(value["submission_query_index"], index)
                self.assertEqual(value["stop_reason"], "explicit_abstention" if abstain else "candidate_submitted")
                self.assertEqual(loop.status, "Submitted")
                self.assertEqual(agent.serialize()["info"], loop.native_exit)
                self.assertEqual(review.parse_candidate(loop.native_exit)["decision"], value["decision"])

    def test_no_assistant_json_or_query_errors_masquerade_as_abstention(self):
        for mode, calls, reason in (("prose", pilot.POLICY["max_queries_per_seed"], "task_query_budget_exhausted"), ("format", 3, "native_exit"),
                                    ("native_exit", 2, "native_exit"), ("invalid", pilot.POLICY["max_queries_per_seed"], "invalid_submission"),
                                    ("error", 1, "runtime_error")):
            agent, (value, loop) = self.run_loop(2, mode=mode)
            self.assertEqual(agent.n_calls, calls)
            self.assertEqual(value, {"decision": "none", "stop_reason": reason})
            self.assertEqual(bool(loop.errors), mode == "error")
            if mode == "format":
                self.assertEqual(agent.cost, 0.75)
                self.assertEqual(loop.status, "RepeatedFormatError")

    def test_no_query_after_health_fault(self):
        agent, (value, _) = self.run_loop(4, mode="health")
        self.assertEqual(agent.n_calls, 1)
        self.assertEqual(value["stop_reason"], "task_tool_failure")

    def test_citation_program_python35_shape_and_escape_rejection(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
        checked = json.dumps({"reason_code": "citation_matched", "evidence_found": True})
        with patch.object(box, "fixed", return_value=checked) as fixed:
            self.assertTrue(box.citation(candidate())["evidence_found"])
        argv = fixed.call_args.args[0]
        program = argv[argv.index("-c") + 1]
        ast.parse(program, feature_version=(3, 5))
        self.assertNotIn("is_relative_to", program)
        with patch.object(sys, "argv", ["citation", "../../etc/passwd", "1", "2", "secret"]), \
             patch.object(builtins, "print") as output:
            exec(program, {})
        self.assertEqual(json.loads(output.call_args.args[0]),
                         {"reason_code": "citation_path_invalid", "evidence_found": False})

    def test_timeouts_are_contained_before_health_circuit_opens(self):
        for rc, error in ((124, None), (137, None), (-9, "host_timeout")):
            box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"patch")
            result = dict(returncode=rc, output="partial", exception_info=error, elapsed_seconds=0)
            cleanup = dict(returncode=0, output="", exception_info=None)
            with patch.object(runtime, "host", side_effect=[result, cleanup]) as host:
                observed = box.execute({"command": "true"})
                self.assertTrue(box.health_fault)
                self.assertTrue(observed["cleanup_succeeded"])
                with self.assertRaises(ResearchError):
                    box.execute({"command": "true"})
                self.assertEqual(host.call_count, 2)

    def test_shared_quota_explicit_compatible_and_unmodified(self):
        from . import common
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "runs").mkdir()
            env = dict(MINI_QUOTA_LEDGER=str(root / "runs/global.jsonl"), MINI_QUOTA_SCOPE="real-shared",
                       MINI_QUOTA_WINDOW="actual-provider-window", MINI_REQUEST_ALLOWANCE="450",
                       MINI_MIN_INTERVAL_SECONDS="7")
            with patch.object(runtime, "BASE", root), patch.object(common, "BASE", root), \
                 patch.object(common.baseline, "BASE", root), \
                 patch.object(review, "trusted_import", return_value=review.trusted_import("quota", pilot.BASE / "quota.py")), \
                 patch.dict(os.environ, env, clear=True):
                gate = runtime.quota_gate()
                with gate._locked():
                    pass
                raw = gate.path.read_bytes()
                self.assertEqual(runtime.quota_gate().allowance, 450)
                self.assertEqual(gate.path.read_bytes(), raw)
                self.assertEqual(dict(os.environ), env)
                for key, value in (("MINI_REQUEST_ALLOWANCE", "0"), ("MINI_REQUEST_ALLOWANCE", "451"),
                                   ("MINI_QUOTA_SCOPE", "wrong"), ("MINI_MIN_INTERVAL_SECONDS", "3"),
                                   ("MINI_QUOTA_LEDGER", str(root / "outside.jsonl"))):
                    with patch.dict(os.environ, {key: value}), self.assertRaises((ValueError, RuntimeError)):
                        runtime.quota_gate()
                for key in env:
                    reduced = dict(env)
                    del reduced[key]
                    with patch.dict(os.environ, reduced, clear=True), self.assertRaisesRegex(ValueError, "explicit shared"):
                        runtime.quota_gate()

    def test_review_persists_effective_config_shared_counters_and_two_restores(self):
        class Box:
            count = 0
            def __init__(self, *_):
                Box.count += 1
                self.identifier = str(Box.count)
                self.checks, self.health_fault = [], False
            def __enter__(self):
                return self
            def __exit__(self, *_):
                pass
            def model_wait(self):
                return nullcontext()
            def citation(self, _):
                return {"evidence_found": True}
            def replay(self, _):
                return replay(self.identifier)
        class Agent:
            def __init__(self, *_a, **_k):
                self.messages, self.n_calls = [], 0
            def serialize(self):
                return {"messages": self.messages, "info": {}}
        config = {"model": {"model_kwargs": {"temperature": 0.5, "timeout": 300,
                  "parallel_tool_calls": True, "drop_params": True}}, "agent": {}}
        context = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        counters = [{"reservations": 100, "responses": 99, "errors": 1},
                    {"reservations": 102, "responses": 101, "errors": 1}]
        saved = {}
        model = SimpleNamespace()
        def loop(*_):
            model._pilot_dispatch_events.extend([
                dict(query_index=1, reservation=101, attempt_number=1, event=event)
                for event in ("reservation", "response")])
            return dict(candidate(), stop_reason="candidate_submitted", submission_query_index=1), SimpleNamespace(errors=[])
        def write(path, data):
            saved[path.name] = data
            path.write_bytes(data)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(review, "runtime_imports", return_value=(Agent, lambda **_k: model)), \
             patch.object(review, "load_bundle", return_value=({"artifacts": {}}, [])), patch.object(review, "read_regular", return_value=b"A"), \
             patch.object(review, "read_json", side_effect=[context, config]), \
             patch.object(review, "review_loop", side_effect=loop), \
             patch.object(review, "ledger_counts", side_effect=counters), \
             patch.object(review.baseline, "write_new", side_effect=write), \
             patch.object(runtime, "Sandbox", Box), patch.object(runtime, "quota_gate", return_value=object()):
            result = review.review_one(Path(directory), "seed", "a" * 40, "image", Path(directory),
                                      {"input_usd_per_million": 1, "output_usd_per_million": 2})
        effective = json.loads(saved["effective-model-config.json"])
        self.assertEqual(effective["model_kwargs"]["temperature"], 0.5)
        self.assertEqual(effective["model_kwargs"]["timeout"], 300)
        self.assertTrue(effective["model_kwargs"]["parallel_tool_calls"])
        self.assertTrue(effective["model_kwargs"]["drop_params"])
        self.assertEqual(effective["model_kwargs"]["max_tokens"], 4096)
        self.assertEqual(effective["model_kwargs"]["num_retries"], 0)
        physical = result["accounting"]["physical_gate_counters"]
        self.assertEqual(physical["before"], counters[0])
        self.assertEqual(physical["delta"]["reservations"], 2)
        self.assertIn("other callers", physical["attribution"])
        self.assertEqual(json.loads(saved["dispatch-events.json"]), model._pilot_dispatch_events)
        self.assertEqual(json.loads(saved["clock-events.json"]), [])
        self.assertEqual(result["accounting"]["pilot_dispatch_counters"],
                         dict(reservations=1, responses=1, errors=0))
        self.assertIn("own durable", result["accounting"]["dispatch_event_attribution"])
        self.assertEqual(Box.count, 3)  # review plus two independent restored A containers
        self.assertTrue(result["gate"]["structural_gate_passed"])

    def test_native_response_pricing_known_and_unknown_is_not_billing(self):
        for known, cost in ((True, 0.017), (True, 0), (False, 0), (False, None)):
            accounting = {"cost_known": known, "cost_usd": cost}
            for pricing in (None, {"input_usd_per_million": 999999}):
                with self.subTest(known=known, cost=cost, pricing=pricing):
                    result = runtime.usage_priced_cost(accounting, pricing)
                    self.assertEqual(result["actual_usage_priced_cost_usd"], cost if known else None)
                    self.assertEqual(result["pricing_source"], "native_mini_litellm_response_pricing")
                    self.assertIsNone(result["pricing"])
                    self.assertIsNone(result["billing_cost_usd"])
                    self.assertIn("not a reconciled invoice", result["billing_note"])
                    self.assertIn("failed dispatch billing remain unknown", result["billing_note"])


class SourceDiscoveryTests(unittest.TestCase):
    def test_installed_wheel_and_editable_sources_preferred(self):
        with tempfile.TemporaryDirectory() as directory:
            for layout in ("site-packages", "checkout/src"):
                package = Path(directory) / layout / "minisweagent"
                package.mkdir(parents=True)
                (package / "__init__.py").write_text("raise AssertionError('must not import Mini')")
                spec = SimpleNamespace(origin=str(package / "__init__.py"))
                with self.subTest(layout=layout), patch.object(pilot.importlib.util, "find_spec", return_value=spec) as lookup:
                    self.assertEqual(pilot.discover_mini_source(), package.resolve())
                    lookup.assert_called_once_with("minisweagent")

    def test_absent_package_uses_sibling_checkout(self):
        with patch.object(pilot.importlib.util, "find_spec", return_value=None):
            self.assertEqual(pilot.discover_mini_source(),
                             pilot.BASE.parents[2] / "mini-swe-agent/src/minisweagent")

    def test_malformed_installed_source_never_falls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "module.py").write_text("# not a package")
            for origin in (None, str(root / "missing/__init__.py"), str(root / "module.py")):
                with self.subTest(origin=origin), \
                     patch.object(pilot.importlib.util, "find_spec", return_value=SimpleNamespace(origin=origin)), \
                     self.assertRaisesRegex(ResearchError, "missing inspected Mini source") as error:
                    pilot.discover_mini_source()
                self.assertIn(sys.executable, str(error.exception))
                self.assertIn("activate the benchmark venv", str(error.exception))
                self.assertIn(origin or "spec.origin missing", str(error.exception))

    def test_real_top_level_lookup_does_not_import_mini_or_dependencies(self):
        original_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            if name.split(".")[0] in {"minisweagent", "dotenv", "litellm", "google", "openai"}:
                raise AssertionError("unexpected import: " + name)
            return original_import(name, *args, **kwargs)
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / "minisweagent"
            package.mkdir()
            (package / "__init__.py").write_text("raise AssertionError('Mini imported')")
            with patch.object(sys, "path", [directory] + sys.path), \
                 patch.object(builtins, "__import__", side_effect=guarded_import):
                self.assertEqual(pilot.discover_mini_source(), package.resolve())
            self.assertNotIn("minisweagent", sys.modules)

    def test_missing_source_fails_before_output_mkdir(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "new-bundle"
            missing = Path(directory) / "missing-mini"
            with patch.object(pilot, "runtime_path", side_effect=lambda p: output if p == "output" else Path(p)), \
                 patch.object(pilot, "outside_prepared"), \
                 patch.object(pilot, "read_regular", return_value=b'{}'), \
                 patch.object(pilot.baseline, "validate_cohort", return_value=[]), \
                 patch.object(pilot, "parse_json", return_value={"tasks": {}, "sources": []}), \
                 patch.object(pilot, "MINI", missing), patch.object(Path, "mkdir") as mkdir:
                with self.assertRaisesRegex(ResearchError, "missing inspected Mini source") as error:
                    pilot.prepare("output", "archive/manifest.json")
                mkdir.assert_not_called()
            self.assertFalse(output.exists())
            self.assertIn(str(missing / "__init__.py"), str(error.exception))
            self.assertIn(sys.executable, str(error.exception))


class PreparationTests(unittest.TestCase):
    def test_archive_rebase_and_escaping_rejected(self):
        good = "/mnt/e/H2Loop/experiments/swebench_lite_baseline/runs/a-001/preds.json"
        self.assertEqual(pilot.mapped_source(good), pilot.BASE / "runs/a-001/preds.json")
        for path in ("/etc/passwd", "runs/../outside", "swebench_lite_baseline/../x"):
            with self.assertRaises(ResearchError):
                pilot.mapped_source(path)

    def test_symlink_ancestor_refused(self):
        from . import common
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "runs").mkdir()
            (root / "runs" / "target").mkdir()
            (root / "runs" / "link").symlink_to(root / "runs" / "target", target_is_directory=True)
            with patch.object(common, "BASE", root), patch.object(common.baseline, "BASE", root):
                with self.assertRaisesRegex(ResearchError, "symlink"):
                    runtime_path(root / "runs" / "link" / "new.json")

    def test_plan_never_dispatches_or_imports_native(self):
        args = SimpleNamespace(bundle="runs/absent-pilot-fixture", prepared_dir=".runtime/prepared",
                               execution_output="runs/absent-pilot-fixture/execution", model=pilot.MODEL, pricing=None)
        with patch.object(runtime, "host", side_effect=AssertionError("must not dispatch")), \
             patch.dict(os.environ, {}, clear=True), \
             patch.object(review, "runtime_imports", side_effect=AssertionError("must not import Mini")):
            result = runtime.preflight(args)
        self.assertIn("MINI_QUOTA_LEDGER", " ".join(result["blockers"]))
        self.assertIsNone(result["pricing"])
        self.assertFalse(any(b.startswith("pricing:") for b in result["blockers"]))
        self.assertTrue(result["blockers"])
        self.assertEqual(result["new_model_calls"], 0)
        self.assertFalse(result["full_pair_driver_ready"])

    def test_deprecated_pricing_flag_is_optional_and_ignored(self):
        for pricing in (None, "/missing/ignored/pricing.json"):
            args = SimpleNamespace(bundle="runs/absent-pilot-fixture", prepared_dir=".runtime/prepared",
                                   execution_output="runs/absent-pilot-fixture/execution", model=pilot.MODEL,
                                   pricing=pricing)
            with patch.dict(os.environ, {}, clear=True):
                report = runtime.preflight(args)
            self.assertIsNone(report["pricing"])
            self.assertFalse(any(b.startswith("pricing:") for b in report["blockers"]))
        with patch.object(runtime, "preflight", return_value={"blockers": []}) as preflight, \
             patch("builtins.print"):
            self.assertEqual(pilot.main(["--plan", "--pricing", "ignored.json"]), 0)
        self.assertEqual(preflight.call_args.args[0].pricing, "ignored.json")

    def test_prepare_fixture_freezes_nine_and_records_missing_A(self):
        from . import common
        cohort = json.loads((pilot.BASE / "cohort.json").read_bytes())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            mini = root / "mini"
            mini.mkdir()
            (mini / "__init__.py").write_text("# synthetic Mini source")
            (root / "cohort.json").write_text(json.dumps(cohort))
            run = root / "runs" / "archive"
            run.mkdir(parents=True)
            tasks, sources = {}, []
            for index, row in enumerate(cohort["instances"]):
                iid = row["instance_id"]
                trajectory = {"instance_id": iid, "trajectory_format": "mini-swe-agent-1.1",
                              "info": {"mini_version": "2.4.6", "exit_status": "Submitted",
                                       "submission": "frozen diff", "config": {
                                           "model_type": "free_tier_model.FreeTierModel",
                                           "model": {"model_name": pilot.MODEL},
                                           "environment_type": "minisweagent.environments.docker.DockerEnvironment",
                                           "environment": {}, "agent": {"instance_template": "{{ task }}",
                                               "system_template": "native system"}}},
                              "messages": [{"role": "system", "content": "native system"},
                                           {"role": "user", "content": "native task"},
                                           {"role": "assistant", "content": "SOLVING REASONING NOT INPUT"}]}
                trajectory_path = run / (iid + ".traj.json")
                prediction_path = run / (iid + ".preds.json")
                prediction = {iid: {"instance_id": iid, "model_name_or_path": pilot.MODEL, "model_patch": "frozen diff"}}
                for path, value in ((trajectory_path, trajectory), (prediction_path, prediction)):
                    if index != 9:
                        path.write_text(json.dumps(value))
                    sources.append({"path": str(path), "sha256": digest(json.dumps(value).encode())})
                tasks[iid] = {"selected_attempt": 0, "attempts": [{"trajectory_source": str(trajectory_path),
                                                                   "prediction_source": str(prediction_path)}]}
            manifest = run / "manifest.json"
            manifest.write_text(json.dumps({"tasks": tasks, "sources": sources}))
            with patch.object(pilot, "BASE", root), patch.object(common, "BASE", root), patch.object(common.baseline, "BASE", root):
                with patch.object(pilot, "read_regular", side_effect=lambda p: p.read_bytes() if p.exists() else b"fixture-code"):
                    # Missing native source still must fail regular-file validation.
                    original = pilot.selected_payload
                    def selected(iid, attempt, expected, mode="fresh"):
                        if not Path(attempt["trajectory_source"]).exists():
                            raise OSError("missing selected A")
                        return original(iid, attempt, expected, mode)
                    with patch.object(pilot, "selected_payload", side_effect=selected), patch.object(pilot, "MINI", mini):
                        result = pilot.prepare("runs/frozen", manifest)
            self.assertEqual(result["eligible_count"], 9)
            self.assertEqual(result["cohort_count"], 10)
            self.assertEqual(result["new_model_calls"], 0)
            rows = json.loads((root / "runs/frozen/cohort-status.json").read_bytes())
            self.assertFalse(rows[-1]["eligible"])
            for path in (root / "runs/frozen/seeds").glob("*/review-context.json"):
                self.assertNotIn("SOLVING REASONING NOT INPUT", path.read_text())

    def test_files_and_functions_remain_small(self):
        for path in Path(pilot.__file__).parent.glob("pilot*.py"):
            text = path.read_text()
            self.assertLess(len(text.splitlines()), 800, path.name)
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.assertLess(node.end_lineno - node.lineno + 1, 80, f"{path.name}:{node.name}")


if __name__ == "__main__":
    unittest.main()
