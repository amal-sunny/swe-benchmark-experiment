"""Read-only integration: exactly one real-evidence build for this entire class."""
import csv
from decimal import Decimal as D
import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.analysis import VIEWS, build_analysis
from study.evidence import REPAIR_RUN, SECONDARY_REPAIR_RUN
from study.output import ARTIFACTS, render_results


def existing_artifact_state():
    paths = [p for directory in ('evidence', 'results', 'provenance')
             for p in (REPO / directory).rglob('*') if p.is_file()]
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in paths}


class RealEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        before = existing_artifact_state()
        cls.addClassCleanup(lambda: cls.assert_existing_unchanged(before))
        # Guard public write paths as well as checking existing evidence/results.
        with patch.object(Path, 'write_text', side_effect=AssertionError('analysis must be read-only')), \
                patch.object(Path, 'write_bytes', side_effect=AssertionError('analysis must be read-only')):
            cls.built = build_analysis(REPO / 'evidence')
            cls.accounting, cls.tasks, cls.policies = cls.built
            # Exercise the real renderer without a second expensive evidence build.
            with patch('study.output.build_analysis', return_value=cls.built) as build:
                cls.rendered = render_results(REPO / 'evidence')
                build.assert_called_once_with(REPO / 'evidence', None, True)
        cls.by_policy = {(p['view'], p['policy']): p for p in cls.policies}
        cls.by_task = {(p['selection'], p['instance_id']): p for p in cls.tasks}

    @classmethod
    def assert_existing_unchanged(cls, before):
        if existing_artifact_state() != before:
            raise AssertionError('existing evidence, provenance or published results changed')

    def assert_money(self, actual, expected):
        self.assertEqual(actual.quantize(D('0.00000001')), D(expected))

    def test_recorded_normalized_and_cache_prices_stay_in_separate_views(self):
        expected = {'recorded': '2.15681867', 'normalized100': '1.28979864',
                    'hypothetical_cache': '1.27899000'}
        csv_rows = {(r['view'], r['policy']): r for r in
                    csv.DictReader(io.StringIO(self.rendered['policies.csv']))}
        for view, cost in expected.items():
            with self.subTest(view=view):
                row = self.by_policy[view, 'high_fresh_repair']
                self.assert_money(row['plot_cost_usd'], cost)
                self.assertEqual(csv_rows[view, 'high_fresh_repair']['plot_cost_usd'], cost)
                if view != 'hypothetical_cache':
                    self.assertIsNone(row['modeled_known_cost_subtotal_usd'])
                    self.assertEqual(row['modeled_discount_usd'], 0)
        cached = self.by_policy['hypothetical_cache', 'high_fresh_repair']
        self.assert_money(cached['known_cost_subtotal_usd'], '1.28979864')
        self.assert_money(cached['modeled_discount_usd'], '0.01080864')
        self.assertNotEqual(cached['plot_cost_usd'].quantize(D('0.00000001')), D('1.26725337'))
        cache = self.accounting['hypothetical_cache']
        self.assert_money(cache['modeled_repair_cost_usd'], '0.05584491')
        self.assertEqual({i: t['eligible_final_A_prompt_tokens'] for i, t in cache['tasks'].items()},
                         {'django__django-11001': 7498, 'pydata__xarray-4094': 27210})
        for task in cache['tasks'].values():
            for response in task['responses']:
                p = response['prompt_tokens']
                c = response['effective_cached_tokens']
                e = response['eligible_final_A_prompt_tokens']
                self.assertEqual(response['additional_cache_hit_tokens'], min(p - c, max(0, e - c)))
        self.assertEqual(self.by_policy['normalized100', 'high_fresh_repair']['logical_model_calls'], 739)

    def test_all_policies_use_ten_task_denominator_with_5_6_9_observed_outcomes(self):
        expected = {'baseline': 5, 'baseline_high': 9, 'minimal_fresh': 5,
                    'high_fresh_repair': 6, 'high_history': None}
        self.assertEqual(self.accounting['cohort_denominator'], 10)
        self.assertEqual(len(self.policies), 15)
        for view in VIEWS:
            for policy, resolved in expected.items():
                with self.subTest(view=view, policy=policy):
                    row = self.by_policy[view, policy]
                    self.assertEqual(row['denominator'], 10)
                    self.assertEqual(row['resolved'], resolved)
                    self.assertEqual(row['resolved_rate'], None if resolved is None else resolved / 10)
        eligibility = self.accounting['review_eligibility']
        self.assertEqual(len(eligibility['recorded']), 9)
        self.assertEqual(len(eligibility['normalized100']), 8)
        self.assertEqual(set(eligibility['recorded']) - set(eligibility['normalized100']),
                         {'sympy__sympy-18621'})
        self.assertEqual(self.accounting['self_checks'], 'passed')

    def test_primary_repair_and_secondary_repeat_are_never_added_together(self):
        self.assertEqual(self.accounting['selected_primary_repair_run'], REPAIR_RUN)
        self.assertEqual(self.accounting['secondary_repeat_not_in_main_policy'], SECONDARY_REPAIR_RUN)
        groups = self.accounting['phase_groups']
        self.assertEqual(groups['repair_primary']['logical_model_calls'], 28)
        self.assert_money(groups['repair_primary']['known_cost_subtotal_usd'], '0.06665355')
        self.assertGreater(groups['repair_secondary_repeat']['known_cost_subtotal_usd'], 0)
        for selection, run in (('repair_primary', REPAIR_RUN),
                               ('repair_secondary_repeat', SECONDARY_REPAIR_RUN)):
            rows = [r for r in self.tasks if r['selection'] == selection]
            self.assertEqual(len(rows), 2)
            self.assertEqual({r['run_id'] for r in rows}, {run})
        for row in self.policies:
            names = row['phase_groups'].split(';')
            self.assertNotIn('repair_secondary_repeat', names)
            self.assert_money(row['known_cost_subtotal_usd'],
                              str(sum(groups[n]['known_cost_subtotal_usd'] for n in names)
                                  .quantize(D('0.00000001'))))
            if row['policy'] == 'high_fresh_repair':
                self.assertEqual(names.count('repair_primary'), 1)

    def test_real_terminal439_and_formaterrors_have_complete_safe_cap100(self):
        instance = 'scikit-learn__scikit-learn-13142'
        full = self.by_task['baseline_full', instance]
        capped = self.by_task['baseline_cap100', instance]
        self.assertEqual((full['logical_model_calls'], full['provider_responses'],
                          full['unobserved_query_responses']), (439, 438, 1))
        self.assertEqual((capped['logical_model_calls'], capped['provider_responses'],
                          capped['unobserved_query_responses']), (100, 100, 0))
        self.assertEqual(capped['assistant_responses'], 97)
        self.assertEqual(capped['format_error_responses'], 3)
        self.assertEqual(capped['grading_status'], 'DNF_at_100_queries')
        self.assertFalse(capped['patch_nonempty'])
        self.assertIsNone(capped['patch_sha256'])
        self.assertIsNone(capped['elapsed_seconds'])
        self.assertIsNone(full['billing_cost_usd'])
        self.assertEqual(full['failed_dispatch_billing'], 'unknown')

    def test_unknown_history_metadata_and_missing_attempts_survive_all_formats(self):
        self.assertEqual(set(self.rendered), set(ARTIFACTS))
        decoded = json.loads(self.rendered['accounting.json'])
        history = decoded['outcomes']['high_history']
        self.assertEqual(len(history), 10)
        self.assertTrue(all(value is None for value in history.values()))
        attempts = decoded['unknown_original_failed_attempts']
        self.assertEqual({r['instance_id'] for r in attempts},
                         {'pydata__xarray-4094', 'astropy__astropy-12907'})
        for row in attempts:
            self.assertFalse(row['selected'])
            self.assertIsNone(row['cost_usd'])
            self.assertIsNone(row['known_cost_subtotal_usd'])
        baseline = decoded['phase_groups']['baseline_full']
        self.assertIsNone(baseline['cached_tokens'])
        self.assertIsNone(baseline['reasoning_tokens'])
        self.assertGreater(baseline['cache_zero_inferred_responses'], 0)
        for row in csv.DictReader(io.StringIO(self.rendered['policies.csv'])):
            self.assertEqual(row['billing_cost_usd'], '')
            if row['policy'] == 'high_history':
                self.assertEqual(row['resolved'], '')
                self.assertEqual(row['resolved_rate'], '')
                self.assertEqual(row['plotted'], 'false')
                self.assertEqual(row['outcome_status'], 'unknown_final_outcome_no_repair_B')
        for view in VIEWS:
            row = self.by_policy[view, 'high_history']
            self.assertIsNone(row['resolved'])
            self.assertFalse(row['plotted'])
            suffix = 'full' if view == 'recorded' else 'cap100'
            baseline_group = 'baseline_full' if view == 'recorded' else 'baseline_cap100'
            self.assertEqual(row['phase_groups'], baseline_group + ';high_history_' + suffix)
            self.assertNotIn('high_history', self.accounting['frontiers'][view])
            svg = ET.fromstring(self.rendered[view + '.svg'])
            points = svg.findall('.//{http://www.w3.org/2000/svg}g[@role="img"]')
            self.assertEqual(len(points), 4)
            self.assertTrue(all('High history' not in p.attrib['aria-label'] for p in points))
        # Every consumed portable source must still match the read-only build.
        for relative, expected in self.accounting['evidence_sha256'].items():
            with self.subTest(source=relative):
                self.assertEqual(hashlib.sha256((REPO / relative).read_bytes()).hexdigest(), expected)


if __name__ == '__main__':
    unittest.main()
