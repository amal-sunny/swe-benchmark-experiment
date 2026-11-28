"""Offline unit tests; synthetic files live only in disposable workspace trees."""
from decimal import Decimal as D
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))  # Only this trusted repository, including under -I.

from study.accounting import (
    EvidenceError, Rates, Response, model_repair_cache, summarize,
    trajectory_responses,
)
from study.analysis import aggregate, pareto_frontier
from study.evidence import (
    EvidenceStore, Phase, cap_baseline, load_native_phase, sha256,
)

RATES = Rates(D('2'), D('0.5'), D('8'))


def response_record(prompt=100, cached=0, output=10, reasoning=3):
    usage = {'prompt_tokens': prompt, 'completion_tokens': output}
    if cached is not None:
        usage['prompt_tokens_details'] = {'cached_tokens': cached}
    if reasoning is not None:
        usage['completion_tokens_details'] = {'reasoning_tokens': reasoning}
    cost = RATES.price(prompt, cached or 0, output)
    return {'usage': usage, 'cost_usd': float(cost), 'cost_known': True}


def response(**kwargs):
    return Response.from_record(response_record(**kwargs))


def phase(responses, calls=None, patch='synthetic A patch'):
    return Phase('SYNTHETIC-task', 'baseline', 'synthetic-run', responses,
                 len(responses) if calls is None else calls,
                 'evidence/runs/synthetic.json', patch, 'Submitted')


