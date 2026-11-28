"""Retrospective, total-query-budget replay of frozen responses (no execution)."""
from dataclasses import replace
from decimal import Decimal
import json
import re

from .accounting import (
    EvidenceError, Rates, close, model_repair_cache, summarize, trajectory_responses,
)
from .evidence import (
    BASELINE_RUNS, REVIEW_RUNS, REPAIR_RUN, EvidenceStore, compose_repair_grades,
    load_baseline, load_high_baseline, load_native_phase, require, sha256,
    verify_baseline_grades,
)

BUDGETS = (20, 30, 50, 75, 100, 130, 160)
POLICIES = ('baseline', 'baseline_high', 'high_fresh_repair')
VIEWS = ('recorded_prefix', 'hypothetical_cache')
REVIEW_RUN = REVIEW_RUNS['high_fresh']
LABELS = {'baseline': 'Provider-default baseline', 'baseline_high': 'High reasoning baseline',
          'high_fresh_repair': 'High fresh review + primary repair'}
FAULT_FIELDS = ('runtime_error', 'failure_stage', 'failure_scope', 'failure_code',
                'failure_replay_index', 'rejection_reason', 'accounting_error',
                'campaign_stop_required', 'finalization_errors', 'quota_clock_error')


def validate_budgets(budgets):
    """Accept a nonempty iterable of unique positive integer total-query caps."""
    try:
        values = tuple(budgets)
    except TypeError as exc:
        raise EvidenceError('Budgets must be positive unique integers') from exc
    require(bool(values) and all(type(b) is int and b > 0 for b in values),
            'Budgets must be positive unique integers (zero is not a budget)')
    require(len(set(values)) == len(values), 'Budgets must be unique')
    return tuple(sorted(values))


def structural_gate(candidate, replays):
    """Recompute the frozen producer gate, not semantic truth or a grader label."""
    valid = candidate.get('decision') == 'candidate' and len(replays) == 2
    restores = set()
    for replay in replays:
        restores.add(replay.get('restore_id'))
        text = replay.get('output', '')
        citation = replay.get('citation_check')
        valid = valid and (
            isinstance(citation, dict) and citation.get('evidence_found') is True
            and type(replay.get('returncode')) is int and replay['returncode'] == 1
            and not replay.get('setup_errors', True) and not replay.get('exception_info')
            and replay.get('output_truncated', False) is False
            and replay.get('truncated', False) is False
            and replay.get('command_completed', True) is True
            and replay.get('reason_code') in (None, 'complete', 'container_command_error')
            and replay.get('script_unchanged') is True
            and replay.get('script_sha256') == sha256(candidate['script'])
            and text.rstrip().endswith('AssertionError: PILOT_ASSERTION_V1')
            and 'Traceback (most recent call last):' in text
            and 'ImportError' not in text and 'ModuleNotFoundError' not in text)
    valid = bool(valid and len(restores) == 2 and None not in restores)
    return {'structural_gate_passed': valid, 'semantic_assessment': 'model_assessed',
            'trusted_semantic_oracle': False, 'action': 'keep_A', 'repair_authorized': False,
            'status': 'untrusted_reproduced_candidate' if valid else 'abstain_keep_A'}


