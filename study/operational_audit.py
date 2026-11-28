"""Offline selected-export operational bounds and unique-response price ledger.

Nothing here measures provider latency, reconciles invoices, or reselects patches.
Only the four operational outputs are writable; evidence is always read-only.
"""
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re

from .accounting import EvidenceError, Response, close, integer, number, trajectory_responses
from .evidence import (BASELINE_RUNS, HIGH_EXPORT, HIGH_GRADE, MODEL_DIR,
                       REPAIR_GRADE, REPAIR_RUN, REVIEW_RUNS, SECONDARY_REPAIR_RUN,
                       require, sha256)

REPO = Path(__file__).resolve().parents[1]
ATTESTATIONS = 'report/operator_attestations.json'
ARTIFACTS = ('results/operational_intervals.csv',
             'results/experiment_spend.csv', 'results/operational_audit.json',
             'report/operations.md')
BASE_RUNS = ('a-001', 'b-001', 'c-001', 'd-001', 'e-001', 'c-missing-001', 'd-missing-001')
HIGH_RUNS = tuple(f'{s}-baseline-high-steps100-001' for s in 'abcde')
GRADES = ('eval-001', REPAIR_GRADE, HIGH_GRADE)
NATIVE = {REVIEW_RUNS['high_fresh']: ('primary_high_fresh_review', 'included', 'review'),
          REVIEW_RUNS['minimal_fresh']: ('minimal_control', 'control', 'review'),
          REVIEW_RUNS['high_history']: ('history_control', 'control', 'review'),
          REPAIR_RUN: ('primary_first_repair', 'included', 'repair'),
          SECONDARY_REPAIR_RUN: ('repeat_repair', 'repeat', 'repair')}
EXPECTED_COHORTS = {'primary_chosen_baseline': Decimal('1.68695807'),
                    'primary_high_fresh_review': Decimal('0.40320705'),
                    'primary_first_repair': Decimal('0.06665355'),
                    'independent_high': Decimal('1.20039221'),
                    'minimal_control': Decimal('0.21724587'),
                    'history_control': Decimal('0.26154762'),
                    'repeat_repair': Decimal('0.10539631')}
PAID_STATUS = 'user_attested'
STAMP = re.compile(r'^(?:(\d{4}-\d\d-\d\d)[ T])?(\d\d:\d\d:\d\d(?:[,.]\d{3,6})?)(?=\s|$)')


class Store:
    """Read only repository-contained, checksummed export files, never origin paths."""
    def __init__(self, root=REPO):
        self.root = Path(root).absolute()
        require(self.root.resolve().is_relative_to(REPO), 'Audit input must stay inside repository')
        self.sources = {}
        manifest = self.read('provenance/export-manifest.json', verify=False)
        checksum = self.text('provenance/export-manifest.sha256', verify=False).split()[0]
        require(self.sources['provenance/export-manifest.json'] == checksum, 'Export manifest checksum mismatch')
        self.identities = {r['destination']: r for r in manifest['files']}
        require(len(self.identities) == len(manifest['files']), 'Duplicate export destinations')

    def path(self, relative):
        require(not Path(relative).is_absolute() and '..' not in Path(relative).parts, 'Unsafe evidence path')
        path = self.root / relative
        require(path.resolve().is_relative_to(self.root.resolve()), 'Evidence path escapes repository')
        return path

    def text(self, relative, verify=True):
        data = self.path(relative).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.sources[relative] = digest
        if verify and relative.startswith('evidence/'):
            identity = self.identities.get(relative)
            require(identity is not None and identity['export_sha256'] == digest and
                    identity['export_bytes'] == len(data), f'Export identity mismatch: {relative}')
        return data.decode('utf-8')

    def read(self, relative, verify=True):
        return json.loads(self.text(relative, verify), parse_float=Decimal)


def operator_attestations(store, selected_runs):
    """Load a scoped user declaration, not an independently verified invoice."""
    declaration = store.read(ATTESTATIONS)
    require(type(declaration['schema']) is int and declaration['schema'] == 1,
            'Unsupported operator attestation schema')
    require(declaration['attested_by'] == 'user' and
            declaration['evidence_status'] == PAID_STATUS, 'Attestation must remain user_attested')
    date.fromisoformat(declaration['attested_on'])
    scope = declaration['scope']
    require(scope['kind'] == 'selected_export' and
            len(scope['selected_runs']) == len(set(scope['selected_runs'])) and
            set(scope['selected_runs']) == set(selected_runs), 'Operator attestation scope mismatch')
    charges, waiver = declaration['charges'], declaration['latency_waiver']
    require(charges['currency'] == 'USD' and number(charges['actual_cash_charges_usd']) == 0,
            'Expected user-attested zero USD cash charges')
    require(charges['saved_bill_equivalent_rates_accurate'] is True and
            charges['rates_status'] == PAID_STATUS and
            charges['independently_invoice_verified'] is False and
            charges['missing_failed_usage'] == 'unknown_not_imputed',
            'Cash attestation must not imply invoice verification or imputed usage')
    require(waiver['status'] == PAID_STATUS and waiver['guidance_type'] == 'verbal_or_private' and
            waiver['public_written_proof'] is False and waiver['independently_verified'] is False,
            'Waiver attestation must remain verbal/private without public written proof')
    require(all(isinstance(q, str) and q.strip() for q in
                (declaration['source'], charges['exact_quote'], waiver['exact_quote'])),
            'Missing operator attestation source or exact quote')
    return declaration


