"""Offline stdlib tests. Dependency stubs live ONLY in a foreground subprocess.

The worker executes the real sibling Mini LitellmModel and retry utility with
small explicit LiteLLM/Pydantic/tenacity stubs. No installed packages, credentials,
SDK calls, real sleeps, network, containers, or benchmark execution are needed.
"""

from __future__ import annotations

import copy
import fcntl
import importlib.util
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack
from email.utils import formatdate
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


quota = _load("_baseline_quota_offline_test", HERE / "quota.py")


def _block_sockets():
    stack = ExitStack()
    active = types.SimpleNamespace(value=True)

    def audit(event, arguments):
        if active.value and event.startswith("socket."):
            raise AssertionError("Offline tests forbid sockets")

    # Also catch C-level calls and socket constructors imported before patches.
    # Audit hooks cannot be removed, so deactivate this hook on scope exit.
    sys.addaudithook(audit)
    stack.callback(setattr, active, "value", False)
    for name in (
        "socket", "socketpair", "create_connection", "fromfd", "fromshare", "getaddrinfo",
        "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo",
    ):
        if hasattr(socket, name):
            stack.enter_context(mock.patch.object(socket, name, side_effect=AssertionError("Offline tests forbid sockets")))
    return stack


def setUpModule():
    global _network_guard
    _network_guard = _block_sockets()


def tearDownModule():
    _network_guard.close()