def _verify_checks(checks, candidate, replays, base, patch):
    """Exact archived restoration/citation/script/command bindings; runs nothing."""
    def ok(c):
        return (type(c.get('returncode')) is int and c['returncode'] == 0
                and c.get('command_completed', True) is True and not c.get('exception_info')
                and c.get('output_truncated', False) is False)

    def diff_content(text):
        return re.sub(r'(?m)^(index [0-9a-f]+\.\.[0-9a-f]+) 100(?:644|755)$', r'\1', text)

    require(isinstance(checks, list) and all(isinstance(c, dict) for c in checks), 'Invalid frozen checks')
    for stage, index in [('review', None), ('replay', 1), ('replay', 2)]:
        group = [c for c in checks if c.get('source_stage') == stage and c.get('replay_index') == index]
        def kind(name):
            return [c for c in group if c.get('kind') == name]
        for name in ('container_start', 'container_mount_check', 'cleanup', 'setup'):
            require(kind(name) and all(ok(c) for c in kind(name)), f'Unverified frozen {name}')
        require(all(json.loads(c['output']) == [] for c in kind('container_mount_check')), 'Unsafe isolation')
        require(all(c.get('cleanup_succeeded') is True for c in kind('cleanup')), 'Unsafe cleanup')
        restored = kind('base_restoration')
        require(len(restored) == 1 and restored[0]['expected_base'] == restored[0]['restored_head'] == base,
                'Restored base mismatch')
        def argv_ends(suffix):
            return [c for c in kind('setup') if c.get('argv', [])[-len(suffix):] == suffix]
        require(any(c['output'].split() == [sha256(patch), '/tmp/pilot-A.patch']
                    for c in argv_ends(['sha256sum', '/tmp/pilot-A.patch'])), 'Restored A hash mismatch')
        require(argv_ends(['apply', '--check', '/tmp/pilot-A.patch'])
                and argv_ends(['apply', '/tmp/pilot-A.patch']), 'A apply checks missing')
        require(any(diff_content(c['output']) == diff_content(patch)
                    for c in argv_ends(['diff', '--binary', 'HEAD'])), 'Restored A diff mismatch')
        require(not any(c.get('health_reason_code') or c.get('reason_code') in {
            'command_timeout', 'host_timeout', 'command_execution_unconfirmed', 'command_collection_error'}
                        for c in group), 'Unresolved command fault')
        if stage == 'review':
            continue
        replay = replays[index - 1]
        require(replay['replay_index'] == index and replay.get('status') == replay.get('replay_status')
                == 'reproduced_candidate', 'Replay status mismatch')
        require(len(kind('cleanup')) == 1 and kind('cleanup')[0]['output'].strip() == replay['restore_id'],
                'Replay restore ID mismatch')
        citation = candidate['citation']
        require(replay['citation_check'] == dict(path=citation['path'], lines=citation['lines'],
                evidence_found=True, reason_code='citation_matched', semantic_assessment='model_assessed'),
                'Replay citation mismatch')
        first, last = map(int, citation['lines'].split('-'))
        require(first <= last <= first + 100, 'Invalid citation range')
        found = [c for c in kind('setup') if c.get('argv', [])[-4:] ==
                 [citation['path'], str(first), str(last), citation['evidence']]]
        require(len(found) == 1 and json.loads(found[0]['output']) ==
                {'evidence_found': True, 'reason_code': 'citation_matched'}, 'Citation/checks mismatch')
        hashes = argv_ends(['sha256sum', '/tmp/pilot-repro.py'])
        require(len(hashes) == 2 and all(c['output'].split() ==
                [sha256(candidate['script']), '/tmp/pilot-repro.py'] for c in hashes), 'Script hashes mismatch')
        commands = [c for c in kind('untrusted_command') if c.get('command') ==
                    'PYTHONPATH=/testbed python -B /tmp/pilot-repro.py']
        fields = ('output', 'returncode', 'exception_info', 'output_truncated', 'command_completed',
                  'reason_code', 'containment_source', 'health_reason_code', 'extra', 'elapsed_seconds')
        require(len(commands) == 1 and all(k in commands[0] and k in replay and commands[0][k] == replay[k]
                                          for k in fields), 'Replay output/checks mismatch')


