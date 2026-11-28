"""Build the three explicitly separated policy views from selected evidence."""
from decimal import Decimal

from .accounting import Rates, close, model_repair_cache, nullable_sum, summarize
from .evidence import (
    BASELINE_RUNS, REVIEW_RUNS, REPAIR_RUN, SECONDARY_REPAIR_RUN, EvidenceStore,
    cap_baseline, compose_repair_grades, load_baseline, load_high_baseline,
    load_native_phase, require, sha256, verify_baseline_grades,
)

VIEWS = ('recorded', 'normalized100', 'hypothetical_cache')
LABELS = {
    'baseline': 'Provider-default baseline',
    'baseline_high': 'High reasoning baseline',
    'minimal_fresh': 'Provider-default fresh review; retain A',
    'high_fresh_repair': 'High fresh review + primary repair',
    'high_history': 'High history review; repair B unobserved',
}
CONFIGS = {
    'baseline': 'provider-default; one selected attempt/task; original unbounded queries',
    'baseline_high': 'explicit high; max 100 model queries/task; independent generation',
    'minimal_fresh': 'provider-default (no explicit reasoning override); fresh review q30/task',
    'high_fresh_repair': 'explicit high fresh review q30/task; primary repair q30/task; explicit high repair',
    'high_history': 'explicit high history review q30/task; no observed repair B or final outcome',
}


def phase_summary(p, rates, selection):
    responses = [rates.reconcile(r) for r in p.responses]
    summary = summarize(responses)
    return dict(summary, selection=selection, instance_id=p.instance_id, phase=p.phase, run_id=p.run_id,
                source=p.source, logical_model_calls=p.logical_model_calls,
                unobserved_query_responses=p.logical_model_calls - len(responses),
                elapsed_seconds=p.elapsed_seconds, per_call_latency_seconds=None,
                sdk_dispatch_reservations=p.sdk_dispatch_reservations,
                adapter_dispatch_reservations=p.adapter_dispatch_reservations,
                adapter_dispatch_errors=p.adapter_dispatch_errors,
                billing_cost_usd=None, failed_dispatch_billing='unknown',
                patch_sha256=sha256(p.patch) if p.patch.strip() else None, patch_nonempty=bool(p.patch.strip()),
                exit_status=p.exit_status, stop_reason=p.stop_reason, A_sha256=p.A_sha256)


def aggregate(phases, rates, selection):
    rows = [phase_summary(p, rates, selection) for p in phases]
    responses = [rates.reconcile(r) for p in phases for r in p.responses]
    result = summarize(responses)
    result.update({
        'logical_model_calls': sum(p.logical_model_calls for p in phases),
        'unobserved_query_responses': sum(p.logical_model_calls - len(p.responses) for p in phases),
        'elapsed_seconds': nullable_sum(p.elapsed_seconds for p in phases),
        'recorded_phase_elapsed_subtotal_seconds': (sum((p.elapsed_seconds for p in phases if p.elapsed_seconds is not None), Decimal(0))
                                                     if any(p.elapsed_seconds is not None for p in phases) else None),
        'recorded_phase_elapsed_count': sum(p.elapsed_seconds is not None for p in phases),
        'per_call_latency_seconds': None,
        'sdk_dispatch_reservations': nullable_sum(p.sdk_dispatch_reservations for p in phases),
        'adapter_dispatch_reservations': nullable_sum(p.adapter_dispatch_reservations for p in phases),
        'adapter_dispatch_errors': nullable_sum(p.adapter_dispatch_errors for p in phases),
        'billing_cost_usd': None,
        'failed_dispatch_billing': 'unknown',
        'phase_task_count': len(rows),
    })
    return result, rows