class ResponseAccountingTests(unittest.TestCase):
    def test_nonzero_cache_and_inclusive_reasoning_are_not_double_charged(self):
        r = response(prompt=1000, cached=400, output=200, reasoning=150)
        self.assertEqual(r.cost_usd, D('0.003'))
        self.assertEqual(RATES.reconcile(r).effective_cached_tokens, 400)
        totals = summarize([r])
        self.assertEqual(totals['prompt_tokens'], 1000)
        self.assertEqual(totals['completion_tokens'], 200)
        self.assertEqual(totals['reasoning_tokens'], 150)
        self.assertEqual(totals['response_cost_usd'], D('0.003'))
        self.assertNotEqual(r.cost_usd, RATES.price(1000, 400, 350))

    def test_missing_metadata_and_unpriced_responses_remain_unknown(self):
        unknown = Response.from_record({'usage': {}, 'cost_usd': 99, 'cost_known': False})
        partial = response(cached=None, reasoning=None)
        totals = summarize([unknown, partial])
        for key in ('prompt_tokens', 'cached_tokens', 'effective_cached_tokens',
                    'completion_tokens', 'reasoning_tokens', 'response_cost_usd'):
            with self.subTest(key=key):
                self.assertIsNone(totals[key])
        self.assertFalse(totals['reasoning_usage_complete'])
        self.assertEqual(totals['unknown_response_costs'], 1)
        self.assertEqual(totals['known_reasoning_tokens_subtotal'], 0)
        self.assertEqual(totals['known_cost_subtotal_usd'], partial.cost_usd)

    def test_only_price_consistent_missing_cache_can_infer_effective_zero(self):
        cold = RATES.reconcile(response(cached=None))
        self.assertIsNone(cold.cached_tokens)
        self.assertEqual(cold.effective_cached_tokens, 0)
        self.assertTrue(cold.cache_zero_inferred)
        totals = summarize([cold])
        self.assertIsNone(totals['cached_tokens'])
        self.assertEqual(totals['effective_cached_tokens'], 0)
        self.assertEqual(totals['cache_zero_inferred_responses'], 1)
        for cost_known, price in ((True, 0.00025), (False, 0.00028)):
            with self.subTest(cost_known=cost_known, price=price):
                record = response_record(cached=None)
                record.update(cost_known=cost_known, cost_usd=price)
                unknown = RATES.reconcile(Response.from_record(record))
                self.assertIsNone(unknown.effective_cached_tokens)
                self.assertFalse(unknown.cache_zero_inferred)
                with self.assertRaises(EvidenceError):
                    model_repair_cache([unknown], 80, RATES)

    def test_rates_inferred_from_three_independent_recorded_prices(self):
        rows = [response(prompt=100, cached=0, output=0, reasoning=0),
                response(prompt=200, cached=0, output=0, reasoning=0),
                response(prompt=100, cached=100, output=0, reasoning=0),
                response(prompt=0, cached=0, output=100, reasoning=50)]
        self.assertEqual(Rates.infer(rows), RATES)
        with self.assertRaises(EvidenceError):
            Rates.infer(rows[:2])

    def test_invalid_usage_cost_and_conflicting_fields_fail_closed(self):
        mutations = [
            {'prompt_tokens': -1}, {'prompt_tokens': True},
            {'prompt_tokens': 1.5}, {'completion_tokens': -1},
            {'prompt_tokens': float('nan')}, {'completion_tokens': float('inf')},
            {'cached_tokens': 101}, {'reasoning_tokens': 11},
            {'cached_tokens': 1, 'cache_read_input_tokens': 2},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                record = response_record()
                record['usage'].update(mutation)
                with self.assertRaises(EvidenceError):
                    Response.from_record(record)
        record = response_record()
        record['cost_usd'] = -0.01
        with self.assertRaises(EvidenceError):
            Response.from_record(record)

    def test_known_cache_with_inconsistent_recorded_price_is_rejected(self):
        record = response_record(cached=20)
        record['cost_usd'] += 0.001
        with self.assertRaisesRegex(EvidenceError, 'price reconciliation'):
            RATES.reconcile(Response.from_record(record))

    def test_repair_cache_subtracts_only_additional_eligible_hits(self):
        rows = [response(cached=20), response(cached=90),
                response(prompt=50, cached=10)]
        modeled = model_repair_cache(rows, 80, RATES)
        self.assertEqual([r['additional_cache_hit_tokens'] for r in modeled['responses']],
                         [60, 0, 40])
        self.assertEqual(modeled['discount_usd'], D('0.00015'))
        self.assertEqual(modeled['modeled_cost_usd'], D('0.000410'))
        for raw, row in zip(rows, modeled['responses']):
            hits = raw.cached_tokens + row['additional_cache_hit_tokens']
            self.assertEqual(row['modeled_cost_usd'],
                             RATES.price(raw.prompt_tokens, hits, raw.completion_tokens))
        self.assertEqual(model_repair_cache(rows, 0, RATES)['discount_usd'], 0)
        for eligible in (None, -1):
            with self.subTest(eligible=eligible), self.assertRaises(EvidenceError):
                model_repair_cache(rows, eligible, RATES)


class QueryPrefixTests(unittest.TestCase):
    def test_user_formaterror_response_is_counted_in_order_before_cap100(self):
        messages = [{'role': 'system', 'content': 'synthetic instructions'},
                    {'role': 'user', 'content': 'not a provider response'}]
        for index in range(102):
            record = response_record()
            messages.append({'role': 'user' if index == 99 else 'assistant',
                             'extra': {'response': {'id': f'SYNTHETIC-{index}',
                                                    'usage': record['usage']},
                                       'cost_usd': record['cost_usd'], 'cost_known': True}})
        rows = trajectory_responses({'messages': messages})
        capped = cap_baseline({'task': phase(rows)})['task']
        totals = summarize(capped.responses)
        self.assertEqual([r.response_id for r in capped.responses],
                         [f'SYNTHETIC-{i}' for i in range(100)])
        self.assertEqual(totals['provider_responses'], 100)
        self.assertEqual(totals['assistant_responses'], 99)
        self.assertEqual(totals['format_error_responses'], 1)
        self.assertEqual(totals['response_cost_usd'], D('0.028'))
        self.assertEqual(capped.patch, '')
        self.assertEqual(capped.exit_status, 'DNF_at_100_queries')

    def test_missing_terminal_response_439_does_not_invent_cost_or_break_prefix(self):
        original = phase([response()] * 438, calls=439)
        full, _ = aggregate([original], RATES, 'synthetic-full')
        self.assertEqual(full['logical_model_calls'], 439)
        self.assertEqual(full['provider_responses'], 438)
        self.assertEqual(full['unobserved_query_responses'], 1)
        self.assertIsNone(full['billing_cost_usd'])
        self.assertEqual(full['failed_dispatch_billing'], 'unknown')
        capped = cap_baseline({'task': original})['task']
        totals, _ = aggregate([capped], RATES, 'synthetic-cap100')
        self.assertEqual(totals['logical_model_calls'], 100)
        self.assertEqual(totals['provider_responses'], 100)
        self.assertEqual(totals['unobserved_query_responses'], 0)
        self.assertEqual(totals['known_cost_subtotal_usd'], D('0.028'))
        self.assertIsNone(totals['elapsed_seconds'])
        self.assertEqual(capped.patch, '')
        self.assertEqual(original.logical_model_calls, 439)
        self.assertEqual(len(original.responses), 438)
        self.assertNotEqual(original.patch, '')

    def test_cap_rejects_unverifiable_or_inconsistent_query_prefix(self):
        for calls, responses in ((101, 99), (100, 99), (1, 2)):
            with self.subTest(calls=calls, responses=responses):
                with self.assertRaises(EvidenceError):
                    cap_baseline({'task': phase([response()] * responses, calls=calls)})

    def test_exactly100_retains_submission_and_provider_response_order(self):
        original = phase([response()] * 100)
        capped = cap_baseline({'task': original})['task']
        self.assertEqual(capped.patch, original.patch)
        self.assertEqual(capped.exit_status, 'Submitted')
        self.assertEqual(capped.responses, original.responses)

    def test_frontier_retains_ties_and_excludes_unknown_cost_or_outcome(self):
        def point(name, cost, resolved):
            return {'policy': name, 'plot_cost_usd': cost, 'resolved': resolved}
        points = [point('a', D('1'), 5), point('tie', D('1'), 5),
                  point('dominated', D('2'), 4), point('better', D('2'), 6),
                  point('unknown', D('0'), None), point('unpriced', None, 10)]
        self.assertEqual(pareto_frontier(points), ['a', 'tie', 'better'])


class EvidenceStructureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-evidence-', dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = EvidenceStore(self.root)

    def write_json(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def native_fixture(self):
        base = 'synthetic-run/execution-001/SYNTHETIC-task/'
        original = phase([response()])
        accounting = {'responses': [response_record()], 'logical_model_queries': 1,
                      'provider_responses_recorded': 1,
                      'known_cost_subtotal_usd': 0.00028}
        self.write_json(base + 'result.json', {'instance_id': original.instance_id,
                                             'A_sha256': sha256(original.patch),
                                             'selected_patch': 'synthetic B patch'})
        return base, original, accounting

    def test_duplicate_prediction_ids_are_structural_errors(self):
        path = self.root / 'predictions.jsonl'
        row = json.dumps({'instance_id': 'SYNTHETIC-task', 'model_patch': ''})
        path.write_text(row + '\n' + row + '\n', encoding='utf-8')
        with self.assertRaisesRegex(EvidenceError, 'Duplicate prediction IDs'):
            self.store.jsonl('predictions.jsonl')

    def test_native_inconsistent_counts_and_subtotals_are_refused(self):
        base, original, accounting = self.native_fixture()
        for mutation in ({'logical_model_queries': 0}, {'logical_model_queries': -1},
                         {'provider_responses_recorded': 2},
                         {'known_cost_subtotal_usd': 0.00029}):
            with self.subTest(mutation=mutation):
                self.write_json(base + 'accounting.json', dict(accounting, **mutation))
                with self.assertRaises(EvidenceError):
                    load_native_phase(self.store, 'synthetic-run', 'repair',
                                      {original.instance_id: original})

    def test_native_phase_requires_exact_original_patch_provenance(self):
        base, original, accounting = self.native_fixture()
        self.write_json(base + 'accounting.json', accounting)
        self.write_json(base + 'result.json', {'instance_id': original.instance_id,
                                             'A_sha256': '0' * 64})
        with self.assertRaisesRegex(EvidenceError, 'Original A patch provenance'):
            load_native_phase(self.store, 'synthetic-run', 'repair',
                              {original.instance_id: original})

    def test_store_rejects_escaping_paths_and_malformed_evidence(self):
        outside = self.root / 'outside'
        outside.mkdir()
        runs = self.root / 'runs'
        runs.mkdir()
        store = EvidenceStore(self.root)
        (runs / 'escape').symlink_to(outside, target_is_directory=True)
        for relative in ('../outside/file.json', str(outside / 'file.json'), 'escape/file.json'):
            with self.subTest(relative=relative), self.assertRaises(EvidenceError):
                store.read(relative)
        for name, data in (('invalid.json', b'{'), ('invalid-utf8.json', b'\xff')):
            (runs / name).write_bytes(data)
            with self.subTest(name=name), self.assertRaises(EvidenceError):
                store.read(name)
        with self.assertRaises(EvidenceError):
            store.read('missing.json')


if __name__ == '__main__':
    unittest.main()