def verify_review_routing(store, baseline, reviews, repair):
    """Validate every full archived review and exact sparse primary-repair routing."""
    cohort = store.read(f'{REVIEW_RUN}/cohort.json')
    bases = {r['instance_id']: r['base_commit'] for r in cohort['instances']}
    accepted, details = set(), {}
    for instance, phase in reviews.items():
        root = f'{REVIEW_RUN}/execution-001/{instance}'
        result = store.read(root + '/result.json')
        candidate = store.read(root + '/candidate.json')
        replays = store.read(root + '/replays.json')
        trajectory = store.read(root + '/review.traj.json')
        context = store.read(f'{REVIEW_RUN}/seeds/{instance}/review-context.json')
        require(candidate == result['candidate'] and replays == result['replays'], 'Candidate/replay mismatch')
        require(trajectory['instance_id'] == instance and trajectory['info'].get('pilot_review_only') is True,
                'Wrong native review trajectory')
        require(trajectory['messages'][:len(context)] == context, 'Review context mismatch')
        require([replace(r, response_id=None) for r in trajectory_responses(
            {'messages': trajectory['messages'][len(context):]})] == phase.responses,
                'Review response prefix alignment mismatch')
        require(phase.logical_model_calls == len(phase.responses) ==
                trajectory['info']['model_stats']['api_calls'], 'Unaligned review queries')
        require(result['accounting'] == store.read(root + '/accounting.json'), 'Review accounting mismatch')
        info, messages = trajectory['info'], trajectory['messages']
        if candidate.get('decision') in ('candidate', 'abstain'):
            raw = {k: v for k, v in candidate.items() if k not in ('stop_reason', 'submission_query_index')}
            require(info['exit_status'] == 'Submitted' and messages[-1]['role'] == 'exit'
                    and messages[-1]['extra']['exit_status'] == 'Submitted'
                    and json.loads(info['submission']) == json.loads(messages[-1]['content'])
                    == json.loads(messages[-1]['extra']['submission']) == raw,
                    'Native review submission mismatch')
            require(result['submission_query_index'] == phase.logical_model_calls,
                    'Review submission/query count mismatch')
        gate = structural_gate(candidate, replays)
        require(result['gate'] == gate, 'Archived structural gate mismatch')
        passed = gate['structural_gate_passed'] and not any(result.get(k) for k in FAULT_FIELDS)
        if passed:
            require(all(result.get(k) == 'candidate_submitted' for k in
                        ('stop_reason', 'review_stop_reason', 'submission_stop_reason')),
                    'Accepted review stop reasons mismatch')
            checks = store.read(root + '/checks.json')
            _verify_checks(checks, candidate, replays, bases[instance], baseline[instance].patch)
            require(all(r['image_id'] == result['image_id'] for r in replays), 'Replay image mismatch')
            require(store.read_text(root + '/reproduction.py') == candidate['script'], 'Reproduction mismatch')
            sandbox_checks = [{k: v for k, v in c.items() if k not in ('source_stage', 'replay_index')}
                              for c in checks if c.get('source_stage') == 'review']
            require(info['pilot_sandbox']['checks'] == sandbox_checks, 'Sandbox/checks mismatch')
            accepted.add(instance)
        reviews[instance] = replace(phase, exit_status=info['exit_status'])
        details[instance] = dict(structural_gate_passed=gate['structural_gate_passed'],
                                 accepted_for_repair=passed, native_status=info['exit_status'],
                                 logical_model_calls=phase.logical_model_calls)
    require(accepted == set(repair), 'Primary repair routing differs from full structural gates')
    # Frozen preparation disposition must also agree, not merely a stop-reason string.
    routing = store.read(f'{REPAIR_RUN}/cohort-status.json')
    require({r['instance_id'] for r in routing} == set(baseline), 'Repair routing cohort mismatch')
    require({r['instance_id'] for r in routing if r['repair_eligible']} == accepted,
            'Frozen repair eligibility mismatch')
    for instance in accepted:
        frozen = store.read(f'{REPAIR_RUN}/seeds/{instance}/evidence.json')
        require(frozen['candidate'] == {k: v for k, v in store.read(
            f'{REVIEW_RUN}/execution-001/{instance}/candidate.json').items()
            if k not in ('stop_reason', 'submission_query_index')}
            and frozen['replays'] == store.read(f'{REVIEW_RUN}/execution-001/{instance}/replays.json'),
            'Frozen routed candidate mismatch')
    return accepted, details