def pareto_frontier(points):
    """Return policy IDs not strictly dominated, considering only this view.

    Ties are retained. Unknown outcomes or costs cannot be frontier points.
    No interpolation or synthetic budget samples are introduced.
    """
    eligible = [p for p in points if p.get('resolved') is not None and p.get('plot_cost_usd') is not None]
    return [p['policy'] for p in eligible if not any(
        q['plot_cost_usd'] <= p['plot_cost_usd'] and q['resolved'] >= p['resolved'] and
        (q['plot_cost_usd'] < p['plot_cost_usd'] or q['resolved'] > p['resolved'])
        for q in eligible)]


def _expected(groups, policies, cache, outcomes):
    for name, cost, calls in [
        ('baseline_full', '1.68695807', 996), ('baseline_cap100', '.88503415', 556),
        ('baseline_high100', '1.20039221', 396),
        ('high_fresh_cap100', '.33811094', 155),
        ('minimal_fresh_cap100', '.18311939', 143),
        ('high_history_cap100', '.20800649', 73),
        ('repair_primary', '.06665355', 28),
    ]:
        close(groups[name]['known_cost_subtotal_usd'], cost, name)
        close(groups[name]['logical_model_calls'], calls, name + ' calls')
    close(sum(v == 'resolved' for v in outcomes['baseline'].values()), 5, 'Baseline resolved')
    close(sum(v == 'resolved' for v in outcomes['baseline_high'].values()), 9, 'High baseline resolved')
    close(sum(v == 'resolved' for v in outcomes['high_fresh_repair'].values()), 6, 'Composed primary repair resolved')
    close(cache['discount_usd'], '.01080864', 'Cache discount')
    close(cache['modeled_repair_cost_usd'], '.05584491', 'Cache modeled repair')
    by_key = {(p['view'], p['policy']): p for p in policies}
    for view, cost in [('recorded', '2.15681867'), ('normalized100', '1.28979864'), ('hypothetical_cache', '1.27899000')]:
        close(by_key[view, 'high_fresh_repair']['plot_cost_usd'], cost, view + ' pipeline')
    close(by_key['normalized100', 'high_fresh_repair']['logical_model_calls'], 739, 'Normalized pipeline calls')