class FakeClock:
    def __init__(self, now=1_700_000_000.0):
        self.now = now
        self.elapsed = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        if seconds <= 0:
            raise AssertionError("Waits must be positive")
        self.sleeps.append(float(seconds))
        self.now += float(seconds)
        self.elapsed += float(seconds)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".test-adapter-", dir=HERE)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "quota.jsonl"
        self.clock = FakeClock()

    def gate(self, **kwargs):
        options = dict(scope="public-project", window="explicit-window", clock=self.clock, sleep=self.clock.sleep, monotonic=self.clock.monotonic)
        options.update(kwargs)
        return quota.RequestGate(self.path, **options)

    def rows(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def test_env_defaults_are_lazy_and_only_read_contract(self):
        class ContractOnly(dict):
            def get(self, name, default=None):
                if name not in {
                    "MINI_QUOTA_LEDGER", "MINI_QUOTA_SCOPE", "MINI_QUOTA_WINDOW",
                    "MINI_REQUEST_ALLOWANCE", "MINI_MIN_INTERVAL_SECONDS",
                }:
                    raise AssertionError("Unexpected environment read")
                return super().get(name, default)
        env = ContractOnly(MINI_QUOTA_LEDGER=str(self.path), MINI_QUOTA_SCOPE="public", MINI_QUOTA_WINDOW="manual")
        gate = quota.RequestGate.from_env(env)
        self.assertEqual((gate.allowance, gate.min_interval_seconds), (450, 4.0))
        self.assertFalse(self.path.exists())
        for name in tuple(env):
            with self.subTest(missing=name), self.assertRaises(quota.QuotaConfigError):
                quota.RequestGate.from_env({key: value for key, value in env.items() if key != name})

    def test_invalid_policy_values(self):
        cases = [
            {"allowance": value} for value in (-1, 451, "1.5", "nan", "inf", True, 2.0, "9" * 5000)
        ] + [
            {"min_interval_seconds": value} for value in (0, -1, 3.99, "nan", "inf", "-inf", True)
        ] + [{"scope": ""}, {"window": "\n"}, {"scope": "x\x00y"}]
        for options in cases:
            with self.subTest(options=str(options)[:80]), self.assertRaises(quota.QuotaConfigError):
                self.gate(**options)
        with self.assertRaises(quota.QuotaConfigError):
            quota.RequestGate("relative.jsonl", scope="s", window="w")

    def test_zero_allowance_and_cap_persist_without_refunds(self):
        gate = self.gate(allowance=0)
        with self.assertRaises(quota.QuotaExceeded):
            gate.reserve()
        self.assertEqual(len(self.rows()), 1)
        self.path.unlink()  # Test setup only: production never resets a ledger.
        self.assertEqual(self.gate(allowance=2).reserve(), 1)
        self.assertEqual(self.gate(allowance=2).reserve(), 2)
        original = self.path.read_bytes()
        with self.assertRaises(quota.QuotaExceeded):
            self.gate(allowance=2).reserve()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.clock.sleeps, [4.0])

    def test_allowance_defaults_to_450_and_never_rolls_over(self):
        self.assertEqual(self.gate().allowance, 450)
        self.gate(allowance=1).reserve()
        self.clock.now += 3 * 86400
        with self.assertRaises(quota.QuotaExceeded):
            self.gate(allowance=1).reserve()
        with self.assertRaises(quota.LedgerMismatchError):
            self.gate(allowance=1, window="another-day").reserve()

    def test_scope_window_allowance_interval_consistency(self):
        self.gate(allowance=3).reserve()
        before = self.path.read_bytes()
        for changed in ({"scope": "other"}, {"window": "other"}, {"allowance": 2}, {"min_interval_seconds": 5}):
            options = {"allowance": 3, **changed}
            with self.subTest(changed=changed), self.assertRaises(quota.LedgerMismatchError):
                self.gate(**options).reserve()
            self.assertEqual(self.path.read_bytes(), before)

    def test_reservations_are_fsynced_before_return(self):
        real_fsync = quota.os.fsync
        persisted = []

        def fsync(descriptor):
            real_fsync(descriptor)
            if stat.S_ISREG(os.fstat(descriptor).st_mode):
                persisted.append(self.rows()[-1]["event"])

        with mock.patch.object(quota.os, "fsync", side_effect=fsync):
            self.assertEqual(self.gate().reserve(), 1)
        self.assertEqual(persisted, ["metadata", "reservation"])

    def test_fsync_failure_is_fatal_and_never_refunds(self):
        self.gate(allowance=2).reserve()
        with mock.patch.object(quota.os, "fsync", side_effect=OSError("synthetic")):
            with self.assertRaises(quota.QuotaError):
                self.gate(allowance=2).reserve()
        with self.assertRaises(quota.QuotaExceeded):
            self.gate(allowance=2).reserve()

    def test_corruption_and_torn_lines_fail_closed(self):
        self.gate().reserve()
        valid = self.path.read_text()
        corruptions = [
            "", valid[:-1], valid + "\n", valid + "not-json\n", valid + "null\n",
            valid + '{}\n', valid + '{"event":[],"timestamp":1700000000}\n',
            valid + '{"event":"response","timestamp":NaN,"reservation":1}\n',
            valid + '{"event":"response","timestamp":Infinity,"reservation":1}\n',
            valid + '{"event":"response","timestamp":1700000000,"reservation":true}\n',
            valid + '{"event":"response","event":"error","timestamp":1700000000,"reservation":1}\n',
            valid + '{"event":"error","timestamp":1700000000,"reservation":1,"error_type":"private detail"}\n',
            valid + '{"event":"response","timestamp":1700000000,"reservation":99}\n',
            valid + '{"event":"reservation","timestamp":1700000000,"reservation":2}\n',
            valid + '{"event":"unknown","timestamp":1700000000}\n',
            valid + '{"event":"response","timestamp":1699999999,"reservation":1}\n',
            valid + '{"event":"cooldown","timestamp":1700000000,"until":1}\n',
            valid + '{"event":"response","timestamp":1700000000,"reservation":1,"prompt":"forbidden"}\n',
            '[]\n', '{"event":"metadata"}\n',
        ]
        for content in corruptions:
            with self.subTest(content=content[-100:]):
                self.path.write_text(content)
                with self.assertRaises(quota.LedgerCorruptionError):
                    self.gate().reserve()
                self.assertEqual(self.path.read_text(), content)

    def test_private_file_and_refusal_of_unsafe_files(self):
        self.gate().reserve()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.path.chmod(0o644)
        with self.assertRaises(quota.QuotaError):
            self.gate().reserve()
        self.path.chmod(0o600)
        target = self.path.with_name("target")
        self.path.rename(target)
        self.path.symlink_to(target)
        with self.assertRaises(quota.QuotaError):
            self.gate().reserve()
        self.path.unlink()
        os.link(target, self.path)
        with self.assertRaises(quota.QuotaError):
            self.gate().reserve()

    def test_existing_empty_file_cannot_silently_initialize(self):
        self.path.touch(mode=0o600)
        with self.assertRaises(quota.LedgerCorruptionError):
            self.gate().reserve()

    def test_invalid_wall_clock_fails_closed(self):
        self.gate().reserve()
        before = self.path.read_bytes()
        for value in (float("nan"), float("inf"), True):
            self.clock.now = value
            with self.subTest(value=value), self.assertRaises(quota.ClockError):
                self.gate().reserve()
            self.assertEqual(self.path.read_bytes(), before)

    def test_backward_wall_clock_recovers_without_rewinding_monotonic(self):
        gate = self.gate()
        gate.reserve()
        self.clock.now -= 2
        self.assertEqual(self.clock.monotonic(), 0.0)
        self.assertEqual(gate.reserve(), 2)
        self.assertEqual(self.clock.monotonic(), 6.0)
        self.assertEqual(self.clock.sleeps, [1, 1, 4])
        self.assertEqual([event['event'] for event in gate.clock_events], ['clock_recovered'])
        self.assertEqual([row['reservation'] for row in self.rows() if row['event'] == 'reservation'], [1, 2])

    def test_pacing_rechecks_clock_and_holds_flock_while_waiting(self):
        self.gate().reserve()

        def sleep(seconds):
            descriptor = os.open(self.path, os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(descriptor)
            self.clock.sleep(seconds)

        self.gate(sleep=sleep).reserve()
        self.assertEqual(self.clock.sleeps, [4])
        self.clock.now += 8
        self.gate().reserve()
        self.assertEqual(self.clock.sleeps, [4])

    def test_nonadvancing_clock_does_not_spin(self):
        self.gate().reserve()
        with self.assertRaises(quota.ClockError):
            self.gate(sleep=lambda seconds: None).reserve()

    def test_replaced_ledger_is_detected_after_wait(self):
        self.gate().reserve()

        def replace_during_sleep(seconds):
            replacement = self.path.with_name("replacement")
            replacement.write_bytes(self.path.read_bytes())
            replacement.chmod(0o600)
            replacement.replace(self.path)
            self.clock.sleep(seconds)

        with self.assertRaises(quota.QuotaError):
            self.gate(sleep=replace_during_sleep).reserve()

    def test_shared_cooldown_never_shortens_and_events_are_append_only(self):
        gate = self.gate()
        first = gate.reserve()
        initial = self.path.read_bytes()
        second = gate.reserve()
        gate.record_error(first, "RateLimitError", retry_after_seconds=80)
        gate.record_error(second, "Timeout", retry_after_seconds=10)
        self.assertEqual(self.gate().reserve(), 3)
        self.assertEqual(self.clock.sleeps, [4, 80])
        self.assertTrue(self.path.read_bytes().startswith(initial))
        self.assertEqual([row["event"] for row in self.rows()], [
            "metadata", "reservation", "reservation", "error", "cooldown", "error", "cooldown", "reservation",
        ])

    def test_outcomes_only_accept_pending_reservations_and_public_types(self):
        gate = self.gate()
        reservation = gate.reserve()
        for name in ("private provider text", "ArbitrarySecretClass", []):
            with self.subTest(name=name), self.assertRaises(quota.QuotaConfigError):
                gate.record_error(reservation, name)
        for delay in (-1, "inf", "nan"):
            with self.subTest(delay=delay), self.assertRaises(quota.QuotaConfigError):
                gate.record_error(reservation, "Timeout", retry_after_seconds=delay)
        gate.record_response(reservation)
        with self.assertRaises(quota.QuotaError):
            gate.record_response(reservation)
        with self.assertRaises(quota.QuotaError):
            gate.record_error(100, "OtherError")

    def test_separate_process_observes_count_pacing_and_cooldown(self):
        gate = self.gate(allowance=2)
        gate.record_error(gate.reserve(), "RateLimitError", retry_after_seconds=25)
        code = """
import json, sys
sys.dont_write_bytecode = True
sys.addaudithook(lambda event, args: (_ for _ in ()).throw(AssertionError('No sockets')) if event.startswith('socket.') else None)
sys.path.insert(0, sys.argv[1])
from quota import RequestGate
now = [1700000000.0]
elapsed = [0.0]
waits = []
def sleep(seconds):
    waits.append(seconds)
    now[0] += seconds
    elapsed[0] += seconds
gate = RequestGate(sys.argv[2], scope='public-project', window='explicit-window', allowance=2, clock=lambda: now[0], sleep=sleep, monotonic=lambda: elapsed[0])
print(json.dumps({'reservation': gate.reserve(), 'waits': waits}))
"""
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", code, str(HERE), str(self.path)],
            cwd=HERE, env={}, capture_output=True, text=True, timeout=30, check=True,
        )
        self.assertEqual(json.loads(result.stdout), {"reservation": 2, "waits": [25]})
        self.clock.now += 25
        with self.assertRaises(quota.QuotaExceeded):
            self.gate(allowance=2).reserve()

    def test_socket_guard_is_active(self):
        with self.assertRaises(AssertionError):
            socket.socket()
        with self.assertRaises(AssertionError):
            socket.SocketType()  # Bypasses the patched Python constructor, not the audit guard.
        with self.assertRaises(AssertionError):
            socket.getaddrinfo("offline.invalid", 443)


