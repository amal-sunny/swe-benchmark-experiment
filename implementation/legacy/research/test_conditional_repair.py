"""Sparse campaign orchestration tests. No provider, Docker or grader execution."""
from contextlib import ExitStack, redirect_stdout
import io
from copy import deepcopy
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from . import conditional_repair as c, repair_native, repair_grading
from .common import BASE, digest, json_bytes, read_json
from .metrics import phase_metrics


class SparseRepairTests(unittest.TestCase):
    def setUp(self):
        root = BASE / '.runtime'
        root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='repair-routing-tests-', dir=root)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle, self.output = self.root / 'bundle', self.root / 'bundle/execution-001'
        self.bundle.mkdir()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for obj, method in ((subprocess, 'Popen'), (subprocess, 'run'), (socket, 'socket')):
            self.stack.enter_context(patch.object(obj, method, side_effect=AssertionError('external execution forbidden')))
        cohort = read_json(BASE / 'cohort.json')
        self.ids = [r['instance_id'] for r in cohort['instances']]
        self.rows = []
        self.settings = {'query_limit': 5, 'model_overrides': {'reasoning_effort': 'high', 'max_output_tokens': 16384}}
        inventory = {}
        for i, task in enumerate(cohort['instances']):
            iid = task['instance_id']
            eligible = iid != 'scikit-learn__scikit-learn-13142'
            accepted = i in (1, 9)
            A = 'frozen-A-' + iid
            metrics = phase_metrics([{'role': 'assistant', 'extra': {'cost_known': True, 'cost_usd': .1}}], logical_queries=1)
            row = {'instance_id': iid, 'eligible': eligible, 'repair_eligible': accepted,
                   'routing_reason': 'accepted_for_repair' if accepted else 'explicit_abstention' if eligible else 'missing_selected_A',
                   'A_sha256': digest(A.encode()) if eligible else None, 'base_commit': task['base_commit'],
                   'image_id': 'sha256:' + 'a' * 64 if eligible else None, 'review_metrics': metrics if eligible else None}
            self.rows.append(row)
            if eligible:
                seed = self.bundle / 'seeds' / iid
                seed.mkdir(parents=True)
                self.write(seed / 'A.patch', A.encode(), raw=True)
                self.write(seed / 'prediction.json', {'instance_id': iid, 'model_name_or_path': c.MODEL, 'model_patch': A})
                self.write(seed / 'task.json', task)
                self.write(seed / 'original.traj.json', {'info': {'model_stats': {'api_calls': 1}},
                                                       'messages': [{'role': 'assistant', 'extra': {'cost_known': True, 'cost_usd': .2}}]})
                for name in ('A.patch', 'prediction.json'):
                    raw = (seed / name).read_bytes()
                    inventory[f'seeds/{iid}/{name}'] = {'sha256': digest(raw), 'bytes': len(raw)}
        for name, value in (('cohort.json', cohort), ('cohort-status.json', self.rows)):
            self.write(self.bundle / name, value)
            raw = (self.bundle / name).read_bytes()
            inventory[name] = {'sha256': digest(raw), 'bytes': len(raw)}
        self.manifest = {'source_identity': {}, 'review_context': 'fresh', 'artifacts': inventory}
        self.write(self.bundle / 'manifest.json', self.manifest)
        self.write(self.bundle / 'settings.json', self.settings)
        self.write(self.bundle / 'review-metrics.json', c._combine([r['review_metrics'] for r in self.rows if r['eligible']]))
        self.write(self.bundle / 'source-audit.json', {'original_accounting': {'aggregate':
                   {'cost_known': False, 'cost_usd': None, 'logical_model_queries': None, 'known_cost_subtotal_usd': 1.9}}})
        self.stack.enter_context(patch.object(c.repair_archive, 'load_bundle', side_effect=lambda bundle: (self.manifest, deepcopy(self.rows))))
        self.stack.enter_context(patch.object(c.repair_archive, 'source_identity', return_value={}))
        self.runtime_import = self.stack.enter_context(patch.object(repair_native, 'runtime_imports',
                                                                  side_effect=AssertionError('native import forbidden')))
        self.quota = self.stack.enter_context(patch('{}.pilot_runtime.quota_gate'.format(c.__package__),
                                                    side_effect=AssertionError('quota access forbidden')))

    def write(self, path, value, *, raw=False):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if raw else json_bytes(value))

    def ready(self):
        report = c.preflight(self.bundle, self.output)
        report.update(runtime_verified=True, requires_live_preflight=False,
                      images={r['instance_id']: r['image_id'] for r in self.rows if r['repair_eligible']})
        return report

    def result(self, iid, *, changed=False, stop=False):
        return {'instance_id': iid, 'selected_patch': 'changed-B-' + iid if changed else None,
                'changed': changed, 'status': 'submitted_B' if changed else 'fallback_A',
                'campaign_stop_required': stop,
                'accounting': phase_metrics([{'role': 'assistant', 'extra': {'cost_known': True, 'cost_usd': .3}}], logical_queries=1)}

    def test_only_accepted_candidates_execute_only_selected_changed_prediction_is_exported(self):
        calls = []

        def run(seed, task, settings, image, output):
            calls.append(task['instance_id'])
            self.assertEqual(settings, self.settings)
            return self.result(task['instance_id'], changed=len(calls) == 1)

        with patch.object(repair_native, 'run_one', side_effect=run):
            result = c.execute(self.bundle, self.output, self.ready())
        accepted = [self.ids[1], self.ids[9]]
        self.assertEqual(calls, accepted)
        self.assertEqual(result['repair_attempted_count'], 2)
        self.assertEqual(result['changed_count'], 1)
        self.assertEqual(len(result['rows']), 10)
        self.assertEqual(list(read_json(self.output / 'changed-preds.json')), accepted[:1])
        self.assertEqual(len(read_json(self.output / 'final-preds.json')), 9)
        self.assertEqual(result['new_grading_calls'], 0)
        self.assertAlmostEqual(result['accounting']['additional_policy']['cost_usd'], 1.5)
        self.assertIsNone(result['accounting']['standalone_policy']['cost_usd'])
        self.assertEqual(result['accounting']['original_all_attempts']['known_cost_subtotal_usd'], 1.9)
        self.assertEqual((self.output / 'final-selection.sha256').read_text().strip(), digest((self.output / 'final-selection.json').read_bytes()))
        for row in result['rows']:
            if row['instance_id'] not in accepted:
                self.assertIsNone(row['repair_result'])
                self.assertEqual(row['execution_status'], 'skipped')
        with self.assertRaises(ValueError):
            c.execute(self.bundle, self.output, self.ready())

    def test_zero_candidates_has_no_runtime_prerequisites_and_no_grading_even_explicit_execute(self):
        for row in self.rows:
            row['repair_eligible'] = False
        self.write(self.bundle / 'cohort-status.json', self.rows)
        raw = (self.bundle / 'cohort-status.json').read_bytes()
        self.manifest['artifacts']['cohort-status.json'] = {'sha256': digest(raw), 'bytes': len(raw)}
        self.write(self.bundle / 'manifest.json', self.manifest)
        with patch.object(repair_native, 'run_one', side_effect=AssertionError('repair must not run')):
            report = c.preflight(self.bundle, self.output, live=True)
            self.assertTrue(report['empty_plan'])
            result = c.execute(self.bundle, self.output, report)
        self.assertEqual(result['repair_attempted_count'], 0)
        self.assertEqual(result['changed_count'], 0)
        self.assertEqual(read_json(self.output / 'changed-preds.json'), {})
        grading = self.root / 'grading'
        prepared = repair_grading.prepare(self.output / 'final-selection.json', grading,
                                          dataset_json=self.root / 'must-not-read-dataset')
        self.assertTrue(prepared['empty_plan'])
        self.assertEqual(repair_grading.grade(grading, execute=True)['mode'], 'empty_plan')
        self.runtime_import.assert_not_called()
        self.quota.assert_not_called()

    def test_campaign_failure_keeps_A_and_records_unprocessed_candidate_without_dispatch(self):
        with patch.object(repair_native, 'run_one', side_effect=lambda seed, task, *args: self.result(task['instance_id'], stop=True)) as run:
            result = c.execute(self.bundle, self.output, self.ready())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(result['termination_reason'], 'campaign_stopped')
        self.assertEqual(result['rows'][-1]['execution_status'], 'campaign_stopped_before_repair')
        self.assertTrue(all(r['selected'] != 'B' for r in result['rows']))

    def test_known_B_survives_accounting_or_cleanup_stop_including_unknown_usage(self):
        result = self.result(self.ids[1], changed=True, stop=True)
        result.update(failure_scope='campaign', failure_code='accounting_failure', accounting_error='RuntimeError')
        result['accounting'] = phase_metrics([], logical_queries=None)
        with patch.object(repair_native, 'run_one', return_value=result) as run:
            selection = c.execute(self.bundle, self.output, self.ready())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(selection['termination_reason'], 'campaign_stopped')
        self.assertEqual(selection['rows'][1]['selected'], 'B')
        self.assertEqual(selection['rows'][-1]['execution_status'], 'campaign_stopped_before_repair')
        self.assertEqual(read_json(self.output / 'changed-preds.json')[self.ids[1]]['model_patch'], result['selected_patch'])
        self.assertIsNone(selection['accounting']['attempted_repair']['logical_model_queries'])

    def test_empty_whitespace_and_invalid_native_submissions_remain_changed_B(self):
        for index, submitted in enumerate(('', ' \n', 'not a diff')):
            self.output = self.bundle / ('execution-native-' + str(index))
            result = self.result(self.ids[1], changed=True)
            result['selected_patch'] = submitted
            with patch.object(repair_native, 'run_one', side_effect=[result, self.result(self.ids[9])]):
                selected = c.execute(self.bundle, self.output, self.ready())
            self.assertEqual(selected['changed_count'], 1)
            self.assertEqual(selected['rows'][1]['selected'], 'B')
            self.assertEqual(read_json(self.output / 'changed-preds.json')[self.ids[1]]['model_patch'], submitted)

    def test_exact_unchanged_native_submission_retains_A_without_campaign_stop(self):
        result = self.result(self.ids[1])
        result.update(selected_patch='frozen-A-' + self.ids[1], status='unchanged_A')
        with patch.object(repair_native, 'run_one', side_effect=[result, self.result(self.ids[9])]) as run:
            selection = c.execute(self.bundle, self.output, self.ready())
        self.assertEqual(run.call_count, 2)
        self.assertEqual(selection['changed_count'], 0)
        self.assertEqual(selection['termination_reason'], 'completed')
        self.assertEqual(selection['rows'][1]['selected'], 'A')

    def test_unknown_query_usage_without_campaign_stop_is_rejected(self):
        result = self.result(self.ids[1], changed=True)
        result['accounting']['logical_model_queries'] = None
        with self.assertRaisesRegex(ValueError, 'unknown usage'):
            c._validated_result(result, self.rows[1], self.settings)

    def test_prepare_CLI_needs_no_public_checks_argument(self):
        with patch.object(c.repair_archive, 'prepare', return_value={'new_model_calls': 0}) as prepare, redirect_stdout(io.StringIO()):
            code = c.main(['prepare', '--review-bundle', str(self.root / 'review'),
                           '--review-execution', str(self.root / 'review/execution'),
                           '--bundle', str(self.bundle), '--repair-queries', '5'])
        self.assertEqual(code, 0)
        self.assertEqual(prepare.call_args.args[-1], {'query_limit': 5, 'model_overrides': {}})

    def test_unexpected_runtime_exception_preserves_unknown_cost_and_stops(self):
        with patch.object(repair_native, 'run_one', side_effect=RuntimeError('private exception body')) as run:
            result = c.execute(self.bundle, self.output, self.ready())
        self.assertEqual(run.call_count, 1)
        self.assertIsNone(result['accounting']['attempted_repair']['logical_model_queries'])
        self.assertIsNone(result['accounting']['attempted_repair']['cost_usd'])
        self.assertNotIn('private exception body', (self.output / 'final-selection.json').read_text())

    def test_mismatched_images_or_frozen_settings_fail_before_dispatch(self):
        for key, value in (('images', {}), ('settings', {})):
            report = self.ready()
            report[key] = value
            with patch.object(repair_native, 'run_one') as run, self.assertRaises(ValueError):
                c.execute(self.bundle, self.output, report)
            run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_output_overlap_and_zero_query_limits_are_rejected(self):
        for output in (self.bundle, self.bundle / 'seeds/output', self.root / 'external'):
            with self.assertRaises(ValueError):
                c.preflight(self.bundle, output)
        for value in (0, -1, True):
            with self.assertRaises(ValueError):
                c.repair_archive.validate_settings(dict(self.settings, query_limit=value))