def stamp(line):
    match = STAMP.match(line)
    if not match:
        return None
    day, clock = match.groups()
    try:
        h, m, s = clock.replace(',', '.').split(':')
        require(int(h) < 24 and int(m) < 60 and Decimal(s) < 60, 'Invalid clock')
        seconds = Decimal(int(h) * 3600 + int(m) * 60) + Decimal(s)
        if day:
            seconds += Decimal(date.fromisoformat(day).toordinal() * 86400)
        return {'text': match.group(), 'day': day, 'seconds': seconds}
    except (ValueError, EvidenceError):
        return None


def bounded_interval(lines, start_indices, end_indices):
    """Indices are task-scoped; do not borrow neighboring/interleaved task times."""
    result = {'start_line': None, 'end_line': None, 'start_timestamp': None,
              'end_timestamp': None, 'elapsed_seconds': None,
              'timezone': 'unspecified', 'unknown_reason': None}
    for indices, label in ((start_indices, 'start'), (end_indices, 'end')):
        if len(indices) == 1:
            result[label + '_line'] = indices[0] + 1
            parsed = stamp(lines[indices[0]])
            if parsed:
                result[label + '_timestamp'] = parsed['text']
    if len(start_indices) != 1 or len(end_indices) != 1:
        result['unknown_reason'] = 'missing_or_ambiguous_task_start_or_save_boundary'
        return result
    a, b = start_indices[0], end_indices[0]
    start, end = stamp(lines[a]), stamp(lines[b])
    if start is None or end is None:
        result['unknown_reason'] = 'malformed_or_missing_timestamp'
    elif b <= a or bool(start['day']) != bool(end['day']):
        result['unknown_reason'] = 'unordered_or_mixed_date_boundaries'
    elif end['seconds'] < start['seconds']:
        result['unknown_reason'] = 'end_before_start_no_midnight_assumption'
    else:
        result['elapsed_seconds'] = end['seconds'] - start['seconds']
    return result


def generation_bounds(text, instance):
    lines = text.splitlines()
    image_task = instance.replace('__', '_1776_')
    starts = [i for i, line in enumerate(lines) if 'Starting container with command:' in line
              and re.search(r'\.' + re.escape(image_task) + r'(?=[:\s])', line)]
    # Match both path components: a save for a different task cannot end this one.
    saved = re.compile(r'/' + re.escape(instance) + '/' + re.escape(instance) + r'\.traj\.json[\'\"]?\s*$')
    ends = [i for i, line in enumerate(lines) if 'Saved trajectory to ' in line and saved.search(line)]
    return bounded_interval(lines, starts, ends)


def interval(run, task, phase, kind, source, pointer, elapsed=None, reason=None, **bounds):
    row = {'run_id': run, 'instance_id': task, 'phase': phase, 'kind': kind,
           'source': source, 'coordinate': pointer, 'start_line': None, 'end_line': None,
           'start_timestamp': None, 'end_timestamp': None, 'timezone': 'unspecified',
           'elapsed_seconds': elapsed, 'unknown_reason': reason, 'status': None,
           'overlap_group': f'{run}/{task}', 'additive': False,
           'scope': 'bounded_operational_not_provider_latency_or_intrinsic_speed'}
    row.update(bounds)
    return row


class Ledger:
    """Only newly generated response IDs enter the paid-price candidate union."""
    def __init__(self):
        self.ids = {}
        self.responses = []
        self.excluded_prefixes = []

    def add(self, run, task, responses, source):
        local = set()
        for r in responses:
            require(bool(r.response_id), f'Missing canonical response ID: {source}')
            require(r.response_id not in local, f'Within-run duplicate response ID: {run}/{task}/{r.response_id}')
            local.add(r.response_id)
            previous = self.ids.get(r.response_id)
            if previous is not None:
                category = 'Within-run' if previous['run_id'] == run else 'Cross-run'
                raise EvidenceError(f'{category} duplicate response ID: {r.response_id}; {previous["source"]}; {source}')
            self.ids[r.response_id] = {'run_id': run, 'instance_id': task, 'source': source,
                                       'cost_usd': r.cost_usd}
            self.responses.append(r)

    def exclude_prefix(self, run, task, rows, original, source):
        require(len(rows) <= len(original) and
                [r.response_id for r in rows] == [r.response_id for r in original[:len(rows)]],
                f'Embedded baseline prefix IDs differ: {source}')
        for a, b in zip(rows, original):
            require(a == b, f'Embedded baseline prefix accounting differs: {source}')
        self.excluded_prefixes.append({'run_id': run, 'instance_id': task, 'source': source,
                                      'response_ids': [r.response_id for r in rows],
                                      'excluded_response_count': len(rows),
                                      'reason': 'embedded_baseline_archive_prefix_not_new_API_responses'})


def run_row(run, cohort, role, source):
    return {'run_id': run, 'cohort': cohort, 'policy_role': role,
            'source': source, 'task_attempts': 0, 'available_trajectories': 0,
            'missing_trajectories': 0, 'logical_model_calls_observed': 0,
            'provider_responses': 0, 'unique_response_ids': 0,
            'unobserved_query_responses': 0, 'unknown_response_costs': 0,
            'known_cost_subtotal_usd': Decimal(0), 'response_cost_usd': None,
            'full_historical_cost_usd': None, 'incremental_api_cost_usd': None,
            'actual_paid_cost_usd': None, 'actual_paid_status': 'not_applicable_no_new_model_API',
            'actual_paid_attestation_source': None,
            'adapter_dispatch_reservations': None, 'adapter_dispatch_errors': None,
            'sdk_dispatch_reservations': None, 'failed_dispatch_billing': 'unknown',
            'excluded_embedded_prefix_responses': 0}


