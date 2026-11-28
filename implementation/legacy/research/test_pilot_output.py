"""Offline PIPE/selector output regressions; no Docker or provider calls.

Only fixed, test-authored Python snippets reach a real child interpreter. The
host API still receives Docker argv, exercising its production dispatch guard.
"""
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from . import pilot_runtime as runtime


import json
import tempfile
from . import pilot, pilot_review as review
from .pilot_tests import candidate, native_exceptions
from .mini_agent import ExceptionTypes

REAL_HOST = runtime.host
REAL_SANDBOX = runtime.Sandbox
REAL_REVIEW_LOOP = review.review_loop
CAP = 32768
WARNING = "\n[output truncated; command status reported separately]\n"
DOCKER_ARGV = ["docker", "exec", "offline-fixture", "unused"]
REAL_POPEN = subprocess.Popen
REAL_TEMPFILE = runtime.tempfile.TemporaryFile
WORKSPACE = Path(__file__).resolve().parent.parent


class OfflineOutputTests(unittest.TestCase):
    def setUp(self):
        # Fail closed if any test forgets to install its explicit interceptor.
        self.no_popen = patch.object(runtime.subprocess, "Popen", side_effect=AssertionError("unintercepted process"))
        self.no_run = patch.object(runtime.subprocess, "run", side_effect=AssertionError("unexpected subprocess.run"))
        self.no_popen.start()
        self.no_run.start()
        self.addCleanup(self.no_popen.stop)
        self.addCleanup(self.no_run.stop)
        self.assertEqual(runtime.BOUNDS["output_bytes"], CAP)

    @contextmanager
    def child(self, program):
        """Replace argv, never execute any part of the incoming Docker command."""
        children, stdin_writes = [], []

        class StdinOnly:
            def __init__(self):
                self.file = REAL_TEMPFILE()
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return self.file.__exit__(*args)
            def write(self, data):
                stdin_writes.append(bytes(data))
                return self.file.write(data)
            def seek(self, *args):
                return self.file.seek(*args)
            def fileno(self):
                return self.file.fileno()

        def launch(argv, **kwargs):
            self.assertEqual(argv, DOCKER_ARGV)
            self.assertIs(kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
            self.assertIsInstance(kwargs["stdin"], StdinOnly)
            self.assertEqual(set(kwargs), {"stdin", "stdout", "stderr"})
            proc = REAL_POPEN([sys.executable, "-I", "-B", "-c", program],
                              cwd=WORKSPACE, **kwargs)
            children.append(proc)
            return proc

        with patch.object(runtime.subprocess, "Popen", side_effect=launch) as popen, \
                patch.object(runtime.tempfile, "TemporaryFile", side_effect=StdinOnly) as scratch:
            try:
                yield SimpleNamespace(children=children, writes=stdin_writes,
                                      popen=popen, scratch=scratch)
            finally:
                for proc in children:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=5)
                    if proc.stdout and not proc.stdout.closed:
                        proc.stdout.close()

    def invoke_child(self, program, *, seconds=5, data=None):
        with self.child(program) as fixture:
            result = runtime.host(list(DOCKER_ARGV), seconds=seconds, data=data)
            fixture.popen.assert_called_once()
            # Temporary storage is exclusively stdin, never an output spool.
            fixture.scratch.assert_called_once_with()
            self.assertEqual(fixture.writes, [data] if data else [])
            self.assertIsNotNone(fixture.children[0].poll())
            self.assertTrue(fixture.children[0].stdout.closed)
        self.assertLessEqual(len(result["output"].encode("utf-8")), CAP)
        return result

    def assert_truncated(self, result, rc):
        self.assertEqual(result["returncode"], rc)
        self.assertTrue(result["output_truncated"])
        self.assertEqual(result["reason_code"], "output_limit_exceeded")
        self.assertIsNone(result["exception_info"])
        self.assertTrue(result["command_completed"])
        self.assertTrue(result["output"].endswith(WARNING))
        self.assertLessEqual(len(result["output"].encode("utf-8")), CAP)

    def test_finite_huge_output_is_drained_without_killing_success_or_failure(self):
        for rc in (0, 23):
            with self.subTest(returncode=rc):
                # Much larger than a pipe buffer; exit status and end marker
                # require the child to finish all writes, rather than be killed.
                result = self.invoke_child(
                    "import os,sys; "
                    "[os.write(1,b'x'*65536) for _ in range(128)]; "
                    "os.write(2,b'finished'); sys.exit(%d)" % rc)
                self.assert_truncated(result, rc)
                self.assertEqual(len(result["output"].encode("utf-8")), CAP)
                self.assertTrue(result["output"].startswith("x" * 100))

    def test_exact_cap_is_not_truncated(self):
        result = self.invoke_child("import sys; sys.stdout.buffer.write(b'x'*32768)")
        self.assertEqual(result["output"], "x" * CAP)
        self.assertFalse(result["output_truncated"])
        self.assertEqual(result["reason_code"], "complete")
        self.assertEqual(result["returncode"], 0)
        self.assertTrue(result["command_completed"])

    def test_one_byte_over_cap_includes_warning_inside_cap(self):
        result = self.invoke_child("import sys; sys.stdout.buffer.write(b'x'*32769)")
        self.assert_truncated(result, 0)
        self.assertEqual(len(result["output"].encode()), CAP)

    def test_short_nonzero_output_preserves_actual_status(self):
        result = self.invoke_child("import sys; print('failed'); sys.exit(7)")
        self.assertEqual(result["returncode"], 7)
        self.assertEqual(result["output"], "failed\n")
        self.assertFalse(result["output_truncated"])
        self.assertEqual(result["reason_code"], "container_command_error")
        self.assertTrue(result["command_completed"])

    def test_stdout_and_stderr_are_merged(self):
        result = self.invoke_child("import os; os.write(1,b'out\\n'); os.write(2,b'err\\n')")
        self.assertEqual(result["output"], "out\nerr\n")
        self.assertFalse(result["output_truncated"])

    def test_stdin_can_use_temporary_file_but_output_cannot(self):
        payload = b"bounded fixture input\n"
        result = self.invoke_child(
            "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())", data=payload)
        self.assertEqual(result["output"].encode(), payload)

    def test_invalid_utf8_expansion_cannot_exceed_output_cap(self):
        for count in (12000, CAP, CAP * 4):
            with self.subTest(raw_bytes=count):
                result = self.invoke_child(
                    "import sys; sys.stdout.buffer.write(b'\\xff'*%d)" % count)
                self.assert_truncated(result, 0)
                self.assertIn("�", result["output"])
                self.assertEqual(result["output"].encode().decode(), result["output"])

    def test_small_invalid_utf8_is_replaced_without_truncation(self):
        result = self.invoke_child("import sys; sys.stdout.buffer.write(b'a\\xffb')")
        self.assertEqual(result["output"], "a�b")
        self.assertFalse(result["output_truncated"])
        self.assertEqual(result["reason_code"], "complete")

    def test_multibyte_boundary_does_not_break_utf8_or_hide_warning(self):
        result = self.invoke_child("import sys; sys.stdout.buffer.write(('€'*20000).encode())")
        self.assert_truncated(result, 0)
        self.assertNotIn("�", result["output"])

    def test_continuous_output_checks_real_tiny_deadline(self):
        started = time.monotonic()
        result = self.invoke_child(
            "import os\nwhile True:\n os.write(1,b'x'*65536)\n", seconds=0.3)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result["exception_info"], "host_timeout")
        self.assertEqual(result["reason_code"], "host_timeout")
        self.assertLess(result["returncode"], 0)
        self.assertFalse(result["command_completed"])
        self.assertTrue(result["output_truncated"])
        self.assertTrue(result["output"].endswith(WARNING))

    def test_non_docker_dispatch_rejected_before_popen(self):
        with self.assertRaises(ValueError):
            runtime.host([sys.executable, "-c", "raise AssertionError"])
        runtime.subprocess.Popen.assert_not_called()

    def fake_host(self, chunks, polls, rc=0):
        """Raw Popen/selector fixture for deterministic exit versus EOF races."""
        stream = Mock()
        stream.fileno.return_value = 42
        proc = Mock(stdout=stream, returncode=rc)
        poll_values = iter(polls)
        proc.poll.side_effect = lambda: next(poll_values, rc)
        active = {42: SimpleNamespace(fd=42, fileobj=stream)}
        selector = Mock()
        selector.__enter__ = Mock(return_value=selector)
        selector.__exit__ = Mock(return_value=False)
        selector.get_map.side_effect = lambda: active
        selector.select.side_effect = lambda _seconds: [(active[42], 1)] if active else []
        selector.unregister.side_effect = lambda _stream: active.pop(42)
        with patch.object(runtime.subprocess, "Popen", return_value=proc) as popen, \
                patch.object(runtime.selectors, "DefaultSelector", return_value=selector), \
                patch.object(runtime.os, "set_blocking") as blocking, \
                patch.object(runtime.os, "read", side_effect=chunks) as read, \
                patch.object(runtime.time, "sleep") as sleep:
            result = runtime.host(list(DOCKER_ARGV), seconds=1)
        self.assertEqual(popen.call_args.args[0], DOCKER_ARGV)
        self.assertIs(popen.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(popen.call_args.kwargs["stderr"], subprocess.STDOUT)
        blocking.assert_called_once_with(42, False)
        selector.register.assert_called_once_with(stream, runtime.selectors.EVENT_READ)
        selector.unregister.assert_called_once_with(stream)
        proc.kill.assert_not_called()
        proc.wait.assert_called_once_with(timeout=5)
        stream.close.assert_called_once_with()
        return result, read, sleep

    def test_finished_process_still_drains_until_selector_eof(self):
        result, read, _ = self.fake_host([b'late output', b''], [0])
        self.assertEqual(read.call_count, 2)
        self.assertEqual(result["output"], "late output")
        self.assertEqual(result["reason_code"], "complete")

    def test_selector_eof_before_process_finish_still_waits(self):
        result, read, sleep = self.fake_host([b''], [None, None, 0])
        self.assertEqual(read.call_count, 1)
        self.assertGreaterEqual(sleep.call_count, 1)
        self.assertEqual(result["output"], "")
        self.assertEqual(result["reason_code"], "complete")

    def test_selector_read_would_block_is_retried(self):
        result, read, _ = self.fake_host([BlockingIOError(), b'retried', b''], [0])
        self.assertEqual(read.call_count, 3)
        self.assertEqual(result["output"], "retried")


class SandboxContainmentTests(unittest.TestCase):
    def setUp(self):
        self.box = runtime.Sandbox("sha256:" + "a" * 64, "b" * 40, b"")
        guard = patch.object(runtime.subprocess, "Popen", side_effect=AssertionError("Docker forbidden"))
        guard.start()
        self.addCleanup(guard.stop)

    @staticmethod
    def result(rc=0, *, error=None, truncated=False):
        return {"returncode": rc, "output": "", "exception_info": error,
                "output_truncated": truncated, "reason_code": "host_timeout" if error else "complete",
                "command_completed": error is None and rc >= 0, "elapsed_seconds": 0.01}

    def test_timeout_removal_is_confirmed_before_next_task_can_start(self):
        for rc, error in ((-9, "host_timeout"), (124, None), (137, None)):
            with self.subTest(returncode=rc):
                self.box = runtime.Sandbox("sha256:" + "a" * 64, "b" * 40, b"")
                events = []
                def dispatch(argv, **kwargs):
                    self.assertEqual(argv[0], "docker")
                    if argv[1] == "exec":
                        events.append("exec_timed_out")
                        return self.result(rc, error=error)
                    self.assertEqual(argv, ["docker", "rm", "--force", self.box.name])
                    self.assertEqual(kwargs, {"seconds": 10})
                    self.assertEqual(events, ["exec_timed_out"])
                    events.append("removal_confirmed")
                    return self.result()
                with patch.object(runtime, "host", side_effect=dispatch) as host:
                    result = self.box.execute({"command": "fixture only; never dispatched"})
                    self.assertEqual(events, ["exec_timed_out", "removal_confirmed"])
                    self.assertTrue(self.box._removed)
                    events.append("next_task")
                    self.assertFalse(self.box.__exit__(None, None, None))
                    with self.assertRaises(ValueError):
                        self.box.execute({"command": "must not run"})
                    self.assertEqual(host.call_count, 2)
                self.assertEqual(events, ["exec_timed_out", "removal_confirmed", "next_task"])
                self.assertTrue(result["cleanup_succeeded"])
                self.assertEqual(result["containment_source"], "container_removed")
                self.assertFalse(result["command_completed"])
                self.assertTrue(self.box.health_fault)

    def test_cleanup_failure_or_exception_prevents_normal_return(self):
        failures = [self.result(1), self.result(error="host_timeout"),
                    self.result(truncated=True), OSError("fixture cleanup failure")]
        for failure in failures:
            with self.subTest(failure=failure):
                box = runtime.Sandbox("sha256:" + "a" * 64, "b" * 40, b"")
                with patch.object(runtime, "host", side_effect=[self.result(-9, error="host_timeout"), failure]) as host:
                    with self.assertRaisesRegex(RuntimeError, "sandbox containment failed"):
                        box.execute({"command": "fixture"})
                    self.assertEqual(host.call_count, 2)
                    self.assertEqual(host.call_args.args[0], ["docker", "rm", "--force", box.name])
                    self.assertTrue(box.health_fault)
                    self.assertFalse(box._removed)
                    self.assertFalse(box.checks[-1 if isinstance(failure, BaseException) else -2]["cleanup_succeeded"])

    def test_output_overflow_alone_does_not_remove_healthy_container(self):
        result = self.result(17, truncated=True)
        result.update(reason_code="output_limit_exceeded", output="prefix" + WARNING)
        with patch.object(runtime, "host", return_value=result) as host:
            actual = self.box.execute({"command": "fixture"})
            host.assert_called_once()
        self.assertEqual(actual["returncode"], 17)
        self.assertEqual(actual["reason_code"], "output_limit_exceeded")
        self.assertTrue(actual["command_completed"])
        self.assertFalse(self.box.health_fault)
        self.assertFalse(self.box._removed)


class CollectionFailureTests(unittest.TestCase):
    setUp = OfflineOutputTests.setUp
    def test_pipe_closes_even_when_selector_or_reaping_fails(self):
        for stage in ("selector", "kill", "wait"):
            with self.subTest(stage=stage):
                stream = Mock()
                proc = Mock(stdout=stream)
                proc.poll.return_value = None
                if stage == "kill":
                    proc.kill.side_effect = OSError("kill fixture")
                if stage == "wait":
                    proc.wait.side_effect = OSError("wait fixture")
                with patch.object(runtime.subprocess, "Popen", return_value=proc), \
                     patch.object(runtime.selectors, "DefaultSelector", side_effect=OSError("selector fixture")):
                    with self.assertRaises(OSError):
                        runtime.host(list(DOCKER_ARGV))
                stream.close.assert_called_once_with()
                proc.kill.assert_called_once_with()
                proc.wait.assert_called_once_with(timeout=5)


class AdditionalContainmentTests(unittest.TestCase):
    setUp = SandboxContainmentTests.setUp
    result = staticmethod(SandboxContainmentTests.result)
    def test_negative_client_status_with_output_is_unconfirmed_and_contained_once(self):
        for rc in (-1, -9, -15):
            for output in ("", "partial output"):
                with self.subTest(rc=rc, output=output):
                    box = runtime.Sandbox("sha256:" + "a" * 64, "b" * 40, b"")
                    reply = dict(self.result(rc), output=output)
                    with patch.object(runtime, "host", side_effect=[reply, self.result()]) as host:
                        observed = box.execute({"command": "fixture"})
                        self.assertTrue(box._contained)
                        self.assertTrue(box.health_fault)
                        self.assertEqual(observed["reason_code"], "command_execution_unconfirmed")
                        self.assertFalse(observed["command_completed"])
                        self.assertTrue(observed["cleanup_succeeded"])
                        self.assertEqual(host.call_args.args[0], ["docker", "rm", "--force", box.name])
                        with self.assertRaises(ValueError):
                            box.execute({"command": "blocked"})
                        box._contain()
                        box.__exit__(None, None, None)
                        self.assertEqual(host.call_count, 2)
                        self.assertEqual(sum(c["kind"] == "cleanup" for c in box.checks), 1)

    def test_real_selector_collection_exception_is_contained_before_reraise(self):
        original = runtime.host
        stream = Mock()
        proc = Mock(stdout=stream)
        proc.poll.return_value = None
        failure = OSError("private fixture")
        def dispatch(argv, **kwargs):
            if argv[1] == "exec":
                return original(argv, **kwargs)
            self.assertEqual(argv, ["docker", "rm", "--force", self.box.name])
            stream.close.assert_called_once_with()
            return self.result()
        with patch.object(runtime, "host", side_effect=dispatch) as host, \
             patch.object(runtime.subprocess, "Popen", return_value=proc), \
             patch.object(runtime.selectors, "DefaultSelector", side_effect=failure):
            with self.assertRaises(OSError) as caught:
                self.box.execute({"command": "fixture"})
            self.assertIs(caught.exception, failure)
            self.assertTrue(self.box._contained)
            check = self.box.checks[-1]
            self.assertEqual(check["reason_code"], "command_collection_error")
            self.assertTrue(check["cleanup_succeeded"])
            self.assertFalse(check["command_completed"])
            with self.assertRaises(ValueError):
                self.box.execute({"command": "blocked"})
            self.box.__exit__(None, None, None)
            self.assertEqual(host.call_count, 2)


class NativeLoopOutputTests(unittest.TestCase):
    setUp = OfflineOutputTests.setUp
    child = OfflineOutputTests.child

    def run_native(self, agent, _box=None, *, fault=None):
        box = REAL_SANDBOX("sha256:" + "a" * 64, "b" * 40, b"")
        agent.n_calls, agent.cost, agent.n_consecutive_format_errors = 0, 0, 0
        agent.config = SimpleNamespace(max_consecutive_format_errors=3)
        agent.messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]
        agent.add_messages = lambda *messages: agent.messages.extend(messages)
        agent.handle_uncaught_exception = lambda error: agent.add_messages(
            {"role": "exit", "content": "fixture error", "extra": {"exit_status": "RuntimeError"}})
        def step():
            agent.n_calls += 1
            agent.add_messages({"role": "assistant", "content": "offline response"})
            if agent.n_calls == 1:
                observed = box.execute({"command": "fixture verbose"})
                if fault is None:
                    self.assertTrue(observed["output_truncated"])
                    self.assertTrue(observed["command_completed"])
                    self.assertEqual(observed["returncode"], 0)
            else:
                box.execute({"command": pilot.REVIEW_COMMAND + "\n" + json.dumps(candidate())})
        agent.step = step
        with native_exceptions() as kinds, self.child(
                "import sys; sys.stdout.buffer.write(b'x'*1048576)"):
            def dispatch(argv, **kwargs):
                if argv[1] == "rm":
                    self.assertIsNotNone(fault)
                    return SandboxContainmentTests.result(1 if fault == "cleanup" else 0)
                self.assertEqual(argv[:2], ["docker", "exec"])
                if fault == "collection":
                    raise OSError("private collection failure")
                if fault is not None:
                    return dict(SandboxContainmentTests.result(-9,
                                error="host_timeout" if fault in ("timeout", "cleanup") else None),
                                output="partial client output")
                return REAL_HOST(list(DOCKER_ARGV), seconds=5)
            with patch.object(runtime, "host", side_effect=dispatch):
                value, loop = REAL_REVIEW_LOOP(agent, box, exceptions=ExceptionTypes(
                    kinds.FormatError, kinds.InterruptAgentFlow, kinds.LimitsExceeded))
        if fault is not None:
            expected = {"timeout": "host_timeout", "cleanup": "host_timeout",
                        "negative": "command_execution_unconfirmed", "collection": "command_collection_error"}[fault]
            self.assertEqual(agent.n_calls, 1)
            self.assertEqual(value, {"decision": "none", "stop_reason": "task_tool_failure",
                                     "failure_code": expected})
            self.assertEqual(box._contained, fault != "cleanup")
            if _box is not None:
                _box.health_fault, _box.health_reason_code = True, box.health_reason_code
                _box.checks.extend(box.checks)
            return value, loop
        self.assertEqual(agent.n_calls, 2)
        self.assertEqual(box.commands, 1)
        self.assertFalse(box.health_fault)
        self.assertEqual(value["stop_reason"], "candidate_submitted")
        self.assertEqual(value["submission_query_index"], 2)
        self.assertEqual(loop.status, "Submitted")
        return value, loop

    def test_verbose_host_output_then_actual_native_submission_on_query_two(self):
        self.run_native(SimpleNamespace())

    def test_contained_health_faults_are_task_local_but_cleanup_failure_is_fatal(self):
        from .test_pilot_failures import CampaignTests
        for fault in ("timeout", "negative", "collection", "cleanup"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                result = CampaignTests().campaign(Path(directory), loop_runner=
                    lambda agent, box: self.run_native(agent, box, fault=fault))
                fatal = fault == "cleanup"
                self.assertEqual(len(result["results"]), 1 if fatal else 9)
                for row in result["results"]:
                    self.assertEqual(row["failure_scope"], "campaign" if fatal else "task")
                    self.assertEqual(row["campaign_stop_required"], fatal)
                    self.assertEqual(row["failure_code"], "cleanup_failed" if fatal else
                        {"timeout": "host_timeout", "negative": "command_execution_unconfirmed",
                         "collection": "command_collection_error"}[fault])

    def test_nine_task_campaign_uses_real_loop_and_preserves_all_results(self):
        from .test_pilot_failures import CampaignTests
        with tempfile.TemporaryDirectory() as directory:
            result = CampaignTests().campaign(Path(directory), loop_runner=self.run_native)
        self.assertEqual(result["termination_reason"], "completed_all_eligible")
        self.assertEqual(len(result["results"]), 9)
        self.assertEqual(result["campaign_budget"]["logical_queries_used"], 18)
        for row in result["results"]:
            self.assertFalse(row["campaign_stop_required"])
            self.assertEqual(row["accounting"]["logical_model_queries"], 2)
            self.assertEqual(row["candidate"]["submission_query_index"], 2)


class ReviewPolicyBoundaryTests(unittest.TestCase):
    def test_actual_native_invalid_then_corrected_submission_uses_remaining_calls(self):
        from .mini_agent import ExceptionTypes
        for final, expected in ((2, 'candidate_submitted'),
                                (pilot.POLICY['max_queries_per_seed'], 'candidate_submitted'),
                                (None, 'invalid_submission')):
            box = REAL_SANDBOX("sha256:" + "a" * 64, "b" * 40, b"A")
            agent = SimpleNamespace(n_calls=0, cost=0, n_consecutive_format_errors=0,
                config=SimpleNamespace(max_consecutive_format_errors=3),
                messages=[{'role': 'system', 'content': 'system'}, {'role': 'user', 'content': 'task'}])
            agent.add_messages = lambda *messages: agent.messages.extend(messages)
            def step():
                agent.n_calls += 1
                agent.add_messages({'role': 'assistant', 'content': 'fixture'})
                value = candidate() if agent.n_calls == final else {'decision': 'candidate'}
                result = box.execute({'command': pilot.REVIEW_COMMAND + "\n" + json.dumps(value)})
                agent.add_messages({'role': 'user', 'content': result['output']})
            agent.step = step
            with native_exceptions() as kinds, patch.object(runtime, 'host') as host:
                value, loop = REAL_REVIEW_LOOP(agent, box, exceptions=ExceptionTypes(
                    kinds.FormatError, kinds.InterruptAgentFlow, kinds.LimitsExceeded))
                host.assert_not_called()
            self.assertFalse(loop.errors)
            self.assertEqual(value['stop_reason'], expected)
            self.assertEqual(agent.n_calls, final or pilot.POLICY["max_queries_per_seed"])
            self.assertEqual(box.invalid_submission_attempts, (final - 1) if final else pilot.POLICY["max_queries_per_seed"])
            self.assertEqual(sum(m['role'] == 'exit' for m in agent.messages), int(final is not None))

    def test_finalization_denies_inspection_but_not_valid_abstention(self):
        box = REAL_SANDBOX("sha256:" + "a" * 64, "b" * 40, b"A")
        box.submission_only = True
        with patch.object(runtime, 'host') as host, native_exceptions() as kinds:
            result = box.execute({'command': 'python -c "print(1)"'})
            self.assertEqual(result['reason_code'], 'submission_only_phase')
            self.assertFalse(box.health_fault)
            self.assertEqual(box.commands, 0)
            with self.assertRaises(kinds.Submitted):
                box.execute({'command': pilot.REVIEW_COMMAND +
                    '\n{"decision":"abstain","reason":"No evidence"}'})
            host.assert_not_called()

    def test_public_runners_paths_and_inline_probes_dispatch_without_spelling_denials(self):
        commands = ('pytest -q', 'python -m unittest', 'nosetests', 'tox --offline',
                    'python setup.py test', 'cat ./tests/data.py', 'cat .git/HEAD',
                    'pytest -o cache_dir=/tmp/explicit-user-cache tests/test_api.py',
                    'python -c "open(\'pkg/test_api.py\').read()"',
                    "python - <<'PY'\ndef test_example(): return 1\nprint(test_example())\nPY",
                    'mkdir -p /tmp/probe-cache && printf x > /tmp/probe-cache/result')
        for command in commands:
            box = REAL_SANDBOX("sha256:" + "a" * 64, "b" * 40, b"A")
            # A stale external attribute must not resurrect the removed policy.
            box.policy_active = True
            reply = dict(SandboxContainmentTests.result(1),
                         output=pilot.REVIEW_COMMAND + '\n' + json.dumps(candidate()) +
                                '\nAssertionError: PILOT_ASSERTION_V1\n',
                         reason_code='container_command_error')
            with self.subTest(command=command), patch.object(runtime, 'host', return_value=reply) as host:
                observed = box.execute({'command': command})
            self.assertEqual(host.call_args.args[0][-1], command)
            self.assertEqual(observed['returncode'], 1)
            self.assertFalse(observed['extra']['validation_accepted'])
            self.assertFalse(box.health_fault)
            self.assertIsNone(review.parse_candidate(observed))
            self.assertEqual(box.commands, 1)

    def test_test_permission_and_runner_masking_are_removed(self):
        from . import pilot_policy
        self.assertFalse(hasattr(pilot_policy, 'PROTECT_TESTS'))
        self.assertFalse(hasattr(pilot_policy, 'command_denial'))
        self.assertIn('TMPDIR=/tmp', runtime.CLEAN_ENV)
        self.assertIn('XDG_CACHE_HOME=/tmp/pilot-cache', runtime.CLEAN_ENV)
        self.assertIn('PYTHONDONTWRITEBYTECODE=1', runtime.CLEAN_ENV)
        self.assertIn('PYTEST_ADDOPTS=-o cache_dir=/tmp/pilot-pytest-cache', runtime.CLEAN_ENV)
        self.assertFalse(any('--cache-clear' in value for value in runtime.CLEAN_ENV))

    def test_controller_derives_phase_from_configured_policy(self):
        from . import mini_agent
        for limit, slots in ((30, 3), (20, 2), (5, 2)):
            box = REAL_SANDBOX("sha256:" + "a" * 64, "b" * 40, b"A")
            agent = SimpleNamespace(n_calls=7, messages=[])
            agent.add_messages = lambda message: agent.messages.append(message)
            observed = []
            denied_queries = []
            def query(_agent, **kwargs):
                observed.append(box.submission_only)
                if box.submission_only:
                    denied_queries.append(len(observed))
                    self.assertEqual(box.execute({'command': 'cat api.py'})['reason_code'],
                                     'submission_only_phase')
                agent.n_calls += 1
                return SimpleNamespace(errors=[], native_exit=None)
            with patch.dict(pilot.POLICY, max_queries_per_seed=limit, finalization_queries=slots), \
                    patch.object(mini_agent, 'continue_agent', side_effect=query), \
                    patch.object(runtime, 'host') as host:
                value, _ = REAL_REVIEW_LOOP(agent, box)
                host.assert_not_called()
            self.assertEqual(observed, [False] * (limit - slots) + [True] * slots)
            self.assertEqual(denied_queries, list(range(limit - slots + 1, limit + 1)))
            if (limit, slots) == (30, 3):
                self.assertEqual(denied_queries, [28, 29, 30])
            self.assertEqual(value['stop_reason'], 'task_query_budget_exhausted')
            self.assertEqual(len(agent.messages), slots)
            self.assertIn(f'inside the {limit}-query task limit', agent.messages[-1]['content'])

    def test_policy_and_investigation_modules_are_source_bound(self):
        from .test_pilot_model_options import staged_bundle
        for name in ('research/pilot_policy.py', 'research/pilot_investigation.py'):
            with self.subTest(name=name), staged_bundle() as fixture:
                self.assertIn(name, fixture.manifest['source_identity']['baseline'])
                source = fixture.root / name
                source.write_text(source.read_text() + '\n# drift\n')
                with self.assertRaisesRegex(ValueError, 'source drift'):
                    pilot.load_bundle(fixture.bundle)

    def test_terminal_counts_never_infer_failure_from_unsubmitted_output(self):
        from .pilot_policy import terminal_counts
        rows = [{'stop_reason': 'task_query_budget_exhausted', 'output': 'AssertionError'},
                {'candidate': candidate(), 'gate': {'structural_gate_passed': True}},
                {'candidate': candidate()}, {'stop_reason': 'explicit_abstention'},
                {'stop_reason': 'invalid_submission'}, {'runtime_error': 'RuntimeError'}]
        counts = terminal_counts(rows)
        self.assertEqual(sum(counts.values()), 6)
        for key in ('query_budget_exhausted', 'reproduced_candidate',
                    'submitted_candidate_not_reproduced', 'explicit_abstention',
                    'invalid_submission', 'infrastructure_failure'):
            self.assertEqual(counts[key], 1)


def load_tests(loader, tests, pattern):
    # Keep focused helper regressions visible to ordinary test_*.py discovery.
    from . import pilot_investigation_tests
    tests.addTests(loader.loadTestsFromModule(pilot_investigation_tests))
    return tests


if __name__ == "__main__":
    unittest.main()