def prefix_phase(phase, remaining, stagecap):
    """Consume an aligned response prefix, including response-bearing FormatErrors.

    Missing slots must have been validated as terminal before calling this helper;
    a consumed prefix itself may never include an unobserved logical query.
    """
    require(type(remaining) is int and remaining >= 0 and type(stagecap) is int and stagecap > 0,
            'Invalid stage allowance')
    count = min(remaining, stagecap, phase.logical_model_calls)
    require(count <= len(phase.responses), 'Cannot align consumed queries to recorded responses')
    return {'queries': count, 'responses': phase.responses[:count],
            'finished': count == phase.logical_model_calls and phase.exit_status == 'Submitted',
            'trace_exhausted': count == phase.logical_model_calls}


def replay_task(budget, policy, original, review=None, repair=None, accepted=False):
    """Select A/B/DNF without consulting any grader outcome; no intermediate edits."""
    require(type(budget) is int and budget > 0 and policy in POLICIES, 'Invalid replay policy or budget')
    a = prefix_phase(original, budget, 100)
    empty = {'queries': 0, 'responses': [], 'finished': False, 'trace_exhausted': False}
    r, b = dict(empty), dict(empty)
    eligible = a['finished'] and bool(original.patch.strip())
    selected, patch = ('A', original.patch) if eligible else ('DNF', '')
    remaining = budget - a['queries']
    review_eligible = policy == 'high_fresh_repair' and eligible
    if review_eligible:
        require(review is not None, 'Missing eligible review')
        r = prefix_phase(review, remaining, 30)
        remaining -= r['queries']
        if r['finished'] and accepted:
            require(repair is not None, 'Accepted review has no primary repair')
            b = prefix_phase(repair, remaining, 30)
            if b['finished']:
                selected, patch = 'B', repair.patch
    return {'A': a, 'review': r, 'repair': b, 'review_eligible': review_eligible,
            'selected': selected, 'patch': patch}


def pareto_frontier(points):
    """Point IDs across ALL caps in one view; exact ties remain on the frontier."""
    eligible = [p for p in points if p.get('resolved') is not None and p.get('plot_cost_usd') is not None]
    return [p['point_id'] for p in eligible if not any(
        q['plot_cost_usd'] <= p['plot_cost_usd'] and q['resolved'] >= p['resolved'] and
        (q['plot_cost_usd'] < p['plot_cost_usd'] or q['resolved'] > p['resolved']) for q in eligible)]


def _validate_generation(store, phases):
    for instance, phase in phases.items():
        relative = phase.source.removeprefix('evidence/runs/')
        trajectory = store.read(relative)
        require(trajectory_responses(trajectory) == phase.responses, 'Generation response alignment mismatch')
        missing = phase.logical_model_calls - len(phase.responses)
        if missing:
            # The selected failed sklearn generation has a single final failed
            # query, not 439 arbitrary locations in which prices might be absent.
            require(instance == 'scikit-learn__scikit-learn-13142' and missing == 1
                    and phase.exit_status == 'RateLimitError' and trajectory['messages'][-1]['role'] == 'exit'
                    and trajectory['messages'][-1]['extra']['exit_status'] == 'RateLimitError'
                    and all((m.get('extra') or {}).get('response') for m in trajectory['messages']
                            if m.get('role') == 'assistant') and len(phase.responses) >= 100,
                    'Unlocated missing query prevents prefix accounting')
        if phase.exit_status == 'Submitted':
            last = trajectory['messages'][-1]
            require(last['role'] == 'exit' and last['extra']['exit_status'] == 'Submitted'
                    and last['content'] == last['extra']['submission'] == phase.patch,
                    'Generation terminal patch mismatch')


def _validate_repairs(store, baseline, repairs):
    for instance, phase in repairs.items():
        root = f'{REPAIR_RUN}/execution-001/{instance}'
        trajectory = store.read(root + '/repair.traj.json')
        prefix = trajectory['info']['prefix_message_count']
        require(type(prefix) is int and prefix >= 0, 'Unknown retained repair prefix')
        require([replace(r, response_id=None) for r in trajectory_responses(
            {'messages': trajectory['messages'][prefix:]})] == phase.responses
                and len(phase.responses) == phase.logical_model_calls, 'Repair new-response alignment mismatch')
        if phase.exit_status == 'Submitted':
            last = trajectory['messages'][-1]
            require(trajectory['info']['exit_status'] == 'Submitted' and last['role'] == 'exit'
                    and last['content'] == last['extra']['submission'] == phase.patch,
                    'Repair terminal patch mismatch')
        require(store.read_text(f'{REPAIR_RUN}/seeds/{instance}/A.patch') == baseline[instance].patch,
                'Repair does not start from original A')