def add_totals(row, responses, calls):
    row['task_attempts'] += 1
    row['available_trajectories'] += 1
    row['logical_model_calls_observed'] += calls
    row['provider_responses'] += len(responses)
    row['unique_response_ids'] += len(responses)
    row['unobserved_query_responses'] += calls - len(responses)
    row['unknown_response_costs'] += sum(r.cost_usd is None for r in responses)
    row['known_cost_subtotal_usd'] += sum((r.cost_usd for r in responses if r.cost_usd is not None), Decimal(0))


def phase_responses(trajectory, accounting):
    """Map native accounting to tail IDs, excluding inherited baseline responses."""
    all_rows = trajectory_responses(trajectory)
    native = [Response.from_record(r) for r in accounting['responses']]
    n = len(native)
    require(n <= len(all_rows), 'Native response tail shorter than accounting')
    prefix, tail = (all_rows[:-n], all_rows[-n:]) if n else (all_rows, [])
    for raw, r in zip(native, tail):
        require(replace(raw, response_id=r.response_id) == r, 'Native accounting/trajectory response mismatch')
    calls = integer(accounting['logical_model_queries'])
    require(calls is not None and calls >= n, 'Invalid native logical model queries')
    require(integer(accounting['provider_responses_recorded']) == n, 'Native recorded response mismatch')
    close(sum((r.cost_usd for r in tail if r.cost_usd is not None), Decimal(0)),
          accounting['known_cost_subtotal_usd'], 'Native response subtotal')
    return prefix, tail, calls


def source_equivalence(a, b):
    """Normalize ONLY index-line permission metadata, never source or blob IDs."""
    pattern = re.compile(r'^(index [0-9a-f]+\.\.[0-9a-f]+) (100755|100644)$', re.M)
    am, bm = list(pattern.finditer(a)), list(pattern.finditer(b))
    normalized_a = pattern.sub(r'\1', a)
    normalized_b = pattern.sub(r'\1', b)
    changes = [{'line': x.string.count('\n', 0, x.start()) + 1,
                'A': x.group(), 'B': y.group()} for x, y in zip(am, bm) if x.group() != y.group()]
    equivalent = (a != b and len(am) == len(bm) > 0 and normalized_a == normalized_b
                  and len(changes) == 1 and am[0].group(2) == '100755' and bm[0].group(2) == '100644'
                  and '@@ ' in a)
    return {'classification': 'source_equivalent_index_mode_only' if equivalent else 'not_established',
            'A_sha256': sha256(a), 'B_sha256': sha256(b), 'sha256_differs': sha256(a) != sha256(b),
            'normalized_A_sha256': sha256(normalized_a), 'normalized_B_sha256': sha256(normalized_b),
            'hunks_and_blob_ids_identical': equivalent, 'index_mode_changes': changes,
            'normalization': 'only index OLD..NEW 100755/100644 trailing mode; every other byte retained',
            'official_selection': 'B', 'reselect_A': False}