class AdapterIsolationTests(unittest.TestCase):
    def test_native_adapter_in_foreground_isolated_worker(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--adapter-worker"],
            cwd=HERE, env={}, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK", result.stderr)


def _install_dependency_stubs():
    """Synchronous, explicit contracts; these never enter the parent interpreter."""
    native = HERE.parents[2] / "mini-swe-agent" / "src" / "minisweagent" / "models"
    if not native.is_dir():
        # Portable bootstrapped checkouts may have Mini installed, not a sibling clone.
        spec = importlib.util.find_spec("minisweagent")
        if spec is None or not spec.submodule_search_locations:
            raise RuntimeError("Offline adapter tests need sibling or locally installed Mini source")
        native = Path(next(iter(spec.submodule_search_locations))) / "models"

    def module(name, **attributes):
        result = types.ModuleType(name)
        result.__dict__.update(attributes)
        sys.modules[name] = result
        return result

    class BaseModel:
        def __init__(self, **kwargs):
            for name in self.__annotations__:
                setattr(self, name, copy.deepcopy(kwargs.get(name, getattr(type(self), name, None))))

        def model_dump(self, **kwargs):
            return dict(self.__dict__)

    module("pydantic", BaseModel=BaseModel)

    class ProviderError(Exception):
        def __init__(self, message="temporary", headers=None):
            super().__init__(message)
            self.message = message
            self.response = types.SimpleNamespace(headers=headers or {})

    exceptions = module("litellm.exceptions")
    for name in (
        "RateLimitError", "ServiceUnavailableError", "InternalServerError", "APIConnectionError",
        "AuthenticationError", "PermissionDeniedError", "UnsupportedParamsError", "BadRequestError", "NotFoundError",
    ):
        setattr(exceptions, name, type(name, (ProviderError,), {}))
    exceptions.Timeout = type("Timeout", (exceptions.APIConnectionError,), {})
    exceptions.ContextWindowExceededError = type("ContextWindowExceededError", (exceptions.BadRequestError,), {})
    litellm = module(
        "litellm", exceptions=exceptions, completion=mock.Mock(),
        cost_calculator=types.SimpleNamespace(completion_cost=mock.Mock(return_value=0.25)),
        utils=types.SimpleNamespace(register_model=mock.Mock()),
    )

    class Outcome:
        def __init__(self, error):
            self.error = error
            self.failed = error is not None

        def exception(self):
            return self.error

    class Attempt:
        def __init__(self, state):
            self.state = state

        def __enter__(self):
            return self

        def __exit__(self, kind, error, traceback):
            self.state.outcome = Outcome(error)
            return error is not None

    class Retrying:
        calls = []

        def __init__(self, *, stop, retry, wait, sleep=None, **kwargs):
            self.stop, self.retry, self.wait, self.sleep = stop, retry, wait, sleep
            self.calls.append(self)

        def __iter__(self):
            state = types.SimpleNamespace(attempt_number=1, outcome=None)
            while True:
                yield Attempt(state)
                if not state.outcome.failed:
                    return
                if not self.retry(state) or self.stop(state):
                    raise state.outcome.exception()
                if self.sleep is None:
                    raise AssertionError("Unexpected Mini outer retry/sleep")
                self.sleep(self.wait(state))
                state.attempt_number += 1

    class WaitFixed:
        def __init__(self, seconds):
            self.seconds = seconds

        def __call__(self, state):
            return self.seconds

    module(
        "tenacity", Retrying=Retrying, wait_fixed=WaitFixed,
        stop_after_attempt=lambda count: lambda state: state.attempt_number >= count,
        retry_if_exception=lambda predicate: lambda state: predicate(state.outcome.exception()),
        retry_if_not_exception_type=lambda kinds: lambda state: not isinstance(state.outcome.exception(), kinds),
        wait_exponential=lambda **kwargs: lambda state: 4,
        before_sleep_log=lambda *args: lambda state: None,
    )

    class FormatError(Exception):
        def __init__(self):
            self.messages = [{"role": "user", "content": "bad format", "extra": {}}]

    stats = types.SimpleNamespace(values=[])
    stats.add = stats.values.append
    module("minisweagent", __path__=[])
    module("minisweagent.exceptions", FormatError=FormatError)
    module("minisweagent.models", __path__=[], GLOBAL_MODEL_STATS=stats)
    module("minisweagent.models.utils", __path__=[])

    def parse_actions(calls, **kwargs):
        if calls == ["invalid"]:
            raise FormatError()
        return [{"command": "true", "tool_call_id": "offline-call"}] if calls else []

    module(
        "minisweagent.models.utils.actions_toolcall", BASH_TOOL={"type": "function", "function": {"name": "bash"}},
        parse_toolcall_actions=parse_actions, format_toolcall_observation_messages=lambda **kwargs: [],
    )
    module("minisweagent.models.utils.anthropic_utils", _reorder_anthropic_thinking_blocks=lambda messages: messages)
    module("minisweagent.models.utils.cache_control", set_cache_control=lambda messages, **kwargs: messages)
    module("minisweagent.models.utils.openai_multimodal", expand_multimodal_content=lambda value, **kwargs: value)
    _load("minisweagent.models.utils.retry", native / "utils" / "retry.py")
    base = _load("minisweagent.models.litellm_model", native / "litellm_model.py")
    sys.path.insert(0, str(HERE))
    adapter = _load("free_tier_model", HERE / "free_tier_model.py")
    return adapter, litellm, base, stats, FormatError, Retrying


def _run_adapter_worker():
    with _block_sockets():
        adapter, provider, base, stats, FormatError, Retrying = _install_dependency_stubs()
        q = sys.modules["quota"]

        class Response:
            def __init__(self, calls=None):
                self.calls = [] if calls is None else calls
                self.choices = [types.SimpleNamespace(
                    message=types.SimpleNamespace(tool_calls=self.calls, model_dump=lambda: {
                        "role": "assistant", "content": "offline response", "tool_calls": self.calls,
                    }), finish_reason="tool_calls",
                )]

            def model_dump(self, **kwargs):
                return {"choices": [{"message": self.choices[0].message.model_dump()}], "usage": {"total_tokens": 2}}

        class AdapterTests(unittest.TestCase):
            def setUp(self):
                temporary = tempfile.TemporaryDirectory(prefix=".test-adapter-worker-", dir=HERE)
                self.addCleanup(temporary.cleanup)
                self.path = Path(temporary.name) / "quota.jsonl"
                self.clock = FakeClock()
                env = {
                    "MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1", "MINI_QUOTA_LEDGER": str(self.path),
                    "MINI_QUOTA_SCOPE": "public-project", "MINI_QUOTA_WINDOW": "explicit-window",
                }
                patch = mock.patch.dict(os.environ, env, clear=True)
                patch.start()
                self.addCleanup(patch.stop)
                self.gate = q.RequestGate.from_env(clock=self.clock, sleep=self.clock.sleep, monotonic=self.clock.monotonic)
                patch = mock.patch.object(adapter.RequestGate, "from_env", return_value=self.gate)
                patch.start()
                self.addCleanup(patch.stop)
                patch = mock.patch.object(adapter, "time", types.SimpleNamespace(time=self.clock, sleep=self.clock.sleep))
                patch.start()
                self.addCleanup(patch.stop)
                provider.completion.reset_mock(side_effect=True, return_value=True)
                provider.completion.return_value = Response()
                provider.cost_calculator.completion_cost.reset_mock(side_effect=True, return_value=True)
                provider.cost_calculator.completion_cost.return_value = 0.25
                stats.values.clear()
                Retrying.calls.clear()
                self.config = json.loads((HERE / "profile.json").read_text())["model"]

            def model(self, **changes):
                config = {key: copy.deepcopy(self.config[key]) for key in ("model_name", "model_kwargs", "cost_tracking")}
                config.update(changes)
                return adapter.FreeTierModel(**config)

            def rows(self):
                return [json.loads(line) for line in self.path.read_text().splitlines()]

            def test_native_methods_are_inherited_not_reimplemented(self):
                for name in (
                    "__init__", "query", "_prepare_messages_for_api", "_parse_actions", "format_message",
                    "format_observation_messages", "get_template_vars", "serialize",
                ):
                    with self.subTest(method=name):
                        self.assertIs(getattr(adapter.FreeTierModel, name), getattr(base.LitellmModel, name))

            def test_fixed_default_waits_only_for_retryable_provider_types(self):
                names = ("RateLimitError", "ServiceUnavailableError", "InternalServerError", "APIConnectionError", "Timeout")
                provider.completion.side_effect = [getattr(provider.exceptions, name)() for name in names] + [Response()]
                self.model().query([{"role": "user", "content": "offline"}])
                self.assertEqual(provider.completion.call_count, 6)
                self.assertEqual(self.clock.sleeps, [10] * 5)
                self.assertEqual([row["error_type"] for row in self.rows() if row["event"] == "error"], list(names))
                self.assertEqual(len([row for row in self.rows() if row["event"] == "reservation"]), 6)

            def test_default_attempt_ceiling_is_30_without_outer_retries(self):
                provider.completion.side_effect = provider.exceptions.RateLimitError()
                with self.assertRaises(provider.exceptions.RateLimitError):
                    self.model().query([])
                self.assertEqual(provider.completion.call_count, 30)
                self.assertEqual(self.clock.sleeps, [10] * 29)
                self.assertEqual(len(Retrying.calls), 2)  # One native loop, one adapter loop.
                self.assertEqual(len([row for row in self.rows() if row["event"] == "reservation"]), 30)

            def test_env_attempts_and_fixed_wait_are_configurable(self):
                os.environ["MINI_MAX_ATTEMPTS"] = "2"
                os.environ["MINI_RETRY_WAIT_SECONDS"] = "13"
                provider.completion.side_effect = provider.exceptions.Timeout()
                with self.assertRaises(provider.exceptions.Timeout):
                    self.model().query([])
                self.assertEqual(provider.completion.call_count, 2)
                self.assertEqual(self.clock.sleeps, [13])

            def test_short_retry_wait_still_obeys_four_second_pacing(self):
                os.environ["MINI_RETRY_WAIT_SECONDS"] = "1"
                provider.completion.side_effect = [provider.exceptions.Timeout(), Response()]
                self.model().query([])
                self.assertEqual(self.clock.sleeps, [1, 3])
                starts = [row["timestamp"] for row in self.rows() if row["event"] == "reservation"]
                self.assertEqual(starts[1] - starts[0], 4)

            def test_real_local_cap_stops_a_provider_retry_sequence(self):
                self.gate.allowance = 2  # Policy is set before this new ledger is initialized.
                provider.completion.side_effect = provider.exceptions.RateLimitError()
                with self.assertRaises(q.QuotaExceeded):
                    self.model().query([])
                self.assertEqual(provider.completion.call_count, 2)
                self.assertEqual([row["reservation"] for row in self.rows() if row["event"] == "reservation"], [1, 2])

            def test_retry_policy_rejects_nonfinite_zero_and_excessive_values(self):
                for key, values in {
                    "MINI_MAX_ATTEMPTS": ("0", "31", "-1", "1.5", "nan", "inf"),
                    "MINI_RETRY_WAIT_SECONDS": ("0", "-1", "nan", "inf", "-inf", "bad"),
                }.items():
                    for value in values:
                        with self.subTest(key=key, value=value), mock.patch.dict(os.environ, {key: value}):
                            with self.assertRaises(q.QuotaConfigError):
                                self.model().query([])
                provider.completion.assert_not_called()
                self.assertFalse(self.path.exists())
                self.assertEqual(self.clock.sleeps, [])

            def test_numeric_short_and_date_retry_after(self):
                for header, expected in (("35", 35), ("2", 10), ("date", 40)):
                    self.clock.now += 4
                    self.clock.sleeps.clear()
                    value = formatdate(self.clock.now + 40, usegmt=True) if header == "date" else header
                    provider.completion.side_effect = [provider.exceptions.RateLimitError(headers={"Retry-After": value}), Response()]
                    self.model().query([])
                    self.assertEqual(self.clock.sleeps, [expected])
                    self.assertIn("cooldown", [row["event"] for row in self.rows()])

            def test_retry_after_header_is_case_insensitive_and_supports_exception_headers(self):
                error = provider.exceptions.RateLimitError(headers={"rEtRy-AfTeR": "27"})
                self.assertEqual(adapter._retry_after_seconds(error), 27)
                error.response = None
                error.headers = {"retry-after": "29"}
                self.assertEqual(adapter._retry_after_seconds(error), 29)

            def test_invalid_or_expired_retry_after_uses_fixed_wait(self):
                for value in ("bad header", "nan", "inf", "-1", "Tue, 14 Nov 2023 00:00:00 GMT"):
                    self.clock.now += 4
                    self.clock.sleeps.clear()
                    provider.completion.side_effect = [provider.exceptions.Timeout(headers={"retry-after": value}), Response()]
                    self.model().query([])
                    self.assertEqual(self.clock.sleeps, [10])

            def test_retry_after_is_shared_even_when_local_attempts_exhausted(self):
                os.environ["MINI_MAX_ATTEMPTS"] = "1"
                provider.completion.side_effect = provider.exceptions.RateLimitError(headers={"retry-after": "60"})
                with self.assertRaises(provider.exceptions.RateLimitError):
                    self.model().query([])
                self.assertEqual(self.clock.sleeps, [])
                other = q.RequestGate(self.path, scope="public-project", window="explicit-window", clock=self.clock, sleep=self.clock.sleep, monotonic=self.clock.monotonic)
                self.assertEqual(other.reserve(), 2)
                self.assertEqual(self.clock.sleeps, [60])

            def test_daily_quota_markers_stop_immediately_without_logging_contents(self):
                for marker in ("PerDay", "per day", "DAILY", "requests_per_day"):
                    self.clock.now += 4
                    self.clock.sleeps.clear()
                    error = provider.exceptions.RateLimitError("PRIVATE_PROVIDER_DETAIL quota " + marker)
                    provider.completion.reset_mock()
                    provider.completion.side_effect = error
                    with self.assertRaises(provider.exceptions.RateLimitError):
                        self.model().query([{"role": "user", "content": "PRIVATE_PROMPT"}])
                    self.assertEqual(provider.completion.call_count, 1)
                    self.assertEqual(self.clock.sleeps, [])
                text = self.path.read_text()
                self.assertNotIn("PRIVATE_PROVIDER_DETAIL", text)
                self.assertNotIn("PRIVATE_PROMPT", text)

            def test_auth_badparams_context_and_unknown_errors_are_not_retried(self):
                names = (
                    "AuthenticationError", "PermissionDeniedError", "UnsupportedParamsError",
                    "BadRequestError", "ContextWindowExceededError", "NotFoundError",
                )
                errors = [getattr(provider.exceptions, name)() for name in names] + [ValueError("offline")]
                for error in errors:
                    self.clock.now += 4
                    self.clock.sleeps.clear()
                    provider.completion.reset_mock()
                    provider.completion.side_effect = error
                    with self.subTest(kind=type(error).__name__), self.assertRaises(type(error)):
                        self.model().query([])
                    self.assertEqual(provider.completion.call_count, 1)
                    self.assertEqual(self.clock.sleeps, [])

            def test_outer_layer_guard_fails_without_dispatch_or_sleep(self):
                for value in (None, "2", "0"):
                    if value is None:
                        os.environ.pop("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", None)
                    else:
                        os.environ["MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT"] = value
                    with self.subTest(value=value), self.assertRaises(q.QuotaConfigError):
                        self.model().query([])
                provider.completion.assert_not_called()
                self.assertFalse(self.path.exists())
                self.assertEqual(self.clock.sleeps, [])

            def test_sdk_retry_and_fallback_guards_do_not_mutate_kwargs(self):
                for changes in (
                    {"num_retries": 1}, {"num_retries": False}, {"num_retries": "0"},
                    {"fallbacks": ["another-model"]}, {"context_window_fallbacks": []},
                    {"default_fallbacks": ["other"]}, {"model_list": ["other"]}, {"max_retries": 1},
                    {"num_retries": 0, "retry_policy": {"RateLimitErrorRetries": 1}},
                    {"num_retries": 0, "retry_strategy": "exponential_backoff_retry"},
                    {"num_retries": 0, "retry_on_status_codes": [429, 503]},
                ):
                    original = {**self.config["model_kwargs"], **changes}
                    untouched = copy.deepcopy(original)
                    for layer in ("configured", "per_call"):
                        with self.subTest(layer=layer, changes=changes), self.assertRaises(q.QuotaConfigError):
                            if layer == "configured":
                                self.model(model_kwargs=original).query([])
                            else:
                                self.model().query([], **changes)
                        self.assertEqual(original, untouched)
                with self.assertRaises(q.QuotaConfigError):
                    self.model(model_kwargs={"timeout": 300}).query([])
                with self.assertRaises(q.QuotaConfigError):
                    self.model().query([], num_retries=1)
                with self.assertRaises(q.QuotaConfigError):
                    self.model().query([], fallbacks=["other"])
                provider.completion.assert_not_called()
                self.assertFalse(self.path.exists())

            def test_quota_failures_are_never_retried(self):
                for kind in (q.QuotaExceeded, q.LedgerCorruptionError, q.LedgerMismatchError, q.ClockError):
                    with mock.patch.object(self.gate, "reserve", side_effect=kind("safe")):
                        with self.subTest(kind=kind.__name__), self.assertRaises(kind):
                            self.model().query([])
                provider.completion.assert_not_called()
                self.assertEqual(self.clock.sleeps, [])

            def test_quota_failure_during_error_recording_does_not_retry_provider(self):
                provider.completion.side_effect = provider.exceptions.RateLimitError()
                with mock.patch.object(self.gate, "record_error", side_effect=q.LedgerCorruptionError("safe")):
                    with self.assertRaises(q.LedgerCorruptionError):
                        self.model().query([])
                self.assertEqual(provider.completion.call_count, 1)
                self.assertEqual(self.clock.sleeps, [])

            def test_provider_sees_only_native_read_only_merged_kwargs(self):
                model = self.model()
                configured = dict(model.config.model_kwargs)
                configured["native_passthrough"] = "unchanged"
                model.config.model_kwargs = types.MappingProxyType(configured)
                messages = [{"role": "user", "content": "offline", "extra": {"local": True}}]
                original = copy.deepcopy(messages)
                model.query(messages, timeout=321)
                arguments = provider.completion.call_args.kwargs
                self.assertEqual(arguments, {
                    "model": self.config["model_name"], "messages": [{"role": "user", "content": "offline"}],
                    "tools": [sys.modules["minisweagent.models.utils.actions_toolcall"].BASH_TOOL],
                    **configured, "timeout": 321,
                })
                self.assertEqual(dict(model.config.model_kwargs), configured)
                self.assertEqual(messages, original)
                self.assertEqual(model.serialize()["info"]["config"]["model_type"], "free_tier_model.FreeTierModel")

            def test_sdk_dispatch_occurs_only_after_reservation_fsync(self):
                real_fsync = q.os.fsync
                with mock.patch.object(q.os, "fsync", wraps=real_fsync) as fsync:
                    def completion(**kwargs):
                        self.assertEqual(self.rows()[-1]["event"], "reservation")
                        self.assertGreaterEqual(fsync.call_count, 3)  # Header, directory, reservation.
                        return Response()
                    provider.completion.side_effect = completion
                    self.model().query([])
                self.assertEqual(self.rows()[-1]["event"], "response")

            def test_positive_cost_native_response_and_stats_are_preserved(self):
                provider.cost_calculator.completion_cost.return_value = 0.125
                provider.completion.return_value = Response(["offline-tool"])
                message = self.model().query([])
                extra = message["extra"]
                self.assertEqual((extra["cost"], extra["cost_known"], extra["cost_usd"]), (0.125, True, 0.125))
                self.assertEqual(stats.values, [0.125])
                self.assertEqual(extra["response"], provider.completion.return_value.model_dump())
                self.assertEqual(extra["actions"], [{"command": "true", "tool_call_id": "offline-call"}])
                self.assertIsInstance(extra["timestamp"], float)

            def test_unknown_cost_is_numeric_zero_but_not_exported_as_free(self):
                for value in (None, 0, -1, float("nan"), float("inf")):
                    self.clock.now += 4
                    calculator = provider.cost_calculator.completion_cost
                    calculator.side_effect = ValueError("unknown price") if value is None else None
                    calculator.return_value = value
                    extra = self.model().query([])["extra"]
                    self.assertEqual(extra["cost"], 0.0)
                    self.assertIs(extra["cost_known"], False)
                    self.assertIsNone(extra["cost_usd"])
                    self.assertEqual(stats.values[-1], 0.0)

            def test_strict_parent_cost_policy_is_not_silently_relaxed(self):
                provider.cost_calculator.completion_cost.side_effect = ValueError("offline unknown price")
                with mock.patch.object(base.logger, "critical"):
                    with self.assertRaises(RuntimeError):
                        self.model(cost_tracking="default").query([])

            def test_format_error_still_persists_native_response_and_cost_metadata(self):
                provider.completion.return_value = Response(["invalid"])
                provider.cost_calculator.completion_cost.side_effect = ValueError("unknown price")
                with self.assertRaises(FormatError) as caught:
                    self.model().query([])
                self.assertEqual(caught.exception.messages[0]["role"], "user")
                extra = caught.exception.messages[0]["extra"]
                self.assertEqual(extra["response"], provider.completion.return_value.model_dump())
                self.assertEqual(extra["cost"], 0)
                self.assertIs(extra["cost_known"], False)
                self.assertIsNone(extra["cost_usd"])

            def test_adapter_does_not_read_or_modify_provider_credentials(self):
                class GuardedEnvironment(dict):
                    def get(self, key, default=None):
                        if key == "GEMINI_API_KEY":
                            raise AssertionError("Adapter must not read provider credentials")
                        return super().get(key, default)

                    def __getitem__(self, key):
                        if key == "GEMINI_API_KEY":
                            raise AssertionError("Adapter must not read provider credentials")
                        return super().__getitem__(key)
                # The worker was launched with env={}, so this copies no real credentials.
                environment = GuardedEnvironment(os.environ)
                environment["GEMINI_API_KEY"] = "offline-canary"
                with mock.patch.object(os, "environ", environment):
                    self.model().query([])
                self.assertEqual(dict.__getitem__(environment, "GEMINI_API_KEY"), "offline-canary")
                self.assertNotIn("offline-canary", self.path.read_text())

        result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(AdapterTests))
        return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    if "--adapter-worker" in sys.argv:
        raise SystemExit(_run_adapter_worker())
    unittest.main()