def build_analysis(evidence, grader=None, check_expected=True):
    """Return (accounting_dict, per_task_rows, policy_rows), without writing files.

    evidence contains runs/{run}; grader contains {evaluation-run}. Original
    source usage: evidence=SOURCEBASE, grader=SOURCEBASE/runs. Export usage:
    evidence=REPO/evidence, grader=REPO/evidence/grader (the CLI defaults).
    """
    store = EvidenceStore(evidence, grader)
    baseline = load_baseline(store)
    capped = cap_baseline(baseline)
    baseline_outcomes, baseline_manifest = verify_baseline_grades(store, baseline)
    high, high_outcomes, high_provenance = load_high_baseline(store, baseline)
    configuration_evidence = {}
    for name, run in REVIEW_RUNS.items():
        overrides = store.read(f'{run}/run-model-overrides.json')
        if name == 'minimal_fresh':
            require(overrides == {}, 'Minimal review must be the provider default, not an explicit override')
        else:
            require(overrides.get('reasoning_effort') == 'high', f'Non-high review configuration: {name}')
        configuration_evidence[name] = overrides
    repair_settings = store.read(f'{REPAIR_RUN}/settings.json')
    require(repair_settings['query_limit'] == 30 and
            repair_settings['model_overrides'].get('reasoning_effort') == 'high',
            'Unexpected primary repair configuration')
    configuration_evidence['repair_primary'] = repair_settings
    reviews = {name: load_native_phase(store, run, 'review_' + name, baseline)
               for name, run in REVIEW_RUNS.items()}
    full_eligible = {i for i, p in baseline.items() if p.patch.strip()}
    cap_eligible = {i for i, p in capped.items() if p.patch.strip()}
    require(len(full_eligible) == 9 and len(cap_eligible) == 8, 'Unexpected review eligibility')
    require(cap_eligible == full_eligible - {'sympy__sympy-18621'}, 'Unexpected 100-query eligibility change')
    for name, rows in reviews.items():
        require(set(rows) == full_eligible, f'Review cohort mismatch: {name}')
    repair = load_native_phase(store, REPAIR_RUN, 'repair_primary', baseline)
    secondary = load_native_phase(store, SECONDARY_REPAIR_RUN, 'repair_secondary_repeat', baseline)
    accepted = {i for i, p in reviews['high_fresh'].items() if p.stop_reason == 'candidate_submitted'}
    require(set(repair) == accepted == {'django__django-11001', 'pydata__xarray-4094'}, 'Unexpected primary repair routing')
    require(set(secondary) == set(repair), 'Secondary repeat cohort mismatch')
    require(all(p.stop_reason != 'candidate_submitted' for p in reviews['minimal_fresh'].values()),
            'Minimal review has an accepted candidate: cannot assume retain-A outcome')
    repair_outcomes, repair_provenance = compose_repair_grades(store, baseline, baseline_outcomes, repair)
    for instance, p in capped.items():
        if not p.patch:
            require(baseline_outcomes[instance] != 'resolved', 'Cut removed a resolved baseline task')
    # All measured responses, including a separate secondary repeat, inform
    # independent pricing reconciliation. No grade or price is supplied here.
    all_phases = list(baseline.values()) + list(high.values()) + list(repair.values()) + list(secondary.values())
    all_phases += [p for rows in reviews.values() for p in rows.values()]
    rates = Rates.infer([r for p in all_phases for r in p.responses])
    for p in all_phases:
        for r in p.responses:
            rates.reconcile(r)
    phase_sets = {
        'baseline_full': list(baseline.values()), 'baseline_cap100': list(capped.values()),
        'baseline_high100': list(high.values()), 'repair_primary': list(repair.values()),
        'repair_secondary_repeat': list(secondary.values()),
    }
    for name, rows in reviews.items():
        phase_sets[name + '_full'] = list(rows.values())
        phase_sets[name + '_cap100'] = [p for i, p in rows.items() if i in cap_eligible]
    groups, per_task = {}, []
    for name, phases in phase_sets.items():
        groups[name], rows = aggregate(phases, rates, name)
        for row in rows:
            instance = row['instance_id']
            if name == 'baseline_high100':
                grade = high_outcomes[instance]
            elif name in ('baseline_full', 'baseline_cap100'):
                grade = ('DNF_at_100_queries' if row['exit_status'] == 'DNF_at_100_queries'
                         else baseline_outcomes[instance])
            elif name == 'repair_primary':
                grade = repair_outcomes[instance]
            else:
                grade = None
            row['grading_status'] = grade
            row['grade_note'] = ('primary changed-patch grade' if name == 'repair_primary' else
                                 'unobserved; review decisions are not grader outcomes' if grade is None else
                                 'selected baseline grade or explicit DNF cut')
        per_task.extend(rows)
    # Missing original failed xarray/astropy generations are separate unknown
    # attempts, not free attempts and not silently included as selected reruns.
    unknown_attempts = []
    for instance in ('pydata__xarray-4094', 'astropy__astropy-12907'):
        item = baseline_manifest['tasks'][instance]
        attempts = [a for j, a in enumerate(item['attempts']) if j != item['selected_attempt']]
        require(len(attempts) == 1, 'Unexpected original failed-attempt ledger')
        a = attempts[0]
        require(a.get('known_cost_subtotal_usd') is None and a.get('cost_usd') is None,
                'Original failed attempt unexpectedly has a known price')
        unknown_attempts.append({'instance_id': instance, 'selected': False,
                                 'source': a.get('trajectory_source'), 'cost_usd': None,
                                 'known_cost_subtotal_usd': None, 'logical_model_calls': a.get('logical_model_calls'),
                                 'reason': 'original failed/missing generation; cost and dispatch billing unknown'})
    cache_tasks = {}
    for instance, p in repair.items():
        require(bool(baseline[instance].responses), 'No final A response for cache model')
        eligible = baseline[instance].responses[-1].prompt_tokens
        cache_tasks[instance] = model_repair_cache(p.responses, eligible, rates)
        cache_tasks[instance]['final_A_source'] = baseline[instance].source
        cache_tasks[instance]['repair_source'] = p.source
    cache = {
        'assumption': 'Hypothetical prefix alignment: E is the final original A response prompt length. It is assumed reusable in each current repair request; token overlap and provider TTL are NOT observed.',
        'formula': 'H_i=min(P_i-C_i,max(0,E-C_i)); modeled_R_i=recorded_R_i-(input_rate-cached_rate)*H_i/1e6',
        'first_request': 'Cold only when missing cache reconciles to inferred selected rates; no unconditional zero imputation.',
        'scope': 'Primary repair only; baseline and review prices unchanged; no failed-dispatch, output, latency or outcome discount.',
        'tasks': cache_tasks,
        'discount_usd': sum((v['discount_usd'] for v in cache_tasks.values()), Decimal(0)),
        'modeled_repair_cost_usd': sum((v['modeled_cost_usd'] for v in cache_tasks.values()), Decimal(0)),
    }
    outcomes = {'baseline': baseline_outcomes, 'baseline_high': high_outcomes,
                'minimal_fresh': baseline_outcomes, 'high_fresh_repair': repair_outcomes,
                'high_history': {i: None for i in baseline}}
    policies = []
    for view in VIEWS:
        base_group = 'baseline_full' if view == 'recorded' else 'baseline_cap100'
        suffix = '_full' if view == 'recorded' else '_cap100'
        components = {
            'baseline': [base_group], 'baseline_high': ['baseline_high100'],
            'minimal_fresh': [base_group, 'minimal_fresh' + suffix],
            'high_fresh_repair': [base_group, 'high_fresh' + suffix, 'repair_primary'],
            'high_history': [base_group, 'high_history' + suffix],
        }
        for policy, names in components.items():
            combined = [p for n in names for p in phase_sets[n]]
            stats, _ = aggregate(combined, rates, view + '/' + policy)
            known_outcome = policy != 'high_history'
            resolved = sum(v == 'resolved' for v in outcomes[policy].values()) if known_outcome else None
            discount = cache['discount_usd'] if view == 'hypothetical_cache' and policy == 'high_fresh_repair' else Decimal(0)
            modeled = stats['known_cost_subtotal_usd'] - discount if view == 'hypothetical_cache' else None
            status = ('unknown_final_outcome_no_repair_B' if not known_outcome else
                      'two_changed_patch_grades_plus_hash_verified_inherited_baseline' if policy == 'high_fresh_repair' else
                      'retain_A_no_accepted_candidate' if policy == 'minimal_fresh' else
                      'independent_full_cohort_grading' if policy == 'baseline_high' else
                      'observed_baseline_grades_with_DNF_cuts' if view != 'recorded' else 'observed_baseline_grades')
            config = CONFIGS[policy]
            if view != 'recorded' and policy != 'baseline_high':
                config += '; A cut at 100 model queries; 8 eligible reviews; both cut tasks DNF'
            if view == 'hypothetical_cache':
                config += '; hypothetical primary-repair prefix cache only' if policy == 'high_fresh_repair' else '; unchanged comparator'
            policies.append(dict(stats, view=view, policy=policy, label=LABELS[policy],
                                 configuration=config, denominator=10, resolved=resolved,
                                 resolved_rate=resolved / 10 if resolved is not None else None,
                                 outcome_status=status, phase_groups=';'.join(names),
                                 modeled_known_cost_subtotal_usd=modeled, modeled_discount_usd=discount,
                                 plot_cost_usd=modeled if modeled is not None else stats['known_cost_subtotal_usd'],
                                 plotted=known_outcome, frontier=False,
                                 latency_status='unknown_end_to_end_and_per_call; recorded_phase_elapsed_is_not_wall_latency',
                                 billing_status='unknown_invoice_and_failed_dispatch_billing; response_prices_are_subtotals'))
        frontier = pareto_frontier([p for p in policies if p['view'] == view])
        for p in policies:
            if p['view'] == view:
                p['frontier'] = p['policy'] in frontier
    if check_expected:
        failed = baseline['scikit-learn__scikit-learn-13142']
        close(failed.logical_model_calls, 439, 'Failed sklearn full-run queries')
        close(len(failed.responses), 438, 'Failed sklearn full-run recorded responses')
        require(all(r.cost_usd is not None for r in failed.responses), 'Failed sklearn has unpriced recorded responses')
        for instance, expected in [('django__django-11001', 7498), ('pydata__xarray-4094', 27210)]:
            close(cache_tasks[instance]['eligible_final_A_prompt_tokens'], expected, 'Final-A cache prefix ' + instance)
        _expected(groups, policies, cache, outcomes)
    per_task.sort(key=lambda r: (r['selection'], r['instance_id']))
    accounting = {
        'schema_version': 1, 'cohort_denominator': 10,
        'selected_baseline_attempts': BASELINE_RUNS, 'selected_review_runs': REVIEW_RUNS,
        'selected_primary_repair_run': REPAIR_RUN, 'secondary_repeat_not_in_main_policy': SECONDARY_REPAIR_RUN,
        'configuration_evidence': configuration_evidence,
        'views': list(VIEWS), 'phase_groups': groups, 'policies': policies,
        'review_eligibility': {'recorded': sorted(full_eligible), 'normalized100': sorted(cap_eligible)},
        'outcomes': outcomes,
        'grade_provenance': {'baseline': 'evidence/grader/eval-001/performance.json',
                             'baseline_high': high_provenance, 'primary_composition': repair_provenance,
                             'primary_grade_scope': '2 changed patches only; 1 resolved; NOT a full-cohort regrade'},
        'unknown_original_failed_attempts': unknown_attempts,
        'pricing': {'source': 'inferred_from_independent_recorded_response_usage_and_prices_then_reconciled',
                    'usd_per_million_input': rates.input, 'usd_per_million_cached_input': rates.cached,
                    'usd_per_million_output_including_reasoning': rates.output,
                    'missing_cache': 'Preserved as null in actual usage; effective zero inferred only if recorded cost reconciles.'},
        'hypothetical_cache': cache,
        'frontiers': {v: pareto_frontier([p for p in policies if p['view'] == v]) for v in VIEWS},
        'notes': [
            'Known response-price subtotals are not invoices; missing/failed dispatch billing is unknown, not zero.',
            'Prompt tokens include cached tokens; completion tokens include reasoning. Null reasoning is unreported, not zero.',
            'Actual cached-token totals remain null if any constituent cache usage is unreported; effective caches are separately price-reconciled.',
            'Logical model queries, provider responses, assistant responses, FormatError responses, adapter dispatches and SDK/HTTP dispatches are distinct.',
            'Native phase accounting counts only new responses, excluding inherited trajectory prefixes.',
            'Recorded task-phase elapsed times are retained where available. Baseline, 100-query-cut and per-call latency are unknown; summed task times are not wall time.',
            'Normalized100 is posthoc accounting of complete first-100-query response prefixes and eligible reviews, not a new execution, latency measurement or full-cohort regrade.',
            'All policy outcomes use denominator 10; heterogeneous observed budgets are labeled, not synthesized into budget curves.',
            'History review has an accepted candidate but no observed repair B/final evaluation; its outcome is unknown and it is not plotted.',
            'The secondary repair repeat is measured separately and never added to the primary policy.',
            'Frontiers are computed separately within each cost view; ties are retained and no interpolated points are used.',
            'CSV empty cells represent null, not zero.',
        ],
        'evidence_sha256': dict(sorted(store.sources.items())),
        'self_checks': 'passed' if check_expected else 'expected-number checks disabled; structural and provenance checks still enforced',
    }
    return accounting, per_task, policies