def _expected(baseline, tasks, policies):
    failed = baseline['scikit-learn__scikit-learn-13142']
    close(failed.logical_model_calls, 439, 'Selected failed sklearn queries')
    close(len(failed.responses), 438, 'Selected failed sklearn responses')
    require(all(r.cost_usd is not None for r in failed.responses), 'Unpriced failed sklearn response')
    by_key = {(p['view'], p['budget'], p['policy']): p for p in policies}
    for view, budget, policy, cost, calls, resolved in [
        ('recorded_prefix', 160, 'high_fresh_repair', '1.28979864', 739, 6),
        ('hypothetical_cache', 160, 'high_fresh_repair', '1.27899000', 739, 6),
        ('recorded_prefix', 160, 'baseline_high', '1.20039221', 396, 9),
        ('recorded_prefix', 160, 'baseline', '.88503415', 556, 5),
        ('recorded_prefix', 100, 'high_fresh_repair', '1.28755817', 738, 6),
    ]:
        p = by_key.get((view, budget, policy))
        if p is not None:
            close(p['plot_cost_usd'], cost, f'{view}/{budget}/{policy} cost')
            close(p['logical_model_calls'], calls, 'Budget queries')
            close(p['resolved'], resolved, 'Budget successes')
    for budget, policy, expected in [(75, 'baseline', 4), (75, 'high_fresh_repair', 5), (75, 'baseline_high', 9)]:
        p = by_key.get(('recorded_prefix', budget, policy))
        if p is not None:
            close(p['resolved'], expected, '75-query success boundary')
    for row in tasks:
        if row['budget'] == 100 and row['policy'] == 'high_fresh_repair' and row['instance_id'] == 'pydata__xarray-4094':
            require((row['A_queries'], row['review_queries'], row['repair_queries'], row['selected']) ==
                    (63, 19, 18, 'A'), 'Xarray partial repair boundary')


