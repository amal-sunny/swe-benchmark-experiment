"""Offline total-query-budget regressions; one read-only real-evidence build.

Extra caps exercise terminal-query boundaries without rerunning trajectories.
All publication/CLI fixtures live in disposable workspaces, never source inputs.
"""
import contextlib
import csv
from decimal import Decimal as D
import importlib
import importlib.util
import inspect
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))  # Trusted repository only, including under -I.

from study.accounting import EvidenceError
from study.evidence import REPAIR_RUN, SECONDARY_REPAIR_RUN
from study.output import immutable_input_roots

EXPECTED_BUDGETS = (20, 30, 50, 75, 100, 130, 160)
BOUNDARIES = tuple(sorted(set(EXPECTED_BUDGETS + (26, 27, 28, 63, 64, 101))))
EXPECTED_POLICIES = {'baseline', 'baseline_high', 'high_fresh_repair'}
EXPECTED_VIEWS = {'recorded_prefix', 'hypothetical_cache'}
EXPECTED_ARTIFACTS = {
    'budget_accounting.json', 'budget_per_task.csv', 'budget_policies.csv',
    'budget_recorded.svg', 'budget_cache.svg', 'budget_success_by_queries.svg',
}
DJANGO = 'django__django-11001'
XARRAY = 'pydata__xarray-4094'
SYMPY = 'sympy__sympy-18621'
SKLEARN = 'scikit-learn__scikit-learn-13142'


def production_module(name):
    if importlib.util.find_spec(name) is None:
        raise unittest.SkipTest(name + ' not ready; integration pending')
    # An import error inside an existing module is a failure, not a passing skip.
    return importlib.import_module(name)


def existing_input_state():
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns)
            for directory in ('evidence', 'provenance', 'results')
            for p in (REPO / directory).rglob('*') if p.is_file()}


def workspace_snapshot(root):
    return {str(p.relative_to(root)): (p.lstat().st_mtime_ns, p.lstat().st_ino,
                                      p.read_bytes() if p.is_file() else None)
            for p in root.rglob('*')}


class BudgetContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = production_module('study.budgets')

    def test_public_default_is_the_total_budget_grid_not_100_per_stage(self):
        self.assertEqual(self.module.BUDGETS, EXPECTED_BUDGETS)
        signature = inspect.signature(self.module.build_budget_analysis)
        self.assertEqual(signature.parameters['budgets'].default, EXPECTED_BUDGETS)
        self.assertIsNone(signature.parameters['grader'].default)
        self.assertIs(signature.parameters['check_expected'].default, True)

    def test_invalid_empty_nonpositive_and_duplicate_budgets_fail_before_io(self):
        for budgets in ((), (0,), (-1,), (20, 20), (30, 20, 30)):
            with self.subTest(budgets=budgets), \
                    patch.object(Path, 'read_bytes', side_effect=AssertionError('validation must precede evidence reads')), \
                    self.assertRaises(EvidenceError):
                self.module.build_budget_analysis(REPO / 'tests' / 'SYNTHETIC-missing', budgets=budgets)

    def test_boolean_fractional_nonfinite_and_string_budgets_are_not_queries(self):
        for value in (True, False, 20.0, 1.5, float('nan'), float('inf'), '20', None):
            with self.subTest(value=value), \
                    patch.object(Path, 'read_bytes', side_effect=AssertionError('validation must precede evidence reads')), \
                    self.assertRaises(EvidenceError):
                self.module.build_budget_analysis(REPO / 'tests' / 'SYNTHETIC-missing', budgets=(value,))


class BudgetRealEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = production_module('study.budgets')
        before = existing_input_state()
        cls.addClassCleanup(lambda: cls.assert_inputs_unchanged(before))
        with patch.object(Path, 'write_text', side_effect=AssertionError('analysis must be read-only')), \
                patch.object(Path, 'write_bytes', side_effect=AssertionError('analysis must be read-only')):
            cls.built = cls.module.build_budget_analysis(REPO / 'evidence', budgets=BOUNDARIES)
            cls.accounting, cls.tasks, cls.policies = cls.built
            if importlib.util.find_spec('study.budget_output') is not None:
                output = production_module('study.budget_output')
                with patch.object(output, 'build_budget_analysis', return_value=cls.built) as build:
                    cls.rendered = output.render_results(REPO / 'evidence', budgets=BOUNDARIES)
                build.assert_called_once_with(REPO / 'evidence', None, BOUNDARIES, True)
            else:
                cls.rendered = None
        cls.by_task = {(r['view'], r['budget'], r['policy'], r['instance_id']): r for r in cls.tasks}
        cls.by_policy = {(r['view'], r['budget'], r['policy']): r for r in cls.policies}
        cls.phases = {(r['budget'], r['policy'], r['instance_id'], r['stage']): r
                      for r in cls.accounting['phase_prefixes']}

    @classmethod
    def assert_inputs_unchanged(cls, before):
        if existing_input_state() != before:
            raise AssertionError('source evidence, provenance or published results changed')

    def task(self, budget, instance=DJANGO, policy='high_fresh_repair', view='recorded_prefix'):
        return self.by_task[view, budget, policy, instance]

    def phase(self, budget, instance, stage, policy='high_fresh_repair'):
        return self.phases[budget, policy, instance, stage]

    def assert_money(self, actual, expected):
        self.assertEqual(actual.quantize(D('0.00000001')), D(expected))

    def require_rendered(self):
        if self.rendered is None:
            self.skipTest('study.budget_output not ready; output integration pending')
        return self.rendered

    def test_grid_uses_all_three_policies_both_views_and_ten_task_denominators(self):
        self.assertEqual(self.accounting['budgets'], list(BOUNDARIES))
        self.assertEqual(set(self.accounting['views']), EXPECTED_VIEWS)
        self.assertEqual(self.accounting['cohort_denominator'], 10)
        self.assertEqual(len(self.policies), len(BOUNDARIES) * 3 * 2)
        self.assertEqual(len(self.tasks), len(self.policies) * 10)
        self.assertEqual(len(self.by_task), len(self.tasks))
        self.assertEqual(len(self.by_policy), len(self.policies))
        self.assertEqual({r['policy'] for r in self.policies}, EXPECTED_POLICIES)
        for row in self.policies:
            with self.subTest(key=(row['view'], row['budget'], row['policy'])):
                rows = [self.task(row['budget'], i, row['policy'], row['view'])
                        for i in self.accounting['selected_baseline_attempts']]
                self.assertEqual(len(rows), 10)
                self.assertEqual(row['denominator'], 10)
                self.assertEqual(row['resolved'], sum(r['resolved'] for r in rows))
                self.assertEqual(row['resolved_rate'], row['resolved'] / 10)

    def test_total_queries_include_A_review_repair_and_never_exceed_B(self):
        for row in self.tasks:
            with self.subTest(key=(row['view'], row['budget'], row['policy'], row['instance_id'])):
                queries = row['A_queries'] + row['review_queries'] + row['repair_queries']
                self.assertEqual(row['logical_model_calls'], queries)
                self.assertLessEqual(queries, row['budget'])
                self.assertLessEqual(row['A_queries'], min(row['budget'], 100))
                self.assertLessEqual(row['review_queries'], 30)
                self.assertLessEqual(row['repair_queries'], 30)
                self.assertEqual(row['provider_responses'], queries)
                self.assertEqual(row['unobserved_query_responses'], 0)
        for row in self.policies:
            rows = [t for t in self.tasks if (t['view'], t['budget'], t['policy']) ==
                    (row['view'], row['budget'], row['policy'])]
            self.assertEqual(row['logical_model_calls'], sum(t['logical_model_calls'] for t in rows))

    def test_baseline_known_prefix_costs_and_successes(self):
        expected = {20: (0, '.28881455'), 30: (1, '.44821998'),
                    50: (4, '.64786365'), 75: (4, '.79486857'),
                    100: (5, '.88503415')}
        for budget, (resolved, cost) in expected.items():
            for view in EXPECTED_VIEWS:
                with self.subTest(budget=budget, view=view):
                    row = self.by_policy[view, budget, 'baseline']
                    self.assertEqual(row['resolved'], resolved)
                    self.assert_money(row['plot_cost_usd'], cost)
                    self.assertEqual((row['review_queries'], row['repair_queries']), (0, 0))

    def test_high_baseline_known_prefix_costs_and_successes(self):
        for budget, resolved, cost in ((50, 6, '1.18215647'), (75, 9, '1.20039221')):
            for view in EXPECTED_VIEWS:
                with self.subTest(budget=budget, view=view):
                    row = self.by_policy[view, budget, 'baseline_high']
                    self.assertEqual(row['resolved'], resolved)
                    self.assert_money(row['plot_cost_usd'], cost)

    def test_formaterrors_are_charged_in_first100_query_order(self):
        row = self.task(100, SKLEARN, 'baseline')
        self.assertEqual((row['logical_model_calls'], row['provider_responses'],
                          row['assistant_responses'], row['format_error_responses']), (100, 100, 97, 3))
        self.assert_money(row['known_cost_subtotal_usd'], '.12955756')
        self.assertEqual(row['selected'], 'DNF')
        self.assertEqual(row['grading_status'], 'DNF')
        self.assertIsNone(row['selected_patch_sha256'])

    def test_terminal_query_at_exact_budget_is_allowed(self):
        before = self.task(26, DJANGO, 'baseline')
        exact = self.task(27, DJANGO, 'baseline')
        self.assertEqual((before['selected'], before['A_finished']), ('DNF', False))
        self.assertEqual((exact['selected'], exact['A_finished']), ('A', True))
        self.assertEqual(exact['logical_model_calls'], 27)
        self.assertEqual(exact['selected_patch_sha256'], exact['A_sha256'])
        self.assertEqual(self.task(63, XARRAY, 'baseline')['selected'], 'A')
        self.assertEqual(self.task(27, DJANGO, 'baseline_high')['selected'], 'DNF')
        self.assertEqual(self.task(28, DJANGO, 'baseline_high')['selected'], 'A')

    def test_no_intermediate_patch_receives_a_terminal_grade(self):
        for row in self.tasks:
            if not row['A_finished']:
                with self.subTest(budget=row['budget'], instance=row['instance_id'], policy=row['policy']):
                    self.assertEqual(row['selected'], 'DNF')
                    self.assertEqual(row['grading_status'], 'DNF')
                    self.assertFalse(row['resolved'])
                    self.assertIsNone(row['selected_patch_sha256'])
            elif row['selected'] == 'A':
                self.assertEqual(row['selected_patch_sha256'], row['A_sha256'])

    def test_A_stage_stays_capped_at100_when_total_B_is160(self):
        for instance in (SYMPY, SKLEARN):
            row = self.task(160, instance)
            self.assertEqual((row['A_queries'], row['review_queries'], row['repair_queries']), (100, 0, 0))
            self.assertEqual(row['selected'], 'DNF')
            self.assertFalse(row['review_eligible'])
        self.assertEqual(self.by_policy['recorded_prefix', 160, 'baseline']['logical_model_calls'], 556)

    def test_DNF_tasks_never_consume_review_or_repair_queries(self):
        for row in self.tasks:
            if row['selected'] == 'DNF':
                self.assertFalse(row['review_eligible'])
                self.assertEqual((row['review_queries'], row['repair_queries']), (0, 0))
                self.assertFalse(row['accepted_review'])
        row = self.task(27)
        self.assertEqual((row['A_queries'], row['review_queries'], row['selected']), (27, 0, 'A'))

    def test_incomplete_review_keeps_A_and_charges_consumed_prefix(self):
        row = self.task(28)
        self.assertEqual((row['A_queries'], row['review_queries'], row['repair_queries']), (27, 1, 0))
        self.assertEqual(row['selected'], 'A')
        self.assertFalse(row['review_finished'])
        self.assertFalse(row['accepted_review'])
        self.assertEqual(row['selected_patch_sha256'], row['A_sha256'])
        review_cost = self.phase(28, DJANGO, 'review')['known_cost_subtotal_usd']
        self.assertGreater(review_cost, 0)
        self.assertEqual(row['known_cost_subtotal_usd'],
                         self.task(27, DJANGO, 'baseline')['known_cost_subtotal_usd'] + review_cost)

    def test_django_incomplete_repair_at63_keeps_A_but_charges_eight_queries(self):
        row = self.task(63)
        self.assertEqual((row['A_queries'], row['review_queries'], row['repair_queries']), (27, 28, 8))
        self.assertTrue(row['review_finished'])
        self.assertTrue(row['accepted_review'])
        self.assertFalse(row['repair_finished'])
        self.assertEqual((row['selected'], row['grading_status']), ('A', 'unresolved'))
        self.assertEqual(row['selected_patch_sha256'], row['A_sha256'])
        self.assertGreater(self.phase(63, DJANGO, 'repair')['known_cost_subtotal_usd'], 0)
        self.assertEqual(row['known_cost_subtotal_usd'],
                         sum((self.phase(63, DJANGO, stage)['known_cost_subtotal_usd']
                              for stage in ('A', 'review', 'repair')), D(0)))

    def test_django_complete_repair_at64_selects_resolved_B(self):
        row = self.task(64)
        self.assertEqual((row['A_queries'], row['review_queries'], row['repair_queries']), (27, 28, 9))
        self.assertEqual(row['logical_model_calls'], 64)
        self.assertTrue(row['repair_finished'])
        self.assertEqual((row['selected'], row['grading_status'], row['resolved']), ('B', 'resolved', True))
        self.assertNotEqual(row['selected_patch_sha256'], row['A_sha256'])

    def test_xarray_budget100_charges18_repair_queries_and_falls_back_to_A(self):
        row = self.task(100, XARRAY)
        self.assertEqual((row['A_queries'], row['review_queries'], row['repair_queries']), (63, 19, 18))
        self.assertEqual(row['logical_model_calls'], 100)
        self.assertFalse(row['repair_finished'])
        self.assertEqual(row['selected'], 'A')
        self.assertEqual(row['selected_patch_sha256'], row['A_sha256'])
        repair = self.phase(100, XARRAY, 'repair')
        self.assertEqual(repair['provider_responses'], 18)
        self.assertGreater(repair['known_cost_subtotal_usd'], 0)
        self.assertLess(repair['known_cost_subtotal_usd'],
                        self.phase(101, XARRAY, 'repair')['known_cost_subtotal_usd'])

    def test_xarray_complete_B_is_selected_even_when_its_grade_is_bad(self):
        for budget in (101, 130, 160):
            with self.subTest(budget=budget):
                row = self.task(budget, XARRAY)
                self.assertEqual((row['A_queries'], row['review_queries'], row['repair_queries']), (63, 19, 19))
                self.assertEqual(row['logical_model_calls'], 101)
                self.assertTrue(row['repair_finished'])
                self.assertEqual((row['selected'], row['grading_status'], row['resolved']), ('B', 'unresolved', False))
                self.assertNotEqual(row['selected_patch_sha256'], row['A_sha256'])

    def test_cache_changes_neither_patch_selection_outcome_queries_nor_recorded_usage(self):
        fields = ('selected', 'selected_patch_sha256', 'grading_status', 'resolved',
                  'A_queries', 'review_queries', 'repair_queries', 'logical_model_calls',
                  'known_cost_subtotal_usd', 'prompt_tokens', 'cached_tokens',
                  'completion_tokens', 'reasoning_tokens')
        for row in self.tasks:
            if row['view'] != 'recorded_prefix':
                continue
            cached = self.task(row['budget'], row['instance_id'], row['policy'], 'hypothetical_cache')
            self.assertEqual({k: row[k] for k in fields}, {k: cached[k] for k in fields})
            self.assertEqual(row['modeled_discount_usd'], 0)
            self.assertIsNone(row['modeled_known_cost_subtotal_usd'])
            if not row['repair_queries']:
                self.assertEqual(cached['modeled_discount_usd'], 0)
                self.assertEqual(cached['plot_cost_usd'], row['plot_cost_usd'])

    def test_full_pipeline160_matches_739_calls_six_successes_and_both_prices(self):
        for view, cost in (('recorded_prefix', '1.28979864'), ('hypothetical_cache', '1.27899000')):
            row = self.by_policy[view, 160, 'high_fresh_repair']
            self.assertEqual((row['logical_model_calls'], row['resolved'], row['denominator']), (739, 6, 10))
            self.assertEqual(row['selected_B'], 2)
            self.assert_money(row['plot_cost_usd'], cost)
        self.assertEqual(self.by_policy['recorded_prefix', 100, 'high_fresh_repair']['logical_model_calls'], 738)

    def test_cache_discount_applies_only_to_consumed_primary_repair_prefixes(self):
        caches = {(r['budget'], r['instance_id']): r
                  for r in self.accounting['hypothetical_cache']['tasks']}
        for (budget, instance), cache in caches.items():
            row = self.task(budget, instance, view='hypothetical_cache')
            self.assertEqual(len(cache['responses']), row['repair_queries'])
            self.assertEqual(cache['eligible_final_A_prompt_tokens'], {DJANGO: 7498, XARRAY: 27210}[instance])
            self.assertEqual(row['modeled_discount_usd'], sum((r['discount_usd'] for r in cache['responses']), D(0)))
            for response in cache['responses']:
                p, c, e = (response[k] for k in ('prompt_tokens', 'effective_cached_tokens', 'eligible_final_A_prompt_tokens'))
                self.assertEqual(response['additional_cache_hit_tokens'], min(p - c, max(0, e - c)))
        self.assertEqual(len(caches[100, XARRAY]['responses']), 18)
        self.assertEqual(caches[100, XARRAY]['responses'], caches[101, XARRAY]['responses'][:18])
        terminal = caches[101, XARRAY]['responses'][-1]
        # Independent archived metadata: query 19 already caches 36,169 tokens,
        # more than E=27,210. Consuming another query need not add a discount.
        self.assertEqual(terminal['effective_cached_tokens'], 36169)
        self.assertEqual(terminal['additional_cache_hit_tokens'], 0)
        self.assertEqual(caches[101, XARRAY]['discount_usd'] - caches[100, XARRAY]['discount_usd'],
                         terminal['discount_usd'])
        self.assertEqual(len(caches[63, DJANGO]['responses']), 8)
        self.assertNotIn((28, DJANGO), caches)  # Incomplete review has no repair discount.
        self.assert_money(self.by_policy['hypothetical_cache', 160, 'high_fresh_repair']['modeled_discount_usd'], '.01080864')

    def test_no_secondary_repeat_or_retained_primary_history_is_merged_into_costs(self):
        self.assertEqual(self.accounting['selected_primary_repair_run'], REPAIR_RUN)
        self.assertEqual(set(self.accounting['accepted_repair_ids']), {DJANGO, XARRAY})
        self.assertFalse(any(SECONDARY_REPAIR_RUN in path for path in self.accounting['evidence_sha256']))
        repair_rows = [r for r in self.accounting['phase_prefixes'] if
                       r['budget'] == 160 and r['policy'] == 'high_fresh_repair' and r['stage'] == 'repair']
        self.assertEqual(sum(r['logical_model_calls'] for r in repair_rows), 28)
        self.assert_money(sum((r['known_cost_subtotal_usd'] for r in repair_rows), D(0)), '.06665355')
        self.assertTrue(all(REPAIR_RUN in r['source'] for r in repair_rows if r['logical_model_calls']))

    def test_unknown_invoice_reasoning_cache_and_latency_are_not_invented(self):
        for row in self.tasks + self.policies:
            self.assertIsNone(row['billing_cost_usd'])
            self.assertIsNone(row['elapsed_seconds'])
            self.assertIsNone(row['per_call_latency_seconds'])
            self.assertEqual(row['failed_dispatch_billing'], 'unknown')
        row = self.task(100, SKLEARN, 'baseline')
        self.assertIsNone(row['cached_tokens'])
        self.assertIsNone(row['reasoning_tokens'])
        self.assertGreater(row['cache_zero_inferred_responses'], 0)

    def test_exact_six_new_artifacts_have_valid_svg_and_faithful_money_csv_json(self):
        output = production_module('study.budget_output')
        rendered = self.require_rendered()
        self.assertEqual(set(output.ARTIFACTS), EXPECTED_ARTIFACTS)
        self.assertEqual(set(rendered), EXPECTED_ARTIFACTS)
        self.assertTrue(all(isinstance(text, str) for text in rendered.values()))
        for name in ('budget_recorded.svg', 'budget_cache.svg', 'budget_success_by_queries.svg'):
            svg = ET.fromstring(rendered[name])
            self.assertEqual(svg.tag, '{http://www.w3.org/2000/svg}svg')
            points = svg.findall('.//{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}title')
            # Identical cost/outcome points may share a marker and list all caps.
            # Require every policy/cap identity exactly once, not overplotted SVG nodes.
            identities = []
            for point in points:
                caps, label = point.text.split('; ')[:2]
                identities.extend((label, int(cap)) for cap in caps.removeprefix('B=').split(','))
            self.assertCountEqual(identities, [(self.module.LABELS[policy], budget)
                                              for policy in EXPECTED_POLICIES for budget in BOUNDARIES])
        policies = {(r['view'], int(r['budget']), r['policy']): r for r in
                    csv.DictReader(io.StringIO(rendered['budget_policies.csv']))}
        self.assertEqual(policies['recorded_prefix', 160, 'high_fresh_repair']['plot_cost_usd'], '1.28979864')
        self.assertEqual(policies['hypothetical_cache', 160, 'high_fresh_repair']['plot_cost_usd'], '1.27899000')
        tasks = list(csv.DictReader(io.StringIO(rendered['budget_per_task.csv'])))
        self.assertEqual(len(tasks), len(self.tasks))
        self.assertTrue(all(r['billing_cost_usd'] == '' for r in tasks))
        decoded = json.loads(rendered['budget_accounting.json'])
        self.assertEqual(decoded['budgets'], list(BOUNDARIES))
        self.assertIsNone(decoded['per_task'][0]['billing_cost_usd'])

    def test_cli_check_is_read_only_for_matching_and_stale_workspace_results(self):
        cli = production_module('tools.analyze_budgets')
        rendered = self.require_rendered()
        with tempfile.TemporaryDirectory(prefix='.test-budgets-', dir=REPO / 'tests') as directory:
            root = Path(directory)
            for name, text in rendered.items():
                (root / name).write_text(text, encoding='utf-8')
            for stale in (False, True):
                if stale:
                    (root / 'budget_recorded.svg').write_text('SYNTHETIC stale', encoding='utf-8')
                before = workspace_snapshot(root)
                with patch.object(cli, 'render_results', return_value=rendered), \
                        patch.object(cli, 'publish_results') as publish, \
                        patch.object(Path, 'write_text', side_effect=AssertionError('--check wrote text')), \
                        patch.object(Path, 'write_bytes', side_effect=AssertionError('--check wrote bytes')), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    status = cli.main(['--check', '--output', str(root)])
                self.assertEqual(status, int(stale))
                publish.assert_not_called()
                self.assertEqual(workspace_snapshot(root), before)

    def test_publication_rejects_source_evidence_overwrites_including_symlink_alias(self):
        output = production_module('study.budget_output')
        rendered = self.require_rendered()
        with tempfile.TemporaryDirectory(prefix='.test-budgets-', dir=REPO / 'tests') as directory:
            root = Path(directory)
            evidence, grader = root / 'inputs' / 'evidence', root / 'grader'
            historical = evidence / 'runs' / 'native' / 'execution-001' / 'task'
            historical.mkdir(parents=True)
            grader.mkdir()
            (historical / 'accounting.json').write_text('SYNTHETIC immutable input', encoding='utf-8')
            alias = root / 'input-alias'
            alias.symlink_to(historical, target_is_directory=True)
            roots = immutable_input_roots(evidence, grader)
            for destination in (historical, historical / 'new', grader, alias,
                                evidence.parent / 'provenance', evidence.parent / 'implementation'):
                with self.subTest(destination=destination):
                    before = workspace_snapshot(root)
                    with patch.object(Path, 'mkdir', side_effect=AssertionError('rejected output created directory')), \
                            self.assertRaises(EvidenceError):
                        output.publish_results(rendered, destination, protected_roots=roots)
                    self.assertEqual(workspace_snapshot(root), before)


if __name__ == '__main__':
    unittest.main()
