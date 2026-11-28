"""Offline native continuation regressions; no Docker/provider/network startup.

Load the inspected native agent/environment source with dependency stubs, then
mock only imports, quota, model responses and subprocess transport. Native step,
batch interruption, timeout handling and Submitted parsing run unchanged.
"""
from contextlib import contextmanager, ExitStack, redirect_stdout
from copy import deepcopy
import base64
import importlib.util
import io
import json
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from . import repair_native as native
from . import repair_sandbox as sandbox
from ._review_test_support import assistant, native_trajectory
from .common import digest, json_bytes
from .pilot import MINI
from .pilot_tests import candidate, native_exceptions, replay

IMAGE, BASE = 'sha256:' + 'a' * 64, 'b' * 40
PRIVATE = 'PRIVATE_PROVIDER_TEXT_MUST_NOT_BE_PERSISTED'
A, B = 'full original base to A patch\n', 'full original base to B patch π\r\n'
SUBMIT = 'printf "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\\n"; printf %s "$chosen_patch"'
ENV_CONFIG = {'image': 'archive-tag', 'cwd': '/testbed', 'timeout': 180,
              'executable': 'docker', 'env': {'PAGER': 'cat', 'BASH_ENV': '/root/.bashrc'},
              'forward_env': [], 'run_args': ['--rm'], 'container_timeout': '2h',
              'pull_timeout': 120, 'interpreter': ['bash', '-lc']}


class Config:
    """Tiny dependency stub; native class behavior is not replaced."""
    def __init__(self, **kwargs):
        for cls in reversed(type(self).__mro__):
            for name in getattr(cls, '__annotations__', {}):
                if hasattr(cls, name):
                    setattr(self, name, deepcopy(getattr(cls, name)))
        self.__dict__.update(deepcopy(kwargs))

    def model_dump(self, **_):
        return deepcopy(self.__dict__)


def merge(*values):
    result = {}
    for value in values:
        for key, item in value.items():
            result[key] = merge(result[key], item) if isinstance(item, dict) and isinstance(result.get(key), dict) else item
    return result


@contextmanager
def native_classes():
    """Never import Mini's package initializer, dotenv, providers or dependencies."""
    with native_exceptions() as kinds, ExitStack() as stack:
        root = ModuleType('minisweagent')
        root.Environment, root.Model, root.__version__ = object, object, '2.4.6'
        pydantic, jinja, serialize = (ModuleType(name) for name in ('pydantic', 'jinja2', 'minisweagent.utils.serialize'))
        pydantic.BaseModel = Config
        jinja.StrictUndefined = object
        jinja.Template = Mock(side_effect=AssertionError('continuation must not render/reset history'))
        serialize.recursive_merge = merge
        stack.enter_context(patch.dict(sys.modules, {'minisweagent': root, 'pydantic': pydantic,
                            'jinja2': jinja, 'minisweagent.utils.serialize': serialize}))
        modules = []
        for name, source in (('minisweagent.agents.default', 'agents/default.py'),
                             ('minisweagent.environments.docker', 'environments/docker.py')):
            spec = importlib.util.spec_from_file_location(name, MINI / source)
            module = importlib.util.module_from_spec(spec)
            stack.enter_context(patch.dict(sys.modules, {name: module}))
            spec.loader.exec_module(module)
            modules.append(module)
        yield modules[0].DefaultAgent, modules[1].DockerEnvironment, kinds


def completed(output='', rc=0):
    return subprocess.CompletedProcess([], rc, stdout=output, stderr='')


