"""Offline pilot regressions with isolated fake provider/native imports."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import builtins
import sys
from types import ModuleType, SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from . import pilot, pilot_review as review, pilot_runtime as runtime
from .common import ResearchError, digest
from . import pilot_tests as helpers
from .pilot_tests import candidate


class PilotPolicyTests(unittest.TestCase):
    def test_public_preparation_and_benign_methods_are_allowed(self):
        scripts = [
            "import requests\nrequest = requests.Request('GET', 'https://offline.invalid')\nvalue = request.prepare().url\n",
            "from requests import Request as R\nvalue = R('GET', 'https://offline.invalid').prepare().url\n",
            "import re\nvalue = re.compile('a').pattern.replace('a', 'b')\n",
            "class Item: pass\nitem = Item()\nsetattr(item, 'value', 3)\nvalue = item.value\n",
        ]
        for script in scripts:
            script += "assert value, 'PILOT_ASSERTION_V1'\n"
            with self.subTest(script=script):
                self.assertEqual(review.validate_script(script), script)

    def test_qualified_and_import_aliased_unsafe_calls_are_rejected(self):
        calls = [("requests", method) for method in
                 ("get", "post", "put", "patch", "delete", "head", "options", "request")]
        calls += [("os", method) for method in ("system", "replace", "execv", "execve", "spawnv", "spawn")]
        for module, method in calls:
            for prefix, call in ((f"import {module} as alias", f"alias.{method}"),
                                 (f"from {module} import {method} as alias", "alias")):
                script = f"{prefix}\nvalue = {call}('x')\nassert value, 'PILOT_ASSERTION_V1'\n"
                with self.subTest(script=script), self.assertRaises(ValueError):
                    review.validate_script(script)

    def test_submission_only_notices_are_inserted_before_final_slots(self):
        helper = helpers.CorrectionTests()
        limit = pilot.POLICY["max_queries_per_seed"]
        inspection = limit - pilot.POLICY["finalization_queries"]
        for final_at in (1, inspection, *range(inspection + 1, limit + 1)):
            agent, _ = helper.run_loop(final_at, initial_calls=7)
            reminders = [i for i, message in enumerate(agent.messages)
                         if message['role'] == 'user' and 'Review finalization:' in message['content']]
            self.assertEqual(len(reminders), max(0, final_at - inspection))
            if reminders:
                index = reminders[0]
                self.assertEqual(sum(m['role'] == 'assistant' for m in agent.messages[:index]), inspection)
                self.assertEqual(agent.messages[index + 1]['role'], 'assistant')
                self.assertIn('pilot-submit-review', agent.messages[index]['content'])
                self.assertIn('explicitly abstain', agent.messages[index]['content'])

    def test_sanitizer_never_serializes_exception_text_traceback_or_arbitrary_name(self):
        sentinel = 'PRIVATE_KEY_PROMPT_RESPONSE Traceback (most recent call last):'
        for kind, label in ((RuntimeError, 'RuntimeError'),
                            (type('PRIVATE_CLASS', (Exception,), {}), 'OtherError')):
            try:
                raise kind(sentinel)
            except Exception as error:
                self.assertIn(sentinel, str(error))
                self.assertIsNotNone(error.__traceback__)
                agent = SimpleNamespace(add_messages=Mock())
                review.record_sanitized_exception(agent, error)
            message = agent.add_messages.call_args.args[0]
            self.assertEqual(message, {'role': 'exit', 'content': label, 'extra': {
                'exit_status': label, 'submission': '', 'exception_redacted': True}})
            self.assertNotIn(sentinel, json.dumps(message))
            self.assertNotIn('PRIVATE_CLASS', json.dumps(message))

    def test_runtime_agent_override_uses_sanitizer_not_native_traceback_handler(self):
        with fake_adapter() as (adapter, quota, _provider, _native):
            class DefaultAgent:
                def add_messages(self, *messages):
                    self.messages = list(messages)
                def handle_uncaught_exception(self, error):
                    raise AssertionError('unsafe native handler must not run')
            package = SimpleNamespace(__file__=str(pilot.MINI / '__init__.py'), __version__='2.4.6')
            default = ModuleType('minisweagent.agents.default')
            default.DefaultAgent = DefaultAgent
            dotenv = ModuleType('dotenv')
            dotenv.load_dotenv = Mock()
            original_import = builtins.__import__
            def import_fake(name, *args, **kwargs):
                return package if name == 'minisweagent' else original_import(name, *args, **kwargs)
            gate = SimpleNamespace(_locked=lambda: helpers.nullcontext())
            with patch.dict(sys.modules, {'dotenv': dotenv, 'minisweagent.agents.default': default}), \
                 patch.object(review, '_LOADED', None), patch.dict(os.environ, {}, clear=True), \
                 patch.object(sys, 'path', list(sys.path)), \
                 patch.object(runtime, 'quota_gate', return_value=gate), \
                 patch.object(review, 'runtime_path', return_value=Path('/offline/mini-config')), \
                 patch.object(review, 'trusted_import', side_effect=lambda name, path: quota if name == 'quota' else adapter), \
                 patch.object(quota.RequestGate, 'from_env', return_value=gate), \
                 patch.object(builtins, '__import__', side_effect=import_fake):
                sys.modules.pop('minisweagent')
                Agent, Model = review.runtime_imports(Path('/offline'))
                agent = Agent()
                agent.handle_uncaught_exception(RuntimeError('PRIVATE_PROVIDER Traceback secret'))
            self.assertTrue(issubclass(Agent, DefaultAgent))
            self.assertIs(Model, adapter.FreeTierModel)
            self.assertEqual(agent.messages[0]['content'], 'RuntimeError')
            self.assertTrue(agent.messages[0]['extra']['exception_redacted'])
            self.assertNotIn('PRIVATE_PROVIDER', json.dumps(agent.messages))

    def test_replay_prepares_readonly_external_cwd_and_preserves_assertion_failure(self):
        box = runtime.Sandbox('sha256:' + 'a' * 64, 'a' * 40, b'patch')
        script = candidate()['script']
        checksum = digest(script.encode())
        failure = dict(returncode=1, output='AssertionError: PILOT_ASSERTION_V1', exception_info=None,
                       reason_code='container_command_error', command_completed=True,
                       output_truncated=False, elapsed_seconds=0)
        with patch.object(box, 'fixed', side_effect=['', checksum, '', checksum]) as fixed, \
             patch.object(box, 'execute', return_value=failure) as execute:
            result = box.replay(script)
        self.assertEqual(fixed.call_args_list[0].args[1], script.encode())
        self.assertIn('chmod 444 /tmp/pilot-repro.py', fixed.call_args_list[0].args[0][-1])
        self.assertEqual(fixed.call_args_list[2].args[0],
                         ['/bin/sh', '-c', 'mkdir /tmp/pilot-replay && chmod 555 /tmp/pilot-replay'])
        execute.assert_called_once_with({'command': 'PYTHONPATH=/testbed python -B /tmp/pilot-repro.py'},
                                        cwd='/tmp/pilot-replay')
        self.assertTrue(result['script_unchanged'])
        self.assertEqual(result['returncode'], 1)
        self.assertEqual(result['output'], failure['output'])

    def test_replay_preparation_is_root_and_execution_is_unprivileged(self):
        box = runtime.Sandbox('sha256:' + 'a' * 64, 'a' * 40, b'patch')
        script = candidate()['script']
        checksum = digest(script.encode())
        def host(argv, **kwargs):
            output = checksum if 'sha256sum' in argv else ''
            return dict(returncode=0, output=output, exception_info=None, elapsed_seconds=0,
                        reason_code='complete', command_completed=True, output_truncated=False)
        with patch.object(runtime, 'host', side_effect=host) as dispatch:
            box.replay(script)
        prep = dispatch.call_args_list[2].args[0]
        self.assertEqual(prep[:4], ['docker', 'exec', '-i', box.name])
        self.assertNotIn('--user', prep)  # Controller setup uses the root container default.
        execution = dispatch.call_args_list[3].args[0]
        self.assertEqual(execution[execution.index('--user') + 1], '65534:65534')
        self.assertEqual(execution[execution.index('--workdir') + 1], '/tmp/pilot-replay')

    def test_execute_accepts_only_fixed_controller_working_directories(self):
        box = runtime.Sandbox('sha256:' + 'a' * 64, 'a' * 40, b'patch')
        with patch.object(runtime, 'host', return_value=dict(
                returncode=0, output='', exception_info=None, elapsed_seconds=0,
                reason_code='complete', command_completed=True, output_truncated=False)) as host:
            for cwd in ('', '/testbed', '/tmp/pilot-replay'):
                box.execute({'command': 'true'}, cwd=cwd)
                argv = host.call_args.args[0]
                self.assertEqual(argv[argv.index('--workdir') + 1], cwd or '/testbed')
            host.reset_mock()
            for cwd in ('/', '/tmp', '/testbed/../tmp', '/tmp/pilot-replay/child', None):
                with self.subTest(cwd=cwd), self.assertRaises(ResearchError):
                    box.execute({'command': 'true'}, cwd=cwd)
            host.assert_not_called()
        self.assertIn('no aggregate active/wall cap', pilot.POLICY['sandbox_lifetime'])


@contextmanager
def fake_adapter():
    """Load the actual adapter, real tenacity and ledger with only SDK/native fakes."""
    def module(name, **values):
        result = ModuleType(name)
        result.__dict__.update(values)
        return result

    provider = module('litellm', completion=Mock())
    names = ('RateLimitError', 'ServiceUnavailableError', 'AuthenticationError')
    provider.exceptions = SimpleNamespace(**{n: type(n, (Exception,), {}) for n in names})

    class NativeModel:
        abort_exceptions = []
        def __init__(self):
            self.config = SimpleNamespace(model_kwargs={'num_retries': 0})
        def query(self, messages, **kwargs):
            return self._query(messages, **kwargs)
        def _query(self, messages, **kwargs):
            return provider.completion(messages=messages, **kwargs)

    base = pilot.BASE
    spec = importlib.util.spec_from_file_location('_pilot_dispatch_quota', base / 'quota.py')
    quota = importlib.util.module_from_spec(spec)
    modules = {'litellm': provider, 'minisweagent': module('minisweagent', __path__=[]),
               'minisweagent.models': module('minisweagent.models', __path__=[]),
               'minisweagent.models.litellm_model': module('minisweagent.models.litellm_model', LitellmModel=NativeModel),
               '_pilot_dispatch_quota': quota, 'quota': quota}
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(quota)
        spec = importlib.util.spec_from_file_location('_pilot_dispatch_adapter', base / 'free_tier_model.py')
        adapter = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'_pilot_dispatch_adapter': adapter}):
            spec.loader.exec_module(adapter)
            yield adapter, quota, provider, NativeModel


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.context = fake_adapter()
        self.adapter, self.quota, self.provider, self.native = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'ledger.jsonl'
        self.now, self.elapsed, self.sleeps = 1700000000.0, 0.0, []
        self.gate = self.quota.RequestGate(self.path, scope='offline', window='fixed',
                                          clock=lambda: self.now, sleep=self.sleep,
                                          monotonic=lambda: self.elapsed)
        for context in (patch.dict(os.environ, {'MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT': '1',
                        'MINI_MAX_ATTEMPTS': '3', 'MINI_RETRY_WAIT_SECONDS': '10'}, clear=True),
                        patch.object(self.adapter.RequestGate, 'from_env', return_value=self.gate),
                        patch.object(self.adapter, 'time', SimpleNamespace(time=lambda: self.now, sleep=self.sleep))):
            context.start()
            self.addCleanup(context.stop)
        self.model = self.adapter.FreeTierModel()
        test = self
        class DurableEvents(list):
            def append(self, event):
                matches = [row for row in test.rows() if row['event'] == event['event']
                           and row.get('reservation') == event['reservation']]
                test.assertEqual(len(matches), 1, 'telemetry must follow durable ledger event')
                super().append(event)
        self.model._pilot_dispatch_events = DurableEvents()
        self.model._pilot_clock_events = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        self.elapsed += seconds

    def rows(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def assert_events(self, expected):
        self.assertEqual(self.model._pilot_dispatch_events, expected)
        durable = [r for r in self.rows() if r['event'] in ('reservation', 'error', 'response')]
        for event, row in zip(expected, durable):
            keys = set(event) - {'query_index', 'attempt_number', 'retry_after_seconds'}
            self.assertEqual({k: row[k] for k in keys}, {k: event[k] for k in keys})
        self.assertEqual(len(durable), len(expected))
        text = self.path.read_text() + json.dumps(expected)
        for secret in ('PRIVATE_PROVIDER', 'PRIVATE_PROMPT', 'PRIVATE_RESPONSE', 'Traceback'):
            self.assertNotIn(secret, text)

    def event(self, reservation, attempt, event, **extra):
        return dict(query_index=1, reservation=reservation, attempt_number=attempt, event=event, **extra)

    def test_one_503_then_success_records_exact_reservation_linked_events(self):
        error = self.provider.exceptions.ServiceUnavailableError('PRIVATE_PROVIDER Traceback')
        error.response = SimpleNamespace(headers={'Retry-After': '12'})
        response = {'content': 'PRIVATE_RESPONSE'}
        self.provider.completion.side_effect = [error, response]
        self.assertIs(self.model.query([{'content': 'PRIVATE_PROMPT'}]), response)
        self.assertEqual(self.provider.completion.call_count, 2)
        self.assertEqual(self.sleeps, [12])
        self.assertIs(self.adapter.FreeTierModel.query, self.native.query)
        self.assert_events([self.event(1, 1, 'reservation'), self.event(1, 1, 'error',
            error_type='ServiceUnavailableError', retry_after_seconds=12.0),
            self.event(2, 2, 'reservation'), self.event(2, 2, 'response')])

    def test_503_then_response_rollback_recovers_once_with_attempt_identity(self):
        error = self.provider.exceptions.ServiceUnavailableError('PRIVATE_PROVIDER Traceback')
        error.response = SimpleNamespace(headers={'Retry-After': '12'})
        response = {'content': 'PRIVATE_RESPONSE'}
        def completion(**_):
            if self.provider.completion.call_count == 1:
                raise error
            self.now -= 2  # Real outcome reconciliation, not a mocked ClockError.
            return response
        self.provider.completion.side_effect = completion
        self.assertIs(self.model.query([{'content': 'PRIVATE_PROMPT'}]), response)
        self.assertEqual(self.provider.completion.call_count, 2)
        self.assertEqual(self.sleeps, [12, 1, 1])
        self.assert_events([self.event(1, 1, 'reservation'), self.event(1, 1, 'error',
            error_type='ServiceUnavailableError', retry_after_seconds=12.0),
            self.event(2, 2, 'reservation'), self.event(2, 2, 'response')])
        self.assertEqual(self.model._pilot_clock_events, [{
            'event': 'clock_recovered', 'operation': 'outcome', 'reason_code': 'clock_caught_up',
            'wall_delta_seconds': -2.0, 'monotonic_wait_seconds': 2.0,
            'recovery_timeout_seconds': 30.0, 'query_index': 1, 'attempt_number': 2,
            'reservation': 2}])
        self.assertNotIn('PRIVATE', json.dumps(self.model._pilot_clock_events))

    def test_pre_reservation_clock_error_has_no_reservation_or_sdk_dispatch(self):
        self.now = float('nan')
        with self.assertRaises(self.quota.ClockError):
            self.model.query([{'content': 'PRIVATE_PROMPT'}])
        self.provider.completion.assert_not_called()
        self.assertEqual(self.model._pilot_dispatch_events, [])
        self.assertEqual([r['event'] for r in self.rows()], ['metadata'])
        event, = self.model._pilot_clock_events
        self.assertEqual((event['event'], event['operation'], event['reason_code']),
                         ('clock_error', 'reservation', 'invalid_wall_clock'))
        self.assertEqual((event['query_index'], event['attempt_number']), (1, 1))
        self.assertNotIn('reservation', event)
        self.assertEqual(self.sleeps, [])

    def test_outcome_clock_failure_consumes_pending_reservation_without_sdk_retry(self):
        for outcome in ('response', 'error'):
            with self.subTest(outcome=outcome):
                self.now = 1700000000.0 + 100 * self.provider.completion.call_count
                def completion(**_):
                    self.now = float('nan')
                    if outcome == 'error':
                        raise self.provider.exceptions.ServiceUnavailableError('PRIVATE_PROVIDER')
                    return {'content': 'PRIVATE_RESPONSE'}
                self.provider.completion.side_effect = completion
                calls = self.provider.completion.call_count
                with self.assertRaises(self.quota.ClockError):
                    self.model.query([{'content': 'PRIVATE_PROMPT'}])
                number = calls + 1
                self.assertEqual(self.provider.completion.call_count, number)
                self.assertEqual([r['event'] for r in self.rows()],
                                 ['metadata'] + ['reservation'] * number)
                with self.gate._locked() as (_, state):
                    self.assertEqual(state.count, number)
                    self.assertEqual(state.pending, set(range(1, number + 1)))
                self.assertEqual(self.model._pilot_dispatch_events[-1],
                                 dict(query_index=number, reservation=number,
                                      attempt_number=1, event='reservation'))
                event = self.model._pilot_clock_events[-1]
                self.assertEqual((event['query_index'], event['attempt_number'], event['reservation']),
                                 (number, 1, number))
                self.assertEqual((event['event'], event['operation']), ('clock_error', 'outcome'))
        self.assertEqual(self.sleeps, [])
        self.assertNotIn('PRIVATE', self.path.read_text() + json.dumps(self.model._pilot_clock_events))

    def test_clock_opt_in_accepts_legacy_fake_gate_without_clock_events(self):
        gate = SimpleNamespace(reserve=Mock(return_value=7), record_response=Mock())
        response = object()
        self.provider.completion.return_value = response
        # Use a plain list because this fake has no durable ledger.
        self.model._pilot_dispatch_events = []
        with patch.object(self.adapter.RequestGate, 'from_env', return_value=gate):
            self.assertIs(self.model.query([]), response)
        gate.record_response.assert_called_once_with(7)
        self.assertEqual(self.model._pilot_clock_events, [])
        self.assertEqual(self.model._pilot_dispatch_events,
                         [self.event(7, 1, 'reservation'), self.event(7, 1, 'response')])

    def test_fatal_and_daily_errors_never_retry(self):
        for name, text in (('AuthenticationError', 'PRIVATE_PROVIDER'),
                           ('RateLimitError', 'PRIVATE_PROVIDER daily quota')):
            with self.subTest(name=name):
                self.provider.completion.reset_mock()
                self.provider.completion.side_effect = getattr(self.provider.exceptions, name)(text)
                self.sleeps.clear()
                with self.assertRaises(getattr(self.provider.exceptions, name)):
                    self.model.query([])
                self.assertEqual(self.provider.completion.call_count, 1)
                self.assertEqual(self.sleeps, [])
                self.now += 4
        self.assertEqual([e['event'] for e in self.model._pilot_dispatch_events],
                         ['reservation', 'error', 'reservation', 'error'])
        self.assertEqual([e['query_index'] for e in self.model._pilot_dispatch_events], [1, 1, 2, 2])
        self.assertNotIn('PRIVATE_PROVIDER', json.dumps(self.model._pilot_dispatch_events) + self.path.read_text())

    def test_cap_does_not_fabricate_reservation_or_dispatch(self):
        self.gate.allowance = 1
        self.provider.completion.side_effect = self.provider.exceptions.ServiceUnavailableError('PRIVATE_PROVIDER')
        with self.assertRaises(self.quota.QuotaExceeded):
            self.model.query([])
        self.assertEqual(self.provider.completion.call_count, 1)
        self.assert_events([self.event(1, 1, 'reservation'), self.event(1, 1, 'error',
                            error_type='ServiceUnavailableError', retry_after_seconds=0.0)])

    def test_no_telemetry_opt_in_preserves_baseline_state_and_response(self):
        model = self.adapter.FreeTierModel()
        before = set(vars(model))
        response = object()
        self.provider.completion.return_value = response
        self.assertIs(model.query([]), response)
        self.assertEqual(set(vars(model)), before)
        self.assertFalse(hasattr(model, '_pilot_dispatch_events'))
        self.assertFalse(hasattr(model, '_pilot_query_index'))
        self.assertFalse(hasattr(model, '_pilot_clock_events'))
        self.assertEqual([r['event'] for r in self.rows()], ['metadata', 'reservation', 'response'])

    def test_failed_durable_reservation_never_fabricates_telemetry(self):
        with patch.object(self.gate, 'reserve', side_effect=self.quota.QuotaError('safe')):
            with self.assertRaises(self.quota.QuotaError):
                self.model.query([])
        self.assertEqual(self.model._pilot_dispatch_events, [])
        self.provider.completion.assert_not_called()
        self.assertEqual(self.sleeps, [])

    def test_failed_durable_outcome_never_fabricates_telemetry(self):
        for method, provider_error in (('record_response', None), ('record_error', RuntimeError('PRIVATE_PROVIDER'))):
            model = self.adapter.FreeTierModel()
            model._pilot_dispatch_events = []
            self.provider.completion.side_effect = provider_error
            with patch.object(self.gate, method, side_effect=self.quota.QuotaError('safe')):
                with self.assertRaises(self.quota.QuotaError):
                    model.query([])
            self.assertEqual([e['event'] for e in model._pilot_dispatch_events], ['reservation'])
            self.now += 4


if __name__ == '__main__':
    unittest.main()