def audit(root=REPO):
    store = Store(root)
    provenance = store.read('provenance/source-provenance.json')
    exclusions = store.read('provenance/exclusions.json')
    missing = store.read('provenance/missing-artifacts.json')
    expected_runs = set(BASE_RUNS + HIGH_RUNS + (HIGH_EXPORT,) + tuple(NATIVE))
    require(set(provenance['selected_runs']) == expected_runs and
            set(provenance['grader_runs']) == set(GRADES), 'Selected export campaign boundary changed')
    declaration = operator_attestations(store, provenance['selected_runs'])
    api_runs = expected_runs - {HIGH_EXPORT}
    ledger = Ledger()
    rows, times, attempts, baselines, patches, high_tasks = [], [], [], {}, {}, {}
    for run in BASE_RUNS + HIGH_RUNS:
        high = run in HIGH_RUNS
        cohort = 'independent_high' if high else 'primary_chosen_baseline'
        row = run_row(run, cohort, 'included', f'evidence/runs/{run}')
        log_source = f'evidence/runs/{run}/minisweagent.log'
        log = store.text(log_source)
        predictions = store.read(f'evidence/runs/{run}/preds.json')
        # Original failures are expected attempts even though absent from preds.
        tasks = set(predictions)
        tasks.update(i for i, selected in BASELINE_RUNS.items() if selected == run)
        if run == 'c-001':
            tasks.add('pydata__xarray-4094')
        if run == 'd-001':
            tasks.add('astropy__astropy-12907')
        for task in sorted(tasks):
            require(task in BASELINE_RUNS, f'Out-of-bound task: {run}/{task}')
            source = f'evidence/runs/{run}/{task}/{task}.traj.json'
            available = store.path(source).is_file()
            selected = high or BASELINE_RUNS[task] == run
            bounds = generation_bounds(log, task)
            times.append(interval(run, task, 'generation', 'container_dispatch_to_task_trajectory_save',
                                  log_source, 'one-based log lines', **bounds))
            attempt = {'run_id': run, 'instance_id': task, 'policy_role': 'included' if selected else 'excluded_parent_failure',
                       'historical_ledger_included': True, 'trajectory': source if available else None,
                       'known_response_subtotal_usd': None, 'response_cost_usd': None,
                       'full_historical_cost_usd': None, 'unknown_reason': None}
            if not available:
                require(not high and not selected, f'Missing chosen trajectory: {source}')
                expected_path = source.removeprefix('evidence/')
                require(any(m['origin_relative_path'] == expected_path for m in missing['missing']),
                        f'Untracked missing trajectory: {source}')
                row['task_attempts'] += 1
                row['missing_trajectories'] += 1
                attempt['unknown_reason'] = 'tracked_missing_original_failed_attempt_no_usage_saved'
                times[-1]['status'] = 'failed_no_trajectory_saved'
            else:
                trajectory = store.read(source)
                require(trajectory['instance_id'] == task, 'Trajectory identity mismatch')
                responses = trajectory_responses(trajectory)
                calls = integer(trajectory['info']['model_stats']['api_calls'])
                require(calls is not None and calls >= len(responses), 'Invalid baseline calls')
                require(predictions[task]['model_patch'] == trajectory['info']['submission'], 'Baseline patch mismatch')
                close(sum((r.cost_usd for r in responses if r.cost_usd is not None), Decimal(0)),
                      trajectory['info']['model_stats']['instance_cost'], 'Generation subtotal')
                ledger.add(run, task, responses, source)
                add_totals(row, responses, calls)
                subtotal = sum((r.cost_usd for r in responses if r.cost_usd is not None), Decimal(0))
                attempt.update(known_response_subtotal_usd=subtotal,
                               response_cost_usd=subtotal if all(r.cost_usd is not None for r in responses) else None,
                               logical_model_calls=calls, provider_responses=len(responses),
                               exit_status=trajectory['info'].get('exit_status'))
                times[-1]['status'] = trajectory['info'].get('exit_status')
                if high:
                    high_tasks[task] = {'source': source, 'patch': predictions[task]['model_patch'],
                                        'responses': len(responses), 'calls': calls, 'subtotal': subtotal}
                elif selected:
                    baselines[task] = responses
                    patches[task] = predictions[task]['model_patch']
            attempts.append(attempt)
        rows.append(row)

    native_records = {}
    for run, (cohort, role, phase) in NATIVE.items():
        row = run_row(run, cohort, role, f'evidence/runs/{run}/execution-001')
        files = sorted(store.path(row['source']).glob('*/accounting.json'))
        require(bool(files), f'No native accounting: {run}')
        counters = defaultdict(list)
        for path in files:
            task = path.parent.name
            require(task in baselines, 'Out-of-cohort native task')
            base = f'{row["source"]}/{task}'
            source = base + '/accounting.json'
            a = store.read(source)
            result = store.read(base + '/result.json')
            require(result['instance_id'] == task and result['A_sha256'] == sha256(patches[task]), 'Native A identity mismatch')
            traj_source = base + f'/{phase}.traj.json'
            trajectory = store.read(traj_source)
            prefix, responses, calls = phase_responses(trajectory, a)
            if prefix:
                ledger.exclude_prefix(run, task, prefix, baselines[task], traj_source)
            ledger.add(run, task, responses, traj_source)
            add_totals(row, responses, calls)
            row['excluded_embedded_prefix_responses'] += len(prefix)
            own = a.get('own_dispatch_counters') or a.get('pilot_dispatch_counters') or {}
            counters['adapter_dispatch_reservations'].append(integer(own.get('reservations')))
            counters['adapter_dispatch_errors'].append(integer(own.get('errors')))
            counters['sdk_dispatch_reservations'].append(integer(a.get('sdk_dispatch_reservations')))
            elapsed = number(a.get('elapsed_seconds'))
            times.append(interval(run, task, phase, 'saved_phase_elapsed_metadata', source,
                                  '/elapsed_seconds', elapsed,
                                  None if elapsed is not None else 'saved_phase_elapsed_absent',
                                  status=result.get('native_status') or result.get('gate', {}).get('status')))
            # Replays are suboperations, possibly also embedded in result/checks.
            replay_path = base + '/replays.json'
            if store.path(replay_path).is_file():
                for index, replay in enumerate(store.read(replay_path)):
                    elapsed = number(replay.get('elapsed_seconds'))
                    times.append(interval(run, task, 'verification', 'saved_public_replay_elapsed', replay_path,
                                          f'/{index}/elapsed_seconds', elapsed,
                                          None if elapsed is not None else 'replay_elapsed_not_saved',
                                          status=replay.get('replay_status') or replay.get('reason_code')))
            checks_source = base + '/checks.json'
            checks = store.read(checks_source)
            # Repair checks are controller attestations, not timed test executions.
            if phase == 'repair':
                for index, check in enumerate(checks):
                    elapsed = number(check.get('elapsed_seconds'))
                    times.append(interval(run, task, 'verification', 'saved_controller_check', checks_source,
                                          f'/{index} ({check.get("kind", "unknown")})', elapsed,
                                          None if elapsed is not None else 'controller_check_only_no_elapsed_saved',
                                          status='succeeded' if check.get('succeeded') is True else check.get('reason_code')))
            native_records[(run, task)] = (result, trajectory, traj_source, calls)
        for field, values in counters.items():
            row[field] = sum(values) if all(v is not None for v in values) else None
        rows.append(row)

    # Export prices describe the SAME high-generation response cohort, not new calls.
    export_source = f'evidence/runs/{HIGH_EXPORT}/predictions.accounting.json'
    export = store.read(export_source)
    require(set(export['tasks']) == set(high_tasks), 'Derived high export task set mismatch')
    predictions = [json.loads(line) for line in store.text(f'evidence/runs/{HIGH_EXPORT}/predictions.jsonl').splitlines() if line.strip()]
    require(len(predictions) == len({p['instance_id'] for p in predictions}) == len(high_tasks), 'Duplicate/missing high export prediction IDs')
    require({p['instance_id'] for p in predictions} == set(high_tasks), 'High export prediction cohort mismatch')
    for prediction in predictions:
        task = prediction['instance_id']
        raw, derived = high_tasks[task], export['tasks'][task]
        require(prediction['model_patch'] == raw['patch'], 'Derived export patch mismatch')
        identity = store.identities[raw['source']]
        require(derived['trajectory_sha256'] == identity['original_sha256'], 'Derived export trajectory identity mismatch')
        require(derived['provider_responses'] == raw['responses'] and derived['logical_model_calls'] == raw['calls'], 'Derived export task counts mismatch')
        close(raw['subtotal'], derived['known_cost_subtotal_usd'], 'Derived export task subtotal')
    high_total = sum((r['known_cost_subtotal_usd'] for r in rows if r['cohort'] == 'independent_high'), Decimal(0))
    close(high_total, export['known_cost_subtotal_usd'], 'Derived high export subtotal')
    require(sum(r['provider_responses'] for r in rows if r['cohort'] == 'independent_high') ==
            sum(t['provider_responses'] for t in export['tasks'].values()),
            'Derived export response count mismatch')
    row = run_row(HIGH_EXPORT, 'derived_high_export', 'derived_export', export_source)
    row.update(incremental_api_cost_usd=Decimal(0), failed_dispatch_billing='not_applicable_no_new_model_queries')
    rows.append(row)
    times.append(interval(HIGH_EXPORT, '', 'export', 'derived_export', export_source, '/',
                          reason='no_export_elapsed_saved_not_an_additional_model_run'))

    for run in GRADES:
        row = run_row(run, 'grading', 'grading', f'evidence/grader/{run}')
        row.update(incremental_api_cost_usd=Decimal(0), failed_dispatch_billing='not_applicable_no_model_API')
        if run == HIGH_GRADE:
            tasks = {t: {} for t in BASELINE_RUNS}
        else:
            performance = store.read(f'evidence/grader/{run}/performance.json')
            tasks = {t['instance_id']: t for t in performance['tasks'] if t['selected']}
        logs = list(store.path(row['source']).rglob('run_instance.log'))
        by_task = defaultdict(list)
        for path in logs:
            by_task[path.parent.name].append(path)
        for task, data in sorted(tasks.items()):
            row['task_attempts'] += 1
            paths = by_task[task]
            status = data.get('grading_status')
            require(len(paths) <= 1, 'Ambiguous task grading log')
            if paths:
                report = paths[0].with_name('report.json')
                if report.is_file():
                    record = store.read(str(report.relative_to(store.root)))
                    require(set(record) == {task}, 'Grader report task mismatch')
                    resolved = record[task]['resolved']
                    require(isinstance(resolved, bool), 'Invalid grader status')
                    reported_status = 'resolved' if resolved else 'unresolved'
                    require(status is None or status == reported_status, 'Grader status mismatch')
                    status = reported_status
                source = str(paths[0].relative_to(store.root))
                text = store.text(source)
                require(text.startswith('# Export derivative: timestamped status messages only;'), 'Unstripped grader log refused')
                lines = text.splitlines()
                starts = [i for i, l in enumerate(lines) if f'Creating container for {task}...' in l]
                ends = [i for i, l in enumerate(lines) if ' removed successfully.' in l and f'sweb.eval.{task}.' in l]
                bounds = bounded_interval(lines, starts, ends)
                times.append(interval(run, task, 'grading', 'grader_container_create_to_removed', source,
                                      'one-based status-only log lines', status=status, **bounds))
                runtimes = [(i, re.search(r'Test runtime: (\d+(?:\.\d+)?) seconds', l)) for i, l in enumerate(lines)]
                for i, m in runtimes:
                    if m:
                        times.append(interval(run, task, 'grading', 'grader_reported_test_runtime', source,
                                              f'line {i + 1}', Decimal(m.group(1)), status=status))
            else:
                times.append(interval(run, task, 'grading', 'grader_container_create_to_removed',
                                      f'evidence/grader/{run}/performance.json', f'/tasks/{task}',
                                      reason=f'no_saved_task_grading_log_status_{data.get("grading_status", "unknown")}', status=status))
        rows.append(row)

    for row in rows:
        if row['run_id'] in api_runs:
            row.update(actual_paid_cost_usd=number(declaration['charges']['actual_cash_charges_usd']),
                       actual_paid_status=declaration['evidence_status'],
                       actual_paid_attestation_source=ATTESTATIONS)
        if row['available_trajectories'] and not row['unknown_response_costs']:
            row['response_cost_usd'] = row['known_cost_subtotal_usd']
        # Even complete response prices do not establish failed-dispatch billing.
        row['known_cost_subtotal_usd'] = row['known_cost_subtotal_usd'].quantize(Decimal('.00000001'))
        if row['response_cost_usd'] is not None:
            row['response_cost_usd'] = row['response_cost_usd'].quantize(Decimal('.00000001'))

    cohorts = {name: sum((r['known_cost_subtotal_usd'] for r in rows if r['cohort'] == name), Decimal(0))
               for name in EXPECTED_COHORTS}
    require(cohorts == EXPECTED_COHORTS, f'Known cohort price reconciliation failed: {cohorts}')
    known = sum((r.cost_usd for r in ledger.responses if r.cost_usd is not None), Decimal(0)).quantize(Decimal('.00000001'))
    require(known == sum(cohorts.values()), 'Unique response union differs from cohort sums')
    primary = sum((cohorts[n] for n in ('primary_chosen_baseline', 'primary_high_fresh_review', 'primary_first_repair')), Decimal(0))

    task = 'pydata__xarray-4094'
    result, trajectory, source, calls = native_records[(REPAIR_RUN, task)]
    equivalent = source_equivalence(patches[task], result['selected_patch'])
    require(equivalent['classification'] == 'source_equivalent_index_mode_only', 'Xarray source equivalence changed')
    # Use an already exported public tool observation, never grader test bodies.
    prefix_messages = integer(trajectory['info']['prefix_message_count'])
    assertion = None
    for i, message in enumerate(trajectory['messages']):
        if i < prefix_messages or message.get('role') not in ('user', 'tool'):
            continue
        for j, line in enumerate((message.get('content') or '').splitlines()):
            if line.strip() == 'AssertionError' and '<returncode>1</returncode>' in message['content']:
                prior = trajectory['messages'][i - 1] if i else {}
                matched = [c for c in prior.get('tool_calls', [])
                           if c.get('id') == message.get('tool_call_id')]
                require(len(matched) == 1, 'Public assertion tool-call association missing')
                arguments = json.loads(matched[0]['function']['arguments'])
                command = arguments.get('command', '')
                safe_line = 'assert unstacked.identical(D)'
                require(safe_line in command.splitlines(), 'Public assertion source not established')
                assertion = {'source': source, 'coordinate': f'/messages/{i}/content line {j + 1}',
                             'quote': 'AssertionError', 'returncode': 1,
                             'assertion_quote': safe_line,
                             'assertion_coordinate': f'/messages/{i - 1}/tool_calls/0/function/arguments (decoded command line {command.splitlines().index(safe_line) + 1})',
                             'kind': 'saved_public_model_tool_reproducer_failure',
                             'not_hidden_or_gold_tests': True}
                break
        if assertion:
            break
    require(assertion is not None, 'Saved public Xarray assertion missing')
    reports = sorted(store.path(f'evidence/grader/{REPAIR_GRADE}').rglob(f'{task}/report.json'))
    require(len(reports) == 1, 'Missing Xarray repair grade')
    grade_source = str(reports[0].relative_to(store.root))
    require(store.read(grade_source)[task]['resolved'] is False, 'Xarray official grade changed')
    grade_patch = str(reports[0].with_name('patch.diff').relative_to(store.root))
    require(store.text(grade_patch) == result['selected_patch'], 'Xarray official graded B differs')
    equivalent.update(instance_id=task, logical_model_calls=calls, official_grading_status='unresolved',
                      grade_source=grade_source, public_failed_assertion=assertion,
                      A_source=f'evidence/runs/{BASELINE_RUNS[task]}/preds.json#/{task}/model_patch',
                      B_source=f'evidence/runs/{REPAIR_RUN}/execution-001/{task}/result.json#/selected_patch')

    known_times = Counter(t['kind'] for t in times if t['elapsed_seconds'] is not None)
    unknown_times = Counter(t['kind'] for t in times if t['elapsed_seconds'] is None)
    summary = {
        'schema': 2,
        'operator_attestations': {'source': ATTESTATIONS, 'sha256': store.sources[ATTESTATIONS],
                                  'declaration': declaration},
        'boundary': {'declaration': 'Selected exported campaigns only; includes controls, repeat repair, and all available original baseline attempts plus tracked original failures.',
                     'selected_runs': provenance['selected_runs'], 'grader_runs': list(GRADES),
                     'outside_boundary': 'All unselected campaigns, debugging and other provider use; not enumerated or inferred.',
                     'exporter_exclusions_source': 'provenance/exclusions.json',
                     'exporter_exclusions_scope': exclusions['scope'],
                     'exporter_excluded_file_count': len(exclusions['files']),
                     'no_origin_paths_followed': True},
        'spend': {'known_unique_response_price_usd': known, 'cohort_known_response_prices_usd': cohorts,
                  'primary_chosen_pipeline_known_response_price_usd': primary,
                  'primary_definition': 'chosen baseline + high fresh review + first repair; not independent high generation',
                  'unique_response_ids': len(ledger.ids),
                  'unknown_response_costs': sum(r.cost_usd is None for r in ledger.responses),
                  'unobserved_query_responses': sum(r['unobserved_query_responses'] for r in rows),
                  'missing_original_attempts': sum(r['missing_trajectories'] for r in rows),
                  'full_historical_cost_usd': None,
                  'actual_paid_cost_usd': number(declaration['charges']['actual_cash_charges_usd']),
                  'actual_paid_status': declaration['evidence_status'],
                  'actual_paid_attestation_source': ATTESTATIONS,
                  'actual_paid_scope': declaration['scope'],
                  'independently_invoice_verified': declaration['charges']['independently_invoice_verified'],
                  'saved_bill_equivalent_rates_status': declaration['charges']['rates_status'],
                  'interpretation': 'Saved bill-equivalent response prices with accurate rates attested by the user; not a provider invoice. Selected-run model-API cash charges are user-attested zero. Missing/failed usage and bill-equivalent costs remain unknown, never imputed.',
                  'budget_overspend_evidence': 'none established; selected-run model-API cash charges are user-attested zero, not independent $100 invoice verification or a whole-account reconciliation'},
        'response_id_audit': {'canonical_within_run_duplicates': [], 'canonical_cross_run_duplicates': [],
                              'missing_canonical_ids': [], 'on_canonical_duplicate': 'fail before publishing',
                              'canonical_unique_union': ledger.ids,
                              'excluded_embedded_prefixes': ledger.excluded_prefixes,
                              'excluded_derived_export': HIGH_EXPORT,
                              'archive_prefixes_charged_again': False},
        'run_ledger': rows, 'historical_generation_attempts': attempts,
        'timing': {'known_intervals_by_kind': dict(known_times), 'unknown_intervals_by_kind': dict(unknown_times),
                   'intervals': times, 'parallel_wall_time_sum': None, 'end_to_end_pipeline_seconds': None,
                   'latency_waiver': declaration['latency_waiver'],
                   'rules': 'Task-scoped container dispatch to exact trajectory save; timestamps have unspecified timezone. Undated decreasing clocks are unknown, not presumed midnight. Saved phase/replay/check/grader metadata are separate overlapping interval kinds, never additive. No provider latency, intrinsic speed, hypothetical query-budget runtime, or genuine end-to-end latency inferred.'},
        'xarray_source_equivalence': equivalent,
        'external_fact_gaps': ['provider invoice and verbal/private waiver not independently verified; no public written waiver proof',
                               'failed-dispatch bill-equivalent usage/prices and SDK retry counts unknown where not saved',
                               'original Astropy/Xarray trajectories and usage absent',
                               'unselected campaigns and whole-account charges outside attestation scope',
                               'controller-only repair checks have no saved elapsed duration'],
        'sources_sha256': dict(sorted(store.sources.items())),
    }
    return summary, rows, times