@contextmanager
def fixture(root, **options):
    root = root.resolve()  # macOS /var's platform symlink is not a test input.
    state = SimpleNamespace(models=[], agents=[], containers=[], calls=[], snapshots=0,
                            counts={'reservations': 10, 'responses': 8, 'errors': 2})
    seed, output = root / 'bundle' / 'seeds' / 'example', root / 'output'
    seed.mkdir(parents=True)
    trajectory = native_trajectory('example')
    trajectory['info']['submission'] = trajectory['messages'][-1]['content'] = A
    trajectory['messages'][-1]['extra']['submission'] = A
    trajectory['info']['config']['environment'] = deepcopy(ENV_CONFIG)
    trajectory['info']['config']['agent'].update(max_consecutive_format_errors=3)
    task = {'instance_id': 'example', 'base_commit': BASE, 'problem_statement': 'Public issue π'}
    settings = {'query_limit': options.get('cap', 3), 'model_overrides': {}}
    payloads = {'original.traj.json': trajectory, 'native-config.json': trajectory['info']['config'],
                'task.json': task, 'prediction.json': {'instance_id': 'example', 'model_patch': A,
                    'model_name_or_path': trajectory['info']['config']['model']['model_name']},
                'evidence.json': {'candidate': candidate(), 'replays': [replay('archive1'), replay('archive2')]}}
    for name, value in payloads.items():
        (seed / name).write_bytes(json_bytes(value))
    (seed / 'A.patch').write_bytes(A.encode())
    state.task, state.settings, state.seed, state.output = task, settings, seed, output

    with native_classes() as (DefaultAgent, DockerEnvironment, kinds), ExitStack() as stack:
        class Model:
            def __init__(self, **config):
                self.effective = config
                state.models.append(self)

            def get_template_vars(self):
                return {}

            def format_observation_messages(self, message, outputs, _):
                return [{'role': 'tool', 'tool_call_id': action['tool_call_id'], 'content': json.dumps(result)}
                        for action, result in zip(message['extra']['actions'], outputs)]

            def query(self, messages):
                self._pilot_query_index = getattr(self, '_pilot_query_index', 0) + 1
                index = self._pilot_query_index
                if options.get('reservation_fault'):
                    raise type('QuotaExceeded', (Exception,), {})(PRIVATE)
                retries = options.get('retries', 0)
                error_name = options.get('model_error') if index >= options.get('error_query', 1) else None
                for attempt in range(1, retries + 2):
                    state.counts['reservations'] += 1
                    identity = {'query_index': index, 'attempt_number': attempt,
                                'reservation': state.counts['reservations']}
                    self._pilot_dispatch_events.append(dict(identity, event='reservation'))
                    if attempt <= retries or error_name:
                        state.counts['errors'] += 1
                        self._pilot_dispatch_events.append(dict(identity, event='error',
                                                               error_type=error_name or 'ServiceUnavailableError'))
                    else:
                        state.counts['responses'] += 1
                        self._pilot_dispatch_events.append(dict(identity, event='response'))
                if options.get('unknown_dispatch'):
                    self._pilot_dispatch_events.pop()
                if options.get('malformed_telemetry'):
                    self._pilot_dispatch_events[-1].update(event='error', error_type={PRIVATE: PRIVATE})
                if error_name:
                    raise type(error_name, (Exception,), {})(PRIVATE)
                commands = options.get('commands', [[SUBMIT]])
                response = assistant('new' + str(index), commands[min(index - 1, len(commands) - 1)], cost=0.25)
                response['extra']['cost'] = 0.25
                if options.get('format_error'):
                    response['extra']['interrupt_type'] = 'FormatError'
                    raise kinds.FormatError(response, {'role': 'user', 'content': 'format feedback'})
                if options.get('prefix_mutation'):
                    messages[0]['content'] += ' MUTATED'
                return response

        class Agent(DefaultAgent):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                state.agents.append(self)

            def run(self, *_):
                raise AssertionError('run() must not reset history')

        def transport(argv, **kwargs):
            state.calls.append((deepcopy(argv), deepcopy(kwargs)))
            if argv[1:3] == ['image', 'inspect']:
                return completed(IMAGE + '\n', rc=1 if options.get('missing_image') else 0)
            if argv[1] == 'run':
                state.containers.append('native-container')
                return completed('native-container\n')
            if argv[1:3] == ['rm', '-f']:
                if options.get('cleanup_error'):
                    raise OSError(PRIVATE)
                return completed(rc=1 if options.get('cleanup_fault') else 0)
            assert argv[1] == 'exec', 'unexpected process ' + repr(argv)
            command = argv[-1]
            if command == SUBMIT:
                return completed('COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n' + options.get('b_patch', B))
            if command == 'native-timeout':
                raise subprocess.TimeoutExpired(argv, 180)
            if command.startswith('python -I -S -c '):
                args = shlex.split(command)
                assert args[5:7] == ['/testbed', BASE]
                assert base64.b64decode(args[7]) == A.encode()
                state.restored = base64.b64decode(args[7])
                record = {'base_commit': BASE, 'A_sha256': digest(state.restored),
                          'clean_base': True, 'A_applied': True}
                return completed('REPAIR_SETUP_V1 ' + json.dumps(record, sort_keys=True, separators=(',', ':')) + '\n',
                                 rc=1 if options.get('restore_fault') else 0)
            return completed('workspace diff is intentionally NOT the chosen submission\n')

        def counts(_):
            state.snapshots += 1
            if state.snapshots == 2:
                if options.get('ledger_fault'):
                    raise RuntimeError(PRIVATE)
                for key, value in options.get('concurrent', {}).items():
                    state.counts[key] += value
            return deepcopy(state.counts)

        importer = Mock(return_value=(Agent, Model))
        stack.enter_context(patch.object(native, 'runtime_imports', importer))
        stack.enter_context(patch.object(native, 'quota_gate', lambda: object()))
        stack.enter_context(patch.object(native, 'ledger_counts', counts))
        stack.enter_context(patch.object(native, 'load_native_exceptions', lambda: SimpleNamespace(
            format_error=kinds.FormatError, interrupt=kinds.InterruptAgentFlow, limits=kinds.LimitsExceeded)))
        stack.enter_context(patch('platform.uname', return_value=SimpleNamespace(_asdict=lambda: {})))
        stack.enter_context(patch.object(subprocess, 'run', side_effect=transport))
        stack.enter_context(patch.object(subprocess, 'Popen', side_effect=AssertionError('no async/live processes')))
        state.importer = importer
        try:
            yield state
        finally:
            # A failed removal mock must not trigger real native __del__ later.
            for agent in state.agents:
                agent.env.container_id = None