def build_budget_analysis(evidence, grader=None, budgets=BUDGETS, check_expected=True):
    """Return (accounting_dict, task_rows, policy_rows), without writes or execution."""
    budgets = validate_budgets(budgets)
    store = EvidenceStore(evidence, grader)
    baseline = load_baseline(store)
    baseline_outcomes, _ = verify_baseline_grades(store, baseline)
    high, high_outcomes, high_provenance = load_high_baseline(store, baseline)
    _validate_generation(store, baseline)
    _validate_generation(store, high)
    overrides = store.read(f'{REVIEW_RUN}/run-model-overrides.json')
    require(overrides.get('reasoning_effort') == 'high', 'Review is not high reasoning')
    settings = store.read(f'{REPAIR_RUN}/settings.json')
    require(settings['query_limit'] == 30 and settings['model_overrides'].get('reasoning_effort') == 'high',
            'Unexpected primary repair configuration')
    reviews = load_native_phase(store, REVIEW_RUN, 'review_high_fresh', baseline)
    repair = load_native_phase(store, REPAIR_RUN, 'repair_primary', baseline)
    require(set(reviews) == {i for i, p in baseline.items() if p.patch.strip()}, 'Review cohort mismatch')
    accepted, gate_details = verify_review_routing(store, baseline, reviews, repair)
    _validate_repairs(store, baseline, repair)
    repair_outcomes, repair_provenance = compose_repair_grades(store, baseline, baseline_outcomes, repair)
    phases = list(baseline.values()) + list(high.values()) + list(reviews.values()) + list(repair.values())
    rates = Rates.infer([r for p in phases for r in p.responses])
    for phase in phases:
        for response in phase.responses:
            rates.reconcile(response)
    tasks, policy_rows, phase_rows, cache_rows = [], [], [], []
    for budget in budgets:
        for policy in POLICIES:
            replays, combined = [], []
            for instance in sorted(baseline):
                original = high[instance] if policy == 'baseline_high' else baseline[instance]
                replay = replay_task(budget, policy, original, reviews.get(instance), repair.get(instance), instance in accepted)
                responses = [rates.reconcile(r) for name in ('A', 'review', 'repair') for r in replay[name]['responses']]
                stats = summarize(responses)
                combined.extend(responses)
                selected = replay['selected']
                # Only the already-selected, hash-bound final patch receives a grade.
                outcome = ('DNF' if selected == 'DNF' else repair_outcomes[instance] if selected == 'B'
                           else high_outcomes[instance] if policy == 'baseline_high' else baseline_outcomes[instance])
                discount = Decimal(0)
                if replay['repair']['queries']:
                    cache = model_repair_cache(replay['repair']['responses'], original.responses[-1].prompt_tokens, rates)
                    discount = cache['discount_usd']
                    cache_rows.append(dict(budget=budget, policy=policy, instance_id=instance, **cache))
                row = dict(stats, budget=budget, policy=policy, instance_id=instance,
                           A_queries=replay['A']['queries'], review_queries=replay['review']['queries'],
                           repair_queries=replay['repair']['queries'],
                           logical_model_calls=sum(replay[n]['queries'] for n in ('A', 'review', 'repair')),
                           A_finished=replay['A']['finished'], review_finished=replay['review']['finished'],
                           repair_finished=replay['repair']['finished'], review_eligible=replay['review_eligible'],
                           accepted_review=bool(replay['review']['finished'] and instance in accepted),
                           selected=selected, selected_patch_sha256=sha256(replay['patch']) if selected != 'DNF' else None,
                           A_sha256=sha256(original.patch) if original.patch.strip() else None,
                           grading_status=outcome, resolved=outcome == 'resolved',
                           elapsed_seconds=None, per_call_latency_seconds=None, billing_cost_usd=None,
                           failed_dispatch_billing='unknown', unobserved_query_responses=0)
                require(row['logical_model_calls'] <= budget, 'Total task query cap exceeded')
                for name, phase in [('A', original), ('review', reviews.get(instance)), ('repair', repair.get(instance))]:
                    cut = replay[name]
                    phase_rows.append(dict(budget=budget, policy=policy, instance_id=instance, stage=name,
                        logical_model_calls=cut['queries'], finished=cut['finished'], trace_exhausted=cut['trace_exhausted'],
                        source=phase.source if phase is not None and (name == 'A' or cut['queries']) else None,
                        elapsed_seconds=None, **summarize(rates.reconcile(r) for r in cut['responses'])))
                replays.append((row, discount))
            total = summarize(combined)
            for view in VIEWS:
                for row, discount in replays:
                    modeled_discount = discount if view == 'hypothetical_cache' else Decimal(0)
                    tasks.append(dict(row, view=view, modeled_discount_usd=modeled_discount,
                        modeled_known_cost_subtotal_usd=row['known_cost_subtotal_usd'] - modeled_discount if view == 'hypothetical_cache' else None,
                        plot_cost_usd=row['known_cost_subtotal_usd'] - modeled_discount))
                discount = sum((d for _, d in replays), Decimal(0)) if view == 'hypothetical_cache' else Decimal(0)
                resolved = sum(r['resolved'] for r, _ in replays)
                policy_rows.append(dict(total, view=view, budget=budget, policy=policy,
                    point_id=f'{budget}/{policy}', label=LABELS[policy], denominator=10, resolved=resolved,
                    resolved_rate=resolved / 10, completed_patches=sum(r['selected'] != 'DNF' for r, _ in replays),
                    selected_B=sum(r['selected'] == 'B' for r, _ in replays),
                    A_queries=sum(r['A_queries'] for r, _ in replays),
                    review_queries=sum(r['review_queries'] for r, _ in replays),
                    repair_queries=sum(r['repair_queries'] for r, _ in replays),
                    logical_model_calls=sum(r['logical_model_calls'] for r, _ in replays),
                    unobserved_query_responses=0, modeled_discount_usd=discount,
                    modeled_known_cost_subtotal_usd=total['known_cost_subtotal_usd'] - discount if view == 'hypothetical_cache' else None,
                    plot_cost_usd=total['known_cost_subtotal_usd'] - discount, frontier=False,
                    elapsed_seconds=None, per_call_latency_seconds=None, billing_cost_usd=None,
                    failed_dispatch_billing='unknown', interpretation='retrospective fixed-trace replay; not observed new runs'))
    frontiers = {v: pareto_frontier([p for p in policy_rows if p['view'] == v]) for v in VIEWS}
    for row in policy_rows:
        row['frontier'] = row['point_id'] in frontiers[row['view']]
    if check_expected:
        _expected(baseline, tasks, policy_rows)
    tasks.sort(key=lambda r: (r['view'], r['budget'], r['policy'], r['instance_id']))
    policy_rows.sort(key=lambda r: (r['view'], r['budget'], r['policy']))
    accounting = dict(schema_version=1, cohort_denominator=10, budgets=list(budgets), views=list(VIEWS),
        policies=policy_rows, per_task=tasks, phase_prefixes=phase_rows, frontiers=frontiers,
        selected_baseline_attempts=BASELINE_RUNS, selected_review_run=REVIEW_RUN, selected_primary_repair_run=REPAIR_RUN,
        routing=gate_details, accepted_repair_ids=sorted(accepted),
        grade_provenance=dict(baseline='evidence/grader/eval-001/performance.json', baseline_high=high_provenance,
                              primary_composition=repair_provenance),
        pricing=dict(source='inferred from selected existing response prices and reconciled; no hardcoded rates',
                     usd_per_million_input=rates.input, usd_per_million_cached_input=rates.cached,
                     usd_per_million_output_including_reasoning=rates.output),
        hypothetical_cache=dict(scope='CONSUMED primary-repair response prefixes only; other stages unchanged',
            eligible_prefix='E is final original A response prompt length, not retained-history or initial repair tokens',
            assumption='Hypothetical alignment and cache TTL; not observed reuse, no latency or outcome discount',
            tasks=cache_rows),
        notes=[
            'Retrospective fixed-trace prefix replay, NOT budget-aware behavior or observed new runs. Old review/repair prompts announced 30-query headroom; smaller replay allowances do not change those prompts or responses.',
            'B is a TOTAL per-task logical-query cap: A <= min(B,100), review <= min(remaining,30), repair <= min(remaining,30). Unused headroom carries forward; no task-to-task transfers.',
            'Only native Submitted final patches fitting the allowance finish a stage. Full nonempty A is required for review. Partial review or repair retains ORIGINAL A, never intermediate edits; all consumed responses are charged.',
            'Review gate is reconstructed from frozen candidate, two independent restored-A replays, exact checks and actual primary routing. It is not a semantic oracle or grader outcome. No B grade influences selection.',
            'Gate verification/replay adds zero model calls; this does not imply zero elapsed time, API-unpriced work cost or free execution. Prefix latency, end-to-end latency and non-API time/cost are unknown.',
            'Provider responses include response-bearing user FormatErrors. The single unobserved terminal failed sklearn query is outside every consumed A prefix. No arbitrary missing query slots are invented.',
            'Repair accounting includes only new messages, excluding retained A response prices; dropping terminal A output from repair history does not discount original A generation queries or prices.',
            'Known response-price subtotals are not invoices. Failed-dispatch billing is unknown; null usage/cache/reasoning is not zero. Completion tokens include reasoning.',
            'Recorded-prefix and hypothetical-cache frontiers are separate and span all budget points with unique budget/policy IDs; exact ties retained. Markers are discrete replay samples, not interpolation or a predicted budget-aware curve.',
            'All success rates use the same ten-task denominator. No other review arm, secondary repair repeat or unselected generation attempt enters a policy or its costs. CSV empty cells are null.',
        ], evidence_sha256=dict(sorted(store.sources.items())),
        self_checks='passed' if check_expected else 'expected-number checks disabled; structural checks enforced')
    return accounting, tasks, policy_rows