def json_default(value):
    if isinstance(value, Decimal):
        return str(value)  # Exact decimal strings: no float round trips.
    raise TypeError(type(value).__name__)


def csv_text(rows):
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator='\n')
    writer.writeheader()
    for row in rows:
        writer.writerow({k: '' if v is None else str(v).lower() if isinstance(v, bool) else v
                         for k, v in row.items()})
    return stream.getvalue()


def render(root=REPO):
    summary, rows, times = audit(root)
    spend = summary['spend']
    timing = summary['timing']
    attestation = summary['operator_attestations']
    declaration = attestation['declaration']
    cohorts = '\n'.join(f'| {k} | {v:.8f} |' for k, v in spend['cohort_known_response_prices_usd'].items())
    known = '\n'.join(f'| {k} | {v} | {timing["unknown_intervals_by_kind"].get(k, 0)} |'
                      for k, v in timing['known_intervals_by_kind'].items())
    unknown_only = '\n'.join(f'| {k} | 0 | {v} |' for k, v in timing['unknown_intervals_by_kind'].items()
                             if k not in timing['known_intervals_by_kind'])
    report = f'''# Offline operational audit

## Boundary and spend

This ledger covers **only the 18 selected exported run directories and three grading campaigns**.
It includes seven original/replacement baseline directories (all available trajectories and two tracked
original Astropy/Xarray failures), five independent high-generation shards, their derived export,
three review settings, and both repair runs. Controls and repeat repair are historical spend, not
extra successes in the chosen pipeline. The original parent failures are excluded from policy
selection but retained in the full historical ledger with **unknown**, not zero, usage and
bill-equivalent costs. Their cash charges are covered separately by the user attestation below.
No other campaign/debugging/provider activity is included or inferred. `provenance/exclusions.json`
lists omitted files within selected trees; all unselected run directories are outside the export,
not a workspace-wide inventory. No origin path was followed.

| Unique response-price cohort | Known USD |
| --- | ---: |
{cohorts}

**Chosen raw pipeline known subtotal: ${spend['primary_chosen_pipeline_known_response_price_usd']:.8f}.**
**All selected unique known response prices: ${spend['known_unique_response_price_usd']:.8f}**
across {spend['unique_response_ids']} unique response IDs. These are recorded bill-equivalent prices,
not actual paid charges or an invoice. The independent high generation is a separate cohort;
its export is nonincremental, with zero *additional model API* cost, not a new paid run.
Grading likewise uses no model API; compute charges are not established by that fact.
There are {spend['unobserved_query_responses']} logical queries without a saved response and two
missing original attempt trajectories. The known subtotal is not a complete historical cost.
Own adapter reservation/error counters are reported only when saved; shared concurrent ledger
deltas are not used as task-only or HTTP counts. No real operational ledger is accessed.

Actual selected-run model-API cash charges are **${spend['actual_paid_cost_usd']} USD**,
status `{spend['actual_paid_status']}`, based on the user's {declaration['attested_on']}
question-tool clarification: "{declaration['charges']['exact_quote']}".
The versioned declaration is `{ATTESTATIONS}` (SHA-256
`{attestation['sha256']}`), loaded and included in the JSON audit, not immutable export evidence.
It attests zero actual cash charges for all selected experiment model-API runs (including controls,
repeat repair and missing/failed attempts), and accurate saved bill-equivalent rates. It does **not**
fill in missing tokens, responses, failed-dispatch prices, or full historical bill-equivalent costs.
Non-API export/grading rows retain null cash charges: zero additional API usage does not establish
compute billing. Unselected campaigns, other provider activity and host/grader compute are outside
this attestation's scope. The selected-run cash claim is satisfied by **user attestation**, not an
independently verified provider invoice, free-tier eligibility determination, or $100 reconciliation.
There is **no established evidence of overspend here**; no whole-account budget conclusion is drawn.

The latency-waiver answer was "{declaration['latency_waiver']['exact_quote']}" on the same date,
status `{declaration['latency_waiver']['status']}`. This records verbal/private guidance with **no
public written proof**, not independently verified provider policy or measured latency compliance.

Canonical within-run/cross-run duplicate response IDs are fatal before output publication.
Expected embedded baseline archive prefixes are verified against the selected baseline IDs and
response metadata, listed in JSON, and excluded from charging again. The high export describes
the same response set and is not added to the unique union.

## Bounded operational intervals

| Interval kind | Known | Unknown |
| --- | ---: | ---: |
{known}
{unknown_only}

Generation bounds use each task's image/container dispatch log line through exactly that task's
trajectory-save line, never a neighboring or interleaved task. For high Django-11999 in
`a-baseline-high-steps100-001/minisweagent.log`, lines 4–6 give
`2026-11-26 19:21:26,219` → `2026-11-26 19:30:43,041`, **556.822 seconds**.
All log coordinates are one-based; metadata coordinates are JSON pointers (array indices zero-based).
Timezones are **unspecified**, not guessed UTC. Date-less same-day durations require ordered,
unambiguous times; an end clock before the start remains unknown rather than assuming midnight.

Saved review/repair elapsed metadata are reported separately from generation logs. Replay timings,
controller checks, grader container-create-to-removed bounds, and grader-reported test runtimes
are distinct kinds. They can overlap or repeat equivalent metadata and **must not be added**.
Repair restore/cleanup attestations without elapsed fields remain unknown, not fabricated timed
verification. Grader logs are the export's timestamped status-only derivatives, with test/patch
bodies stripped. Missing bounds are retained with reasons in CSV and JSON.

These are operational bounds including local orchestration, tools, retries/waits where enclosed,
not intrinsic model speed, provider response latency, query-budget-cut runtime, or verified genuine
end-to-end pipeline elapsed time. Parallel wall times are never summed.

## Xarray A/B source equivalence, not reselection

The JSON audit verifies differing patch SHA-256 values but identical source hunks and blob IDs.
The only byte difference is the `index` line mode `100755` → `100644`; pure Git-diff metadata
normalization makes the patches identical. This establishes source equivalence, not full repository
mode equivalence or correctness. **Official B remains selected, 19 repair calls, unresolved.**
A saved public model-tool reproducer still emitted `AssertionError`; the precise safe excerpt,
trajectory message/content-line coordinate, patch identities, mode lines, and official grade source
are in `results/operational_audit.json`. No hidden/gold test body is copied.

## Offline reproduction and gaps

Use Python 3.12+ as `$PY` (available in this workspace at `../.venv-baseline/bin/python`).
Run `$PY -I -B tools/analyze_operations.py` from this repository; add `--check` for read-only
byte-for-byte verification. The command uses only stdlib and local selected export data. It does
not call a provider, Docker, grading, network, credentials, a real quota ledger, or Git.
Outputs are only `results/operational_intervals.csv`, `results/experiment_spend.csv`,
`results/operational_audit.json`, and this report; evidence/provenance/implementation and other
analyses remain immutable. The separate operator declaration is a read-only generator input.
JSON records checksums for every input read, including that declaration.

Outstanding external facts: independent invoice confirmation (distinct from the satisfied user-attested
selected-run cash claim), public written waiver proof, missing original-failure usage, failed-dispatch
bill-equivalent prices/unsaved SDK retries, and activity outside the selected export.
'''
    return dict(zip(ARTIFACTS, (csv_text(times), csv_text(rows),
                               json.dumps(summary, default=json_default, sort_keys=True, indent=2,
                                          allow_nan=False) + '\n', report)))