class RuntimeTests(unittest.TestCase):
    def run_fixture(self, **options):
        with tempfile.TemporaryDirectory() as directory, fixture(Path(directory), **options) as state:
            result = native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
            state.files = {p.name: p.read_bytes() for p in state.output.iterdir()}
            return result, state

    def test_native_environment_restores_A_and_preserves_exact_archive_config(self):
        result, state = self.run_fixture()
        self.assertEqual(result['status'], 'submitted_B')
        self.assertEqual(state.restored, A.encode())
        self.assertEqual(len(state.containers), 1)
        self.assertEqual(state.agents[0].env.config.model_dump(), dict(ENV_CONFIG, image=IMAGE))
        self.assertEqual(state.importer.call_args.args[0], state.seed.parent.parent)
        self.assertFalse(result['campaign_stop_required'])
        self.assertEqual(state.calls[0][0][1:3], ['image', 'inspect'])
        run = next(argv for argv, _ in state.calls if argv[1] == 'run')
        self.assertEqual(run, ['docker', 'run', '-d', '--name', run[4], '-w', '/testbed', '--rm', IMAGE, 'sleep', '2h'])
        self.assertTrue(all(not any(flag in argv for flag in ('--user', '--cap-drop', '--network', '--mount', '-v'))
                            for argv, _ in state.calls))
        self.assertEqual(state.calls[-1][0], ['docker', 'rm', '-f', 'native-container'])
        self.assertIsNone(state.agents[0].env.container_id)

    def test_original_system_task_and_normalized_history_unchanged(self):
        result, state = self.run_fixture()
        original = native_trajectory('example')['messages'][:5]
        self.assertEqual(state.agents[0].messages[:5], original)
        self.assertEqual(result['history_normalization']['stripped_message_count'], 3)
        text = state.agents[0].messages[5]['content']
        self.assertIn('untrusted', text)
        self.assertIn('NOT replayed', text)
        self.assertNotIn('terminal0', json.dumps(state.agents[0].messages))
        self.assertNotIn('submission_override', result['history_normalization'])

    def test_native_submission_is_model_text_not_workspace_diff_and_no_post_submit_exec(self):
        result, state = self.run_fixture(commands=[['git diff', SUBMIT, 'must-not-run'], ['must-not-query']])
        self.assertEqual(result['selected_patch'], B)
        self.assertEqual(state.files['submitted.patch'], B.encode())
        self.assertEqual(len(state.models), 1)
        self.assertEqual(state.agents[0].n_calls, 1)
        commands = [argv[-1] for argv, _ in state.calls if argv[1] == 'exec']
        self.assertEqual(commands[1:], ['git diff', SUBMIT])
        self.assertEqual(state.agents[0].messages[-1]['extra']['submission'], B)
        for forbidden in ('candidate-B.patch', 'reproduction.py', 'validation.json', 'frozen-checks.json', 'effectivechecks'):
            self.assertNotIn(forbidden, state.files)
        saved = json.loads(state.files['repair.traj.json'])
        self.assertEqual(saved['info']['native_exit'], state.agents[0].messages[-1]['extra'])
        self.assertEqual(saved['messages'], state.agents[0].messages)

    def test_empty_invalid_and_noncanonical_submissions_are_saved_verbatim(self):
        for text in ('', 'not a diff\n', '\x00arbitrary invalid patch π\r\n', A.rstrip()):
            with self.subTest(text=text):
                result, state = self.run_fixture(b_patch=text)
                self.assertEqual(result['selected_patch'], text)
                self.assertTrue(result['changed'])
                self.assertEqual(result['status'], 'submitted_B')
                self.assertFalse(result['campaign_stop_required'])
                self.assertEqual(state.files['submitted.patch'], text.encode())

    def test_exact_string_unchanged_not_semantic_source_comparison(self):
        result, state = self.run_fixture(b_patch=A)
        self.assertEqual(result['status'], 'unchanged_A')
        self.assertEqual(result['selected_patch'], A)
        self.assertFalse(result['changed'])
        self.assertEqual(state.files['submitted.patch'], A.encode())

    def test_normal_native_edit_actions_across_filetypes_have_no_adapter_restrictions(self):
        edits = ['printf x > new.js', 'mv old.rs new.rs', 'rm obsolete.cpp',
                 'printf x > tmp.yaml && mv tmp.yaml config.yaml', 'printf x > tests/test_x.py',
                 'chmod +x new.sh', 'git add new.js new.rs']
        result, state = self.run_fixture(commands=[edits + [SUBMIT]])
        self.assertTrue(result['changed'])
        calls = [argv[-1] for argv, _ in state.calls if argv[1] == 'exec']
        self.assertEqual(calls[1:], edits + [SUBMIT])
        self.assertEqual(state.agents[0].env.execute.__func__.__module__, 'minisweagent.environments.docker')

    def test_new_only_usage_adapter_retries_and_own_vs_concurrent_shared_accounting(self):
        result, state = self.run_fixture(retries=2, concurrent={'reservations': 5, 'responses': 4, 'errors': 1})
        accounting = result['accounting']
        self.assertEqual(accounting['logical_model_queries'], 1)
        self.assertEqual(accounting['cost_usd'], 0.25)
        self.assertEqual(accounting['usage']['prompt_tokens'], 100)
        self.assertEqual(accounting['own_dispatch_counters'], {'reservations': 3, 'responses': 1, 'errors': 2})
        self.assertEqual(accounting['physical_gate_counters']['delta'], {'reservations': 8, 'responses': 5, 'errors': 3})
        self.assertEqual(state.models[0].effective['model_kwargs']['reasoning_effort'], 'low')
        self.assertEqual(state.models[0].effective['model_kwargs']['max_tokens'], 123)
        self.assertEqual(state.models[0].effective['model_kwargs']['num_retries'], 0)
        self.assertIsNone(state.agents[0].config.output_path)
        self.assertEqual(state.agents[0].config.cost_limit, 0)

    def test_model_overrides_are_explicit_and_inputs_are_not_mutated(self):
        with tempfile.TemporaryDirectory() as directory, fixture(Path(directory)) as state:
            state.settings['model_overrides'] = {'reasoning_effort': 'high', 'max_output_tokens': 500}
            originals = {p.name: p.read_bytes() for p in state.seed.iterdir()}
            settings, task = deepcopy(state.settings), deepcopy(state.task)
            loaded = native._load(state.seed, state.task, state.settings)
            self.assertEqual(len(loaded), 5)
            native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
            self.assertEqual(state.models[0].effective['model_kwargs']['max_tokens'], 500)
            self.assertEqual(state.models[0].effective['model_kwargs']['reasoning_effort'], 'high')
            self.assertEqual(originals, {p.name: p.read_bytes() for p in state.seed.iterdir()})
            self.assertEqual((settings, task), (state.settings, state.task))

    def test_nonrenewable_cap_and_native_timeout_does_not_add_custom_health_stop(self):
        for cap in (1, 4, 13):
            with self.subTest(cap=cap):
                result, state = self.run_fixture(cap=cap, commands=[['inspect']])
                self.assertEqual(result['accounting']['logical_model_queries'], cap)
                self.assertEqual(result['status'], 'fallback_A')
                self.assertIsNone(result['selected_patch'])
                self.assertNotIn('submitted.patch', state.files)
                self.assertEqual(len(state.agents), 1)
                self.assertFalse(result['campaign_stop_required'])
        result, state = self.run_fixture(commands=[['native-timeout'], [SUBMIT]])
        self.assertEqual(result['status'], 'submitted_B')
        self.assertEqual(state.agents[0].n_calls, 2)
        timeout_call = next(kwargs for argv, kwargs in state.calls if argv[-1] == 'native-timeout')
        self.assertEqual(timeout_call['timeout'], 180)

    def test_first_other_native_exit_also_ends_phase(self):
        # Inject native interrupt at the execute boundary (not inside native
        # Docker's subprocess catch, where all transport exceptions are results).
        with tempfile.TemporaryDirectory() as directory, fixture(Path(directory), commands=[['inspect', SUBMIT]]) as state:
            def restore_and_interrupt(box):
                box.environment.execute = Mock(side_effect=native.load_native_exceptions().limits(
                    {'role': 'exit', 'content': 'LimitsExceeded', 'extra': {
                        'exit_status': 'LimitsExceeded', 'submission': ''}}))
            with patch.object(sandbox.RepairSandbox, 'restore', autospec=True, side_effect=restore_and_interrupt):
                result = native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
            self.assertEqual(result['status'], 'fallback_A')
            self.assertEqual(state.agents[0].n_calls, 1)
            self.assertEqual(state.agents[0].env.execute.call_count, 1)

    def test_format_errors_charged_and_repeated_native_exit_preserved(self):
        result, state = self.run_fixture(format_error=True, cap=10)
        self.assertEqual(result['accounting']['logical_model_queries'], 3)
        self.assertEqual(result['accounting']['format_error_responses'], 3)
        self.assertEqual(result['native_status'], 'RepeatedFormatError')
        self.assertEqual(state.agents[0].n_consecutive_format_errors, 3)
        self.assertFalse(result['campaign_stop_required'])

    def test_terminal_provider_retry_failure_is_accounted_sanitized_and_task_local(self):
        result, state = self.run_fixture(commands=[['inspect']], model_error='ServiceUnavailableError', error_query=2, retries=2)
        self.assertFalse(result['campaign_stop_required'])
        self.assertEqual(result['failure_scope'], 'task')
        self.assertEqual(result['failure_code'], 'provider_transient_exhausted')
        self.assertEqual(result['accounting']['logical_model_queries'], 2)
        self.assertIsNone(result['accounting']['cost_usd'])
        self.assertEqual(result['accounting']['known_cost_subtotal_usd'], 0.25)
        self.assertEqual(result['accounting']['own_dispatch_counters'], {'reservations': 6, 'responses': 1, 'errors': 5})
        self.assertNotIn(PRIVATE.encode(), b''.join(state.files.values()))

    def test_reservation_unknown_or_fatal_errors_do_not_become_zero_usage(self):
        cases = ({'reservation_fault': True}, {'unknown_dispatch': True, 'commands': [['inspect']]},
                 {'model_error': 'AuthenticationError'}, {'model_error': 'ArbitraryProviderError'})
        for options in cases:
            with self.subTest(options=options):
                result, state = self.run_fixture(**options)
                self.assertTrue(result['campaign_stop_required'])
                self.assertGreaterEqual(result['accounting']['logical_model_queries'], 1)
                self.assertIsNone(result['selected_patch'])
                self.assertNotIn(PRIVATE.encode(), b''.join(state.files.values()))

    def test_known_B_survives_cleanup_accounting_prefix_and_persistence_faults(self):
        for options in ({'cleanup_fault': True}, {'cleanup_error': True}, {'ledger_fault': True},
                        {'unknown_dispatch': True}, {'malformed_telemetry': True}, {'prefix_mutation': True}):
            with self.subTest(options=options):
                result, state = self.run_fixture(**options)
                self.assertTrue(result['campaign_stop_required'])
                self.assertEqual(result['selected_patch'], B)
                self.assertEqual(result['status'], 'submitted_B')
                self.assertEqual(state.files['submitted.patch'], B.encode())
                self.assertIn('checkpoint.json', state.files)
                self.assertNotIn(PRIVATE.encode(), b''.join(state.files.values()))
        for filename in ('accounting.json', 'result.json', 'submitted.patch'):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as directory, fixture(Path(directory)) as state:
                writer = native._write
                def write(directory, name, *args, **kwargs):
                    if name == filename:
                        raise OSError(PRIVATE)
                    return writer(directory, name, *args, **kwargs)
                with patch.object(native, '_write', side_effect=write):
                    result = native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
                self.assertEqual(result['selected_patch'], B)
                self.assertEqual(result['status'], 'submitted_B')
                self.assertTrue(result['campaign_stop_required'])
                checkpoint = json.loads((state.output / 'checkpoint.json').read_bytes())
                self.assertEqual(checkpoint['selected_patch'], B)
                self.assertNotIn(PRIVATE, json.dumps(result))

    def test_metrics_fault_cannot_erase_durable_native_exit_or_patch(self):
        with tempfile.TemporaryDirectory() as directory, fixture(Path(directory)) as state, \
                patch.object(native, 'phase_metrics', side_effect=RuntimeError(PRIVATE)):
            result = native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
            self.assertTrue(result['campaign_stop_required'])
            self.assertEqual(result['selected_patch'], B)
            self.assertEqual((state.output / 'submitted.patch').read_bytes(), B.encode())
            self.assertEqual(result['accounting']['logical_model_queries'], 1)
            self.assertNotIn(PRIVATE, json.dumps(result))

    def test_artifact_hashes_include_native_patch_trajectory_accounting_checks_result(self):
        with tempfile.TemporaryDirectory() as directory, fixture(Path(directory)) as state:
            state.output.mkdir()
            result = native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
            for name in ('submitted.patch', 'repair.traj.json', 'accounting.json', 'checks.json', 'result.json'):
                self.assertIn(name, result['artifact_hashes'])
            for name, meta in result['artifact_hashes'].items():
                path = state.output / name
                self.assertEqual(digest(path.read_bytes()), meta['sha256'])
                self.assertEqual(len(path.read_bytes()), meta['bytes'])
                # Normal saved artifacts; identity is checked by hashes, not
                # an additional read-only permission policy.
                self.assertTrue(path.stat().st_mode & stat.S_IWUSR)
            with self.assertRaises(ValueError):
                native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)

    def test_input_settings_and_identity_fail_before_runtime_imports(self):
        for name in ('identity', 'history', 'public_checks', 'cap', 'model_overrides'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory, fixture(Path(directory)) as state:
                if name == 'identity':
                    (state.seed / 'A.patch').write_text('different')
                elif name == 'history':
                    value = json.loads((state.seed / 'original.traj.json').read_bytes())
                    value['messages'][3]['tool_call_id'] = 'orphan'
                    (state.seed / 'original.traj.json').write_bytes(json_bytes(value))
                elif name == 'public_checks':
                    state.settings['public_checks'] = {}
                elif name == 'model_overrides':
                    state.settings['model_overrides'] = []
                else:
                    state.settings['query_limit'] = True
                result = native.run_one(state.seed, state.task, state.settings, IMAGE, state.output)
                state.importer.assert_not_called()
                self.assertTrue(result['campaign_stop_required'])
                self.assertIsNone(result['selected_patch'])

    def test_missing_local_image_and_failed_restore_never_dispatch(self):
        for options in ({'missing_image': True}, {'restore_fault': True}):
            with self.subTest(options=options):
                result, state = self.run_fixture(**options)
                self.assertTrue(result['campaign_stop_required'])
                self.assertEqual(result['accounting']['logical_model_queries'], 0)
                self.assertFalse(state.agents)
                self.assertFalse(any('pull' in argv for argv, _ in state.calls))


class RestorationTests(unittest.TestCase):
    def test_fixed_setup_checkout_clean_base_and_exact_patch_stdin_without_submission_stdout(self):
        patch_bytes = b"diff --git a/new.js b/new.js\n+COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n+'; $(unsafe)\n"
        calls = []
        def git(argv, **kwargs):
            calls.append((argv, kwargs))
            output = (BASE + '\n').encode() if 'rev-parse' in argv else b''
            return completed(output)
        argv = ['setup', '/testbed', BASE, base64.b64encode(patch_bytes).decode()]
        output = io.StringIO()
        with patch.object(sys, 'argv', argv), patch.object(subprocess, 'run', side_effect=git), redirect_stdout(output):
            exec(compile(sandbox._RESTORE, '<fixed-native-restore>', 'exec'), {})
        self.assertEqual([args[3:] for args, _ in calls], [
            ['status', '--porcelain', '--untracked-files=all'], ['checkout', '--detach', BASE],
            ['rev-parse', 'HEAD'], ['status', '--porcelain', '--untracked-files=all'], ['apply', '--binary', '-']])
        self.assertEqual(calls[-1][1]['input'], patch_bytes)
        self.assertTrue(output.getvalue().startswith('REPAIR_SETUP_V1 '))
        record = json.loads(output.getvalue().split(' ', 1)[1])
        self.assertEqual(record['A_sha256'], digest(patch_bytes))
        self.assertNotIn('COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT', output.getvalue())

    def test_dirty_image_stops_without_checkout_reset_or_apply(self):
        with patch.object(sys, 'argv', ['setup', '/testbed', BASE, '']), \
                patch.object(subprocess, 'run', return_value=completed(b' M source.js\n')) as git, \
                self.assertRaises(AssertionError):
            exec(compile(sandbox._RESTORE, '<fixed-native-restore>', 'exec'), {})
        self.assertEqual(git.call_count, 1)

    def test_native_environment_import_is_lazy_and_config_is_deepcopied(self):
        with patch.object(sandbox, 'load_native_environment') as importer, \
                patch.object(subprocess, 'run', side_effect=AssertionError('no startup in constructor')):
            config = deepcopy(ENV_CONFIG)
            box = sandbox.RepairSandbox(IMAGE, BASE, b'', config)
            config['env']['PAGER'] = 'changed'
            self.assertEqual(box.config, dict(ENV_CONFIG, image=IMAGE))
            importer.assert_not_called()


if __name__ == '__main__':
    unittest.main()
