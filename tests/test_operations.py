"""Offline operational-audit regressions; synthetic fixtures stay in this workspace."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.accounting import EvidenceError, Response
from study.operational_audit import (
    ARTIFACTS, ATTESTATIONS, HIGH_EXPORT, Ledger, PAID_STATUS, REPAIR_RUN, Store, audit,
    bounded_interval, generate, generation_bounds, operator_attestations, output_paths, phase_responses,
    render, source_equivalence,
)


def response(identity='SYNTHETIC-response', price=D('.012')):
    return Response(10, None, 3, None, price, response_id=identity)


def start(task, time='12:00:00,000'):
    return (f'{time} - environment - Starting container with command: docker run '
            f'docker.io/swebench/sweb.eval.x86_64.{task.replace("__", "_1776_")}:latest sleep 48h')


def saved(task, time='12:00:01,000'):
    return f"{time} - INFO - Saved trajectory to '/archive/{task}/{task}.traj.json'"


class GenerationTimingTests(unittest.TestCase):
    def test_interleaved_tasks_use_their_own_exact_boundaries(self):
        a, b = 'project__small-1', 'project__small-10'
        text = '\n'.join((start(a), start(b, '12:00:00,500'),
                          saved(a, '12:00:01,125'), saved(b, '12:00:03,000')))
        one, two = generation_bounds(text, a), generation_bounds(text, b)
        self.assertEqual(one['elapsed_seconds'], D('1.125'))
        self.assertEqual(two['elapsed_seconds'], D('2.500'))
        self.assertEqual((one['start_line'], one['end_line']), (1, 3))
        self.assertEqual((two['start_line'], two['end_line']), (2, 4))
        self.assertEqual(one['timezone'], 'unspecified')

    def test_missing_end_does_not_borrow_other_task_save(self):
        text = '\n'.join((start('project__a-1'), saved('project__b-1')))
        result = generation_bounds(text, 'project__a-1')
        self.assertIsNone(result['elapsed_seconds'])
        self.assertEqual(result['start_line'], 1)
        self.assertIsNone(result['end_line'])
        self.assertIn('missing', result['unknown_reason'])

    def test_missing_start_is_unknown_and_retains_save_coordinate(self):
        result = generation_bounds(saved('project__a-1'), 'project__a-1')
        self.assertIsNone(result['elapsed_seconds'])
        self.assertEqual(result['end_line'], 1)
        self.assertIsNone(result['start_line'])

    def test_malformed_timestamp_remains_unknown(self):
        for bad in ('not-a-time', '25:00:00,000', '12:99:00,000', '12:00:61,000',
                    '2026-02-30 12:00:00,000', '12:00:00,1234567'):
            with self.subTest(bad=bad):
                result = generation_bounds('\n'.join((start('p__q-1', bad), saved('p__q-1'))), 'p__q-1')
                self.assertIsNone(result['elapsed_seconds'])
                self.assertIn('malformed', result['unknown_reason'])

    def test_undated_clock_wrap_is_unknown_not_assumed_midnight(self):
        result = generation_bounds('\n'.join((start('p__q-1', '23:59:59,500'),
                                               saved('p__q-1', '00:00:01,000'))), 'p__q-1')
        self.assertIsNone(result['elapsed_seconds'])
        self.assertIn('no_midnight_assumption', result['unknown_reason'])

    def test_explicit_dates_support_verified_midnight_crossing(self):
        lines = ['2026-11-25 23:59:59,999 start', '2026-11-26 00:00:00,001 end']
        self.assertEqual(bounded_interval(lines, [0], [1])['elapsed_seconds'], D('.002'))

    def test_mixed_date_and_time_only_is_unknown(self):
        result = bounded_interval(['2026-11-25 12:00:00,000 start', '12:00:01,000 end'], [0], [1])
        self.assertIsNone(result['elapsed_seconds'])
        self.assertIn('mixed_date', result['unknown_reason'])

    def test_duplicate_starts_or_reversed_lines_are_unknown(self):
        lines = [start('p__q-1'), start('p__q-1'), saved('p__q-1')]
        self.assertIsNone(generation_bounds('\n'.join(lines), 'p__q-1')['elapsed_seconds'])
        self.assertIsNone(bounded_interval(lines, [2], [0])['elapsed_seconds'])

    def test_second_only_clocks_and_decimal_millis(self):
        self.assertEqual(bounded_interval(['12:00:00 start', '12:00:01 end'], [0], [1])['elapsed_seconds'], D(1))
        lines = ['12:00:00.001 start', '12:00:00.010 end']
        self.assertEqual(bounded_interval(lines, [0], [1])['elapsed_seconds'], D('.009'))


class ResponseLedgerTests(unittest.TestCase):
    def test_duplicate_within_task_fails(self):
        with self.assertRaisesRegex(EvidenceError, 'Within-run duplicate'):
            Ledger().add('run', 'task', [response(), response()], 'synthetic')

    def test_duplicate_within_run_across_tasks_fails(self):
        ledger = Ledger()
        ledger.add('run', 'one', [response()], 'synthetic-one')
        with self.assertRaisesRegex(EvidenceError, 'Within-run duplicate'):
            ledger.add('run', 'two', [response()], 'synthetic-two')

    def test_duplicate_across_runs_fails_even_if_price_differs(self):
        ledger = Ledger()
        ledger.add('run1', 'task', [response()], 'synthetic-one')
        with self.assertRaisesRegex(EvidenceError, 'Cross-run duplicate'):
            ledger.add('run2', 'task', [response(price=D('.9'))], 'synthetic-two')

    def test_missing_canonical_id_fails_not_anonymous_double_charge(self):
        with self.assertRaisesRegex(EvidenceError, 'Missing canonical response ID'):
            Ledger().add('run', 'task', [response(identity=None)], 'synthetic')

    def test_archive_prefix_is_verified_and_not_charged_twice(self):
        ledger = Ledger()
        original = [response(), response('terminal-submit')]
        ledger.add('baseline', 'task', original, 'synthetic-original')
        ledger.exclude_prefix('review', 'task', original[:1], original, 'synthetic-archive')
        ledger.add('review', 'task', [response('fresh-review')], 'synthetic-review')
        self.assertEqual(len(ledger.ids), 3)
        self.assertEqual(sum(r.cost_usd for r in ledger.responses), D('.036'))
        self.assertEqual(ledger.excluded_prefixes[0]['response_ids'], ['SYNTHETIC-response'])
        with self.assertRaisesRegex(EvidenceError, 'prefix IDs differ'):
            ledger.exclude_prefix('review', 'task', [response('wrong')], original, 'synthetic')
        with self.assertRaisesRegex(EvidenceError, 'accounting differs'):
            ledger.exclude_prefix('review', 'task', [response(price=D('.7'))], original, 'synthetic')

    def test_native_tail_id_mapping_preserves_unknown_cost(self):
        unknown = {'cost_known': False, 'cost_usd': 17, 'usage': {}}
        trajectory = {'messages': [{'role': 'assistant', 'extra': {
            'response': {'id': 'new', 'usage': {}}, 'cost_known': False, 'cost_usd': 17}}]}
        accounting = {'responses': [unknown], 'logical_model_queries': 1,
                      'provider_responses_recorded': 1, 'known_cost_subtotal_usd': 0}
        prefix, tail, calls = phase_responses(trajectory, accounting)
        self.assertEqual(prefix, [])
        self.assertEqual(calls, 1)
        self.assertEqual(tail[0].response_id, 'new')
        self.assertIsNone(tail[0].cost_usd)
        accounting['logical_model_queries'] = 0
        with self.assertRaises(EvidenceError):
            phase_responses(trajectory, accounting)


class OperatorAttestationTests(unittest.TestCase):
    def setUp(self):
        self.declaration = json.loads((REPO / ATTESTATIONS).read_text())
        self.runs = self.declaration['scope']['selected_runs']

    def load(self, declaration):
        store = Store()
        with patch.object(store, 'read', return_value=declaration) as read:
            result = operator_attestations(store, self.runs)
        read.assert_called_once_with(ATTESTATIONS)
        return result

    def test_versioned_exact_user_quotes_date_and_scope(self):
        result = self.load(self.declaration)
        self.assertEqual(result['schema'], 1)
        self.assertEqual(result['attested_on'], '2026-11-28')
        self.assertEqual(result['evidence_status'], 'user_attested')
        self.assertEqual(result['charges']['exact_quote'],
                         'no actual charges, but the billed rates are accurate')
        self.assertEqual(result['latency_waiver']['exact_quote'], 'Verbal or private guidance')
        selected = Store().read('provenance/source-provenance.json')['selected_runs']
        self.assertEqual(self.runs, selected)

    def test_scope_mismatch_and_duplicate_runs_fail_closed(self):
        for runs in (self.runs[:-1], self.runs + ['unselected-run'], self.runs + [self.runs[0]]):
            bad = deepcopy(self.declaration)
            bad['scope']['selected_runs'] = runs
            with self.subTest(runs=runs), self.assertRaisesRegex(EvidenceError, 'scope mismatch'):
                self.load(bad)

    def test_invalid_or_overclaimed_declaration_fails_closed(self):
        changes = [((), 'schema', 2), ((), 'schema', True),
                   ((), 'evidence_status', 'provider_verified'),
                   (('charges',), 'actual_cash_charges_usd', None),
                   (('charges',), 'actual_cash_charges_usd', False),
                   (('charges',), 'actual_cash_charges_usd', 1),
                   (('charges',), 'currency', 'EUR'),
                   (('charges',), 'saved_bill_equivalent_rates_accurate', False),
                   (('charges',), 'independently_invoice_verified', True),
                   (('charges',), 'missing_failed_usage', 'assumed_zero'),
                   (('charges',), 'exact_quote', ''),
                   (('latency_waiver',), 'guidance_type', 'public_policy'),
                   (('latency_waiver',), 'public_written_proof', True),
                   (('latency_waiver',), 'independently_verified', True)]
        for path, field, value in changes:
            bad = deepcopy(self.declaration)
            target = bad
            for key in path:
                target = target[key]
            target[field] = value
            with self.subTest(path=path, field=field, value=value), self.assertRaises(EvidenceError):
                self.load(bad)


class SourceEquivalenceTests(unittest.TestCase):
    A = ('diff --git a/p.py b/p.py\nindex 123abc..456def 100755\n'
         '--- a/p.py\n+++ b/p.py\n@@ -1 +1 @@\n-old\n+new\n')
    B = A.replace('100755', '100644')

    def test_only_mode_difference_is_source_equivalent_b_not_reselected(self):
        result = source_equivalence(self.A, self.B)
        self.assertEqual(result['classification'], 'source_equivalent_index_mode_only')
        self.assertTrue(result['sha256_differs'])
        self.assertTrue(result['hunks_and_blob_ids_identical'])
        self.assertEqual(result['official_selection'], 'B')
        self.assertFalse(result['reselect_A'])
        self.assertEqual(result['normalized_A_sha256'], result['normalized_B_sha256'])

    def test_source_blob_or_other_metadata_changes_are_not_normalized_away(self):
        for bad in (self.B.replace('+new', '+different'), self.B.replace('456def', '456dee'),
                    self.B + '\n', self.B.replace('100644', '100600'), self.B.replace('p.py', 'q.py')):
            with self.subTest(bad=bad):
                self.assertEqual(source_equivalence(self.A, bad)['classification'], 'not_established')
        self.assertEqual(source_equivalence(self.A, self.A)['classification'], 'not_established')


class OutputGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.operations-test-', dir=REPO / 'tests')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_immutable_and_external_roots_rejected_before_render(self):
        for root in (REPO / 'evidence', REPO / 'provenance', REPO / 'implementation',
                     REPO / 'study', REPO / 'tests', Path('/tmp')):
            with self.subTest(root=root), patch('study.operational_audit.render') as mocked:
                with self.assertRaises(EvidenceError):
                    generate(root)
                mocked.assert_not_called()

    def test_symlink_and_hardlink_outputs_refused_without_changing_inputs(self):
        # Use workspace fixtures, never create links to immutable original evidence.
        root = REPO / '.synthetic-operations-output'
        with tempfile.TemporaryDirectory(prefix=root.name, dir=REPO) as directory:
            root = Path(directory)
            target = self.root / 'synthetic-input'
            target.write_text('unchanged', encoding='utf-8')
            output = root / ARTIFACTS[1]
            output.parent.mkdir()
            output.symlink_to(target)
            with self.assertRaisesRegex(EvidenceError, 'Symlink|immutable'):
                output_paths(root)
            output.unlink()
            output.hardlink_to(target)
            with self.assertRaisesRegex(EvidenceError, 'hardlinked'):
                output_paths(root)
            self.assertEqual(target.read_text(), 'unchanged')

    def test_input_traversal_and_external_symlink_are_refused(self):
        store = Store()
        with self.assertRaises(EvidenceError):
            store.path('../outside')
        with self.assertRaises(EvidenceError):
            store.path('/tmp/external')
        with self.assertRaises(EvidenceError):
            Store('/tmp')
        escape = self.root / 'escape'
        escape.symlink_to('/tmp', target_is_directory=True)
        with self.assertRaises(EvidenceError):
            store.path(str(escape.relative_to(REPO)) + '/not-read')

    def test_input_aliases_protect_their_physical_output_targets(self):
        with tempfile.TemporaryDirectory(prefix='.operations-alias-', dir=REPO) as directory:
            root = Path(directory)
            output = root / ARTIFACTS[1]
            output.parent.mkdir()
            output.write_text('immutable fixture', encoding='utf-8')
            for target in (output.parent, output):
                alias = self.root / 'input-alias'
                alias.symlink_to(target, target_is_directory=target.is_dir())
                with self.assertRaisesRegex(EvidenceError, 'immutable'):
                    output_paths(root, protected_roots=(self.root,))
                alias.unlink()
                self.assertEqual(output.read_text(), 'immutable fixture')
                self.assertEqual(set(p.name for p in root.iterdir()), {'results'})

    def test_correct_fixed_outputs_exclude_attestation_input(self):
        self.assertEqual(ARTIFACTS, ('results/operational_intervals.csv',
                                     'results/experiment_spend.csv',
                                     'results/operational_audit.json', 'report/operations.md'))
        self.assertNotIn(ATTESTATIONS, ARTIFACTS)

    def test_invalid_attestation_prevents_all_publication(self):
        with tempfile.TemporaryDirectory(prefix='.operations-output-', dir=REPO) as directory:
            root = Path(directory)
            with patch('study.operational_audit.operator_attestations',
                       side_effect=EvidenceError('Operator attestation scope mismatch')):
                with self.assertRaisesRegex(EvidenceError, 'scope mismatch'):
                    generate(root)
            self.assertEqual(list(root.iterdir()), [])

    def test_check_is_read_only_and_writes_only_fixed_names(self):
        with tempfile.TemporaryDirectory(prefix='.operations-output-', dir=REPO) as directory:
            root = Path(directory)
            content = {name: 'synthetic output\n' for name in ARTIFACTS}
            with patch('study.operational_audit.render', return_value=content):
                self.assertEqual(generate(root), 4)
                before = {p: p.stat().st_mtime_ns for p in root.rglob('*') if p.is_file()}
                self.assertEqual(set(str(p.relative_to(root)) for p in before), set(ARTIFACTS))
                self.assertEqual(generate(root, check=True), 4)
                self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})
                path = root / ARTIFACTS[0]
                path.write_text('stale', encoding='utf-8')
                with self.assertRaisesRegex(EvidenceError, 'stale'):
                    generate(root, check=True)
                self.assertEqual(path.read_text(), 'stale')


class SelectedExportIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.summary, cls.rows, cls.times = audit()

    def test_decimal_unique_union_and_pipeline_cohorts(self):
        spend = self.summary['spend']
        self.assertEqual(spend['known_unique_response_price_usd'], D('3.94140068'))
        self.assertEqual(spend['primary_chosen_pipeline_known_response_price_usd'], D('2.15681867'))
        self.assertEqual(sum(spend['cohort_known_response_prices_usd'].values()), D('3.94140068'))
        self.assertEqual(spend['unique_response_ids'], 1904)
        self.assertEqual(spend['unobserved_query_responses'], 1)
        self.assertEqual(spend['missing_original_attempts'], 2)
        self.assertEqual(len(self.summary['run_ledger']), 21)

    def test_original_failures_are_in_historical_ledger_with_null_not_zero_cost(self):
        missing = [a for a in self.summary['historical_generation_attempts'] if a['trajectory'] is None]
        self.assertEqual({(a['run_id'], a['instance_id']) for a in missing},
                         {('c-001', 'pydata__xarray-4094'), ('d-001', 'astropy__astropy-12907')})
        for row in missing:
            self.assertIsNone(row['known_response_subtotal_usd'])
            self.assertIsNone(row['response_cost_usd'])
            self.assertIsNone(row['full_historical_cost_usd'])
            self.assertNotIn('logical_model_calls', row)
            self.assertNotIn('provider_responses', row)
            self.assertNotIn('prompt_tokens', row)
            self.assertEqual(row['policy_role'], 'excluded_parent_failure')
            self.assertTrue(row['historical_ledger_included'])
        self.assertEqual(len(self.summary['historical_generation_attempts']), 22)

    def test_attestation_sets_selected_api_cash_not_grader_compute_or_rated_costs(self):
        api_rows = []
        for row in self.rows:
            self.assertIsNone(row['full_historical_cost_usd'])
            if row['policy_role'] in ('grading', 'derived_export'):
                self.assertEqual(row['incremental_api_cost_usd'], 0)
                self.assertIsNone(row['response_cost_usd'])
                self.assertIsNone(row['actual_paid_cost_usd'])
                self.assertEqual(row['actual_paid_status'], 'not_applicable_no_new_model_API')
                self.assertIsNone(row['actual_paid_attestation_source'])
            else:
                api_rows.append(row)
                self.assertEqual(row['actual_paid_cost_usd'], D(0))
                self.assertEqual(row['actual_paid_status'], 'user_attested')
                self.assertEqual(row['actual_paid_attestation_source'], ATTESTATIONS)
                self.assertEqual(row['failed_dispatch_billing'], 'unknown')
        self.assertEqual(len(api_rows), 17)
        spend = self.summary['spend']
        self.assertEqual(spend['actual_paid_cost_usd'], D(0))
        self.assertEqual(spend['actual_paid_status'], 'user_attested')
        self.assertEqual(spend['actual_paid_attestation_source'], ATTESTATIONS)
        self.assertEqual(spend['saved_bill_equivalent_rates_status'], 'user_attested')
        self.assertFalse(spend['independently_invoice_verified'])
        self.assertIsNone(spend['full_historical_cost_usd'])
        self.assertIn('none established', spend['budget_overspend_evidence'])
        for run in ('c-001', 'd-001'):
            row = next(r for r in api_rows if r['run_id'] == run)
            self.assertEqual(row['missing_trajectories'], 1)
            self.assertEqual(row['actual_paid_cost_usd'], 0)
            self.assertGreater(row['known_cost_subtotal_usd'], 0)
        astropy = next(r for r in api_rows if r['run_id'] == 'd-001')
        self.assertEqual(astropy['unobserved_query_responses'], 1)

    def test_declaration_included_hashed_and_waiver_never_upgraded(self):
        attestation = self.summary['operator_attestations']
        self.assertEqual(self.summary['schema'], 2)
        self.assertEqual(attestation['source'], ATTESTATIONS)
        self.assertEqual(attestation['declaration'], json.loads((REPO / ATTESTATIONS).read_text()))
        digest = hashlib.sha256((REPO / ATTESTATIONS).read_bytes()).hexdigest()
        self.assertEqual(attestation['sha256'], digest)
        self.assertEqual(self.summary['sources_sha256'][ATTESTATIONS], digest)
        self.assertEqual(self.summary['spend']['actual_paid_scope'], attestation['declaration']['scope'])
        waiver = self.summary['timing']['latency_waiver']
        self.assertEqual(waiver, attestation['declaration']['latency_waiver'])
        self.assertEqual(waiver['status'], 'user_attested')
        self.assertFalse(waiver['public_written_proof'])
        self.assertFalse(waiver['independently_verified'])

    def test_changed_declaration_changes_digest_and_fails_read_only_check(self):
        with tempfile.TemporaryDirectory(prefix='.attestation-', dir=REPO / 'tests') as directory:
            source = Path(directory) / 'operator_attestations.json'
            declaration = deepcopy(self.summary['operator_attestations']['declaration'])
            declaration['source'] += ' (synthetic regression variant)'
            source.write_text(json.dumps(declaration) + '\n', encoding='utf-8')
            relative = str(source.relative_to(REPO))
            with patch('study.operational_audit.ATTESTATIONS', relative):
                changed = render()
                summary = json.loads(changed['results/operational_audit.json'])
                attestation = summary['operator_attestations']
                self.assertEqual(attestation['declaration'], declaration)
                self.assertEqual(attestation['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
                self.assertNotEqual(attestation['sha256'], self.summary['operator_attestations']['sha256'])
                self.assertEqual(summary['spend']['known_unique_response_price_usd'], '3.94140068')
                self.assertEqual(summary['spend']['actual_paid_cost_usd'], '0')
                report = changed['report/operations.md']
                self.assertNotIn(attestation['sha256'], report)
                self.assertIn('[machine audit](../results/operational_audit.json)', report)
                before = {name: (REPO / name).read_bytes() for name in ARTIFACTS}
                with self.assertRaisesRegex(EvidenceError, 'stale'):
                    generate(check=True)
                self.assertEqual(before, {name: (REPO / name).read_bytes() for name in ARTIFACTS})

    def test_archive_prefixes_and_high_export_not_double_charged(self):
        ids = self.summary['response_id_audit']
        self.assertEqual(ids['canonical_within_run_duplicates'], [])
        self.assertEqual(ids['canonical_cross_run_duplicates'], [])
        self.assertEqual(sum(r['excluded_response_count'] for r in ids['excluded_embedded_prefixes']), 724)
        self.assertFalse(ids['archive_prefixes_charged_again'])
        self.assertEqual(ids['excluded_derived_export'], HIGH_EXPORT)
        self.assertEqual(len(ids['canonical_unique_union']), 1904)

    def test_task_timing_coverage_known_example_and_unknown_reasons(self):
        generation = [t for t in self.times if t['phase'] == 'generation']
        self.assertEqual(len(generation), 22)
        self.assertEqual(sum(t['elapsed_seconds'] is not None for t in generation), 20)
        django = next(t for t in generation if t['run_id'] == 'a-baseline-high-steps100-001'
                      and t['instance_id'] == 'django__django-11999')
        self.assertEqual(django['elapsed_seconds'], D('556.822'))
        self.assertEqual((django['start_line'], django['end_line']), (4, 6))
        self.assertEqual(sum(t['kind'] == 'saved_phase_elapsed_metadata' and
                             t['elapsed_seconds'] is not None for t in self.times), 31)
        for row in self.times:
            self.assertFalse(row['additive'])
            self.assertEqual(row['timezone'], 'unspecified')
            if row['elapsed_seconds'] is None:
                self.assertTrue(row['unknown_reason'])
            if row['kind'] == 'grader_container_create_to_removed':
                self.assertTrue(row['status'])
        self.assertIsNone(self.summary['timing']['parallel_wall_time_sum'])
        self.assertIsNone(self.summary['timing']['end_to_end_pipeline_seconds'])
        for row in self.times:
            if row['kind'] == 'saved_controller_check':
                self.assertIsNone(row['elapsed_seconds'])

    def test_xarray_keeps_official_b_unresolved_and_safe_public_assertion(self):
        row = self.summary['xarray_source_equivalence']
        self.assertEqual(row['classification'], 'source_equivalent_index_mode_only')
        self.assertEqual(row['official_selection'], 'B')
        self.assertFalse(row['reselect_A'])
        self.assertEqual(row['logical_model_calls'], 19)
        self.assertEqual(row['official_grading_status'], 'unresolved')
        self.assertTrue(row['hunks_and_blob_ids_identical'])
        self.assertEqual(row['public_failed_assertion']['quote'], 'AssertionError')
        self.assertEqual(row['public_failed_assertion']['assertion_quote'], 'assert unstacked.identical(D)')
        self.assertNotIn('test_output.txt', row['public_failed_assertion']['source'])

    def test_export_only_provenance_and_saved_own_counters(self):
        self.assertTrue(self.summary['boundary']['no_origin_paths_followed'])
        self.assertEqual(len(self.summary['boundary']['selected_runs']), 18)
        for source in self.summary['sources_sha256']:
            self.assertTrue(source == ATTESTATIONS or source.startswith(('evidence/', 'provenance/')))
            self.assertEqual(hashlib.sha256((REPO / source).read_bytes()).hexdigest(),
                             self.summary['sources_sha256'][source])
        for row in self.rows:
            self.assertIsNone(row['sdk_dispatch_reservations'])
            if row['policy_role'] in ('control', 'repeat'):
                self.assertIsNotNone(row['adapter_dispatch_reservations'])
                self.assertIsNotNone(row['adapter_dispatch_errors'])

    def test_report_states_cost_facts_and_scopes_unaccounted_usage_once(self):
        report = render()['report/operations.md']
        main, technical = report.split('## Technical reference', 1)
        self.assertIn('Recorded run prices are the cost ground truth', main)
        self.assertIn('the saved billing rates are accurate', main)
        self.assertIn('selected-run total is **$3.94**', main)
        self.assertIn('**1,904 unique response IDs**', main)
        self.assertIn('accounts for **$2.16**', main)
        self.assertIn('Actual model-API charges for all selected runs were **$0.00**', main)
        self.assertIn('far below the **$100.00** guideline', main)
        self.assertEqual(report.count(
            'Unaccounted requests and usage are excluded from the reported cost analysis.'), 1)
        self.assertIn('Recorded charges are retained in full', main)
        self.assertIn('Controls and repeat repair remain in the cost total', main)
        for value in self.summary['spend']['cohort_known_response_prices_usd'].values():
            self.assertIn(f'| {value:.8f} |', main)
        self.assertNotIn('$3.94140068', report)
        self.assertNotIn('$2.15681867', report)
        for phrase in ('user-provided', 'user-reported', 'user-attested', 'user attestation',
                       'question-tool', 'invoice', 'overspend', 'waiver', 'public written proof',
                       'outstanding external facts', 'missing original', 'failed-dispatch'):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, report.lower())
        for run in self.summary['boundary']['selected_runs']:
            self.assertNotIn(run, main)
        for digest in self.summary['sources_sha256'].values():
            self.assertNotIn(digest, report)
        self.assertNotIn(ATTESTATIONS, main)
        self.assertIn(ATTESTATIONS, technical)
        self.assertIn('[machine audit](../results/operational_audit.json)', technical)

    def test_report_omits_latency_analysis_and_keeps_time_records_in_backmatter(self):
        report = render()['report/operations.md']
        main, technical = report.split('## Technical reference', 1)
        self.assertIn('Latency analysis is omitted.', main)
        for reason in ('Harsh rate limits', 'provider pacing', 'retries', 'tool environment'):
            self.assertIn(reason, main)
        self.assertIn('unrepresentative of algorithm performance', main)
        self.assertIn('time\nrecords only', main)
        self.assertNotIn('Interval kind', main)
        self.assertNotIn('556.822', main)
        self.assertIn('### Operational time records', technical)
        self.assertIn('| container_dispatch_to_task_trajectory_save | 20 | 2 |', technical)
        self.assertIn('not latency analysis', technical)
        self.assertIn('not additive', technical)
        self.assertIn('parallel wall times are\nnever summed', technical)
        self.assertIn('a-baseline-high-steps100-001/minisweagent.log', technical)
        self.assertIn('lines 4–6', technical)
        self.assertIn('**556.822 seconds**', technical)
        self.assertIn('Official B remains selected, 19 repair calls, unresolved.', technical)
        self.assertIn('assert unstacked.identical(D)', technical)

    def test_deterministic_render_and_checked_publication(self):
        content = render()
        self.assertEqual(set(content), set(ARTIFACTS))
        self.assertEqual(content, render())
        for name, value in content.items():
            self.assertEqual((REPO / name).read_bytes(), value.encode('utf-8'))
        self.assertEqual(json.loads(content['results/operational_audit.json'])['spend']
                         ['known_unique_response_price_usd'], '3.94140068')


if __name__ == '__main__':
    unittest.main()