class RealArchiveIntegrationTests(unittest.TestCase):
    def test_actual_consumer_fingerprints_and_real_evidence_complete_sparse_fallback_export(self):
        from .test_repair_archive import HIGH, fixture
        if not HIGH.is_dir():
            self.skipTest('read-only archived review unavailable')
        actual_identity = c.repair_archive.source_identity
        with fixture() as values, patch.object(c.repair_archive, 'source_identity', side_effect=actual_identity):
            review, execution, bundle, prepared, settings = values
            manifest = c.repair_archive.prepare(review, execution, bundle, prepared, settings)
            output = bundle / 'repair-execution-001'
            plan = c.preflight(bundle, output)
            self.assertEqual(set(plan['repair_ids']), {'django__django-11001', 'pydata__xarray-4094'})
            self.assertEqual(plan['max_new_logical_queries'], 24)
            manifest, rows = c.repair_archive.load_bundle(bundle)
            plan.update(runtime_verified=True, images={r['instance_id']: r['image_id']
                                                      for r in rows if r['repair_eligible']})

            def run(seed, task, settings, image, output):
                # Exercise real native history/evidence/checks handoff validation,
                # but never import a model or create a container.
                repair_native._load(seed, task, settings)
                return {'instance_id': task['instance_id'], 'selected_patch': (seed / 'A.patch').read_text(),
                        'changed': False, 'status': 'unchanged_A', 'campaign_stop_required': False,
                        'accounting': phase_metrics([], logical_queries=0)}

            with patch.object(repair_native, 'run_one', side_effect=run) as runner:
                result = c.execute(bundle, output, plan)
            self.assertEqual(runner.call_count, 2)
            self.assertEqual(result['changed_count'], 0)
            self.assertEqual(len(result['rows']), 10)
            self.assertAlmostEqual(result['accounting']['original_all_attempts']['known_cost_subtotal_usd'], 1.68695807)
            self.assertIsNone(result['accounting']['standalone_policy']['cost_usd'])
            grading = bundle / 'grading-empty'
            repair_grading.prepare(output / 'final-selection.json', grading)
            self.assertEqual(repair_grading.grade(grading, execute=True)['mode'], 'empty_plan')


if __name__ == '__main__':
    unittest.main()