def immutable_roots(extra=()):
    """Protect physical input aliases without traversing anything outside this repo."""
    roots = {(REPO / p).resolve() for p in
             ('evidence', 'provenance', 'implementation', 'study', 'tools', 'tests', ATTESTATIONS)}
    pending = [REPO / 'evidence', REPO / 'provenance', *(Path(p) for p in extra)]
    scanned = set()
    while pending:
        root = pending.pop().resolve()
        roots.add(root)
        if root in scanned or not root.is_relative_to(REPO):
            continue
        scanned.add(root)
        for directory, dirs, files in os.walk(root, followlinks=False):
            for name in dirs + files:
                path = Path(directory) / name
                if path.is_symlink():
                    target = path.resolve()
                    roots.add(target)
                    if target.is_relative_to(REPO) and target not in scanned:
                        pending.append(target)
    return frozenset(roots)


def output_paths(output_root=REPO, protected_roots=()):
    """Validate all destinations before making any directory or replacing a file."""
    root = Path(output_root).absolute()
    require(root.resolve().is_relative_to(REPO), 'Output root must stay inside repository')
    protected = immutable_roots(protected_roots)
    paths = {}
    for name in ARTIFACTS:
        path = root / name
        resolved = path.resolve()
        require(resolved.is_relative_to(REPO), 'Output escapes repository')
        require(not any(resolved.is_relative_to(p) for p in protected), 'Output overlaps immutable input/code tree')
        # Do not redirect any published artifact through a symlink, even internally.
        require(all(not p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(REPO)), 'Symlink output refused')
        require(not path.exists() or path.is_file() and path.stat().st_nlink == 1, 'Nonregular or hardlinked output refused')
        paths[name] = path
    return paths


def generate(output_root=REPO, check=False):
    paths = output_paths(output_root)
    content = render()
    if check:
        stale = [name for name, path in paths.items() if not path.is_file() or path.read_bytes() != content[name].encode('utf-8')]
        require(not stale, 'Missing/stale operational outputs: ' + ', '.join(stale))
    else:
        for name, path in paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            # Fixed destinations only; never a filename derived from raw evidence.
            with path.open('w', encoding='utf-8', newline='') as stream:
                stream.write(content[name])
    return len(content)
