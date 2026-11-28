"""Strict, portable selection and provenance checks for the archived study."""
from dataclasses import dataclass
import csv
import hashlib
import json
from pathlib import Path

from .accounting import EvidenceError, Response, close, integer, number, trajectory_responses

BASELINE_RUNS = {
    'django__django-11999': 'a-001', 'sympy__sympy-18621': 'a-001',
    'django__django-11001': 'b-001', 'pytest-dev__pytest-7168': 'b-001',
    'sympy__sympy-14396': 'c-001', 'scikit-learn__scikit-learn-13142': 'd-001',
    'psf__requests-1963': 'e-001', 'scikit-learn__scikit-learn-12471': 'e-001',
    'pydata__xarray-4094': 'c-missing-001', 'astropy__astropy-12907': 'd-missing-001',
}
REVIEW_RUNS = {
    'high_fresh': 'review-pilot-high-q30-fresh20261125-161509',
    'minimal_fresh': 'review-pilot-minimal-q30-fresh20261125-174138',
    'high_history': 'review-pilot-high-q30-history-20261125-190829',
}
REPAIR_RUN = 'repair-fresh-20261125-215551'
SECONDARY_REPAIR_RUN = 'repair-fresh-20261125-225753'
HIGH_EXPORT = 'export-baseline-high-steps100-001'
HIGH_GRADE = 'grade-baseline-high-20261126-214154'
HIGH_HARNESS = 'baseline-high-20261126-214154'
MODEL = 'gemini/gemini-3.5-flash-lite'
MODEL_DIR = MODEL.replace('/', '__')
REPAIR_GRADE = 'repair-evaluation-20261125-215551'


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


class EvidenceStore:
    def __init__(self, evidence, grader=None):
        self.base = Path(evidence).resolve()
        self.runs = self.base / 'runs' if (self.base / 'runs').is_dir() else self.base
        self.grader = Path(grader).resolve() if grader else self.base / 'grader'
        if (self.grader / 'runs').is_dir():
            self.grader = self.grader / 'runs'
        self.sources = {}
        self.export_identities = {}
        # Sanitized portable derivatives intentionally retain frozen original
        # hashes. Bind both identities through the exporter's checksummed map;
        # do not rewrite archived manifests or pretend derivative bytes match.
        provenance = self.base.parent / 'provenance'
        export_path = provenance / 'export-manifest.json'
        if self.base.name == 'evidence' and export_path.is_file():
            raw = export_path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            expected = (provenance / 'export-manifest.sha256').read_text(encoding='utf-8').split()[0]
            require(digest == expected, 'Portable export manifest checksum mismatch')
            manifest = json.loads(raw)
            for row in manifest['files']:
                destination = row['destination']
                require(destination not in self.export_identities, 'Duplicate export identity')
                self.export_identities[destination] = row
            self.sources['provenance/export-manifest.json'] = digest

    def verify_original_hash(self, relative, expected, grading=False):
        link = self.link(relative, grading)
        actual = sha256(self.read_text(relative, grading))
        if actual == expected:
            return
        identity = self.export_identities.get(link)
        require(identity is not None and identity['export_sha256'] == actual and
                identity['original_sha256'] == expected,
                f'Original/export artifact hash mismatch: {link}')

    def path(self, relative, grading=False):
        root = self.grader if grading else self.runs
        path = root / relative
        require(path.resolve().is_relative_to(root.resolve()), 'Evidence path escapes its root')
        return path

    def link(self, relative, grading=False):
        return 'evidence/' + ('grader/' if grading else 'runs/') + str(relative)

    def read_text(self, relative, grading=False):
        p = self.path(relative, grading)
        try:
            content = p.read_bytes()
        except OSError as exc:
            raise EvidenceError(f'Missing/unreadable evidence: {p}') from exc
        link = self.link(relative, grading)
        self.sources[link] = hashlib.sha256(content).hexdigest()
        if self.export_identities:
            identity = self.export_identities.get(link)
            require(identity is not None and identity['export_sha256'] == self.sources[link] and
                    identity['export_bytes'] == len(content), f'Portable evidence hash/size mismatch: {link}')
        try:
            return content.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise EvidenceError(f'Invalid UTF-8 evidence: {p}') from exc

    def read(self, relative, grading=False):
        try:
            return json.loads(self.read_text(relative, grading))
        except json.JSONDecodeError as exc:
            raise EvidenceError(f'Invalid JSON evidence: {relative}: {exc}') from exc

    def jsonl(self, relative, grading=False):
        try:
            rows = [json.loads(line) for line in self.read_text(relative, grading).splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise EvidenceError(f'Invalid JSONL evidence: {relative}: {exc}') from exc
        result = {r['instance_id']: r for r in rows}
        require(len(result) == len(rows), f'Duplicate prediction IDs: {relative}')
        return result


@dataclass
class Phase:
    instance_id: str
    phase: str
    run_id: str
    responses: list
    logical_model_calls: int
    source: str
    patch: str = ''
    exit_status: str | None = None
    elapsed_seconds: object = None
    adapter_dispatch_reservations: int | None = None
    adapter_dispatch_errors: int | None = None
    sdk_dispatch_reservations: int | None = None
    stop_reason: str | None = None
    A_sha256: str | None = None


def load_baseline(store):
    phases = {}
    predictions = {}
    for instance, run in BASELINE_RUNS.items():
        relative = f'{run}/{instance}/{instance}.traj.json'
        trajectory = store.read(relative)
        require(trajectory.get('instance_id') == instance, f'Trajectory identity mismatch: {relative}')
        info = trajectory['info']
        require(info['config']['model']['model_name'] == MODEL and
                not info['config']['model']['model_kwargs'].get('reasoning_effort'),
                f'Baseline is not the provider-default model configuration: {relative}')
        calls = integer(info['model_stats']['api_calls'])
        require(calls is not None, 'Baseline logical model call count is unknown')
        responses = trajectory_responses(trajectory)
        require(calls >= len(responses), f'Responses exceed queries: {instance}')
        if run not in predictions:
            predictions[run] = store.read(f'{run}/preds.json')
        pred = predictions[run].get(instance)
        require(isinstance(pred, dict), f'Missing selected prediction: {run}/{instance}')
        require(pred.get('model_name_or_path') == MODEL, f'Unexpected prediction model: {run}/{instance}')
        patch = pred.get('model_patch', '')
        require(patch == info.get('submission', ''), f'Prediction/trajectory patch mismatch: {instance}')
        p = Phase(instance, 'baseline', run, responses, calls, store.link(relative), patch, info.get('exit_status'))
        close(sum((r.cost_usd for r in responses if r.cost_usd is not None), number(0)),
              info['model_stats']['instance_cost'], f'Baseline response costs: {instance}')
        phases[instance] = p
    return phases


def cap_baseline(phases, limit=100):
    from dataclasses import replace
    result = {}
    for instance, p in phases.items():
        if p.logical_model_calls > limit:
            require(len(p.responses) >= limit, f'Cannot verify complete first {limit} queries: {instance}')
            result[instance] = replace(p, phase='baseline_cap100', responses=p.responses[:limit],
                                       logical_model_calls=limit, patch='', exit_status='DNF_at_100_queries',
                                       elapsed_seconds=None)
        else:
            require(len(p.responses) == p.logical_model_calls,
                    f'Unobserved call prevents complete capped accounting: {instance}')
            result[instance] = replace(p, phase='baseline_cap100')
    return result


def load_native_phase(store, run, phase, baseline):
    root = store.path(f'{run}/execution-001')
    require(root.is_dir(), f'Missing native execution evidence: {run}')
    paths = sorted(root.glob('*/accounting.json'))
    require(bool(paths), f'No native accounting found: {run}')
    result = {}
    for path in paths:
        instance = path.parent.name
        require(instance in baseline, f'Out-of-cohort native task: {instance}')
        relative = f'{run}/execution-001/{instance}'
        accounting = store.read(relative + '/accounting.json')
        record = store.read(relative + '/result.json')
        require(record.get('instance_id') == instance, f'Result identity mismatch: {relative}')
        require(record.get('A_sha256') == sha256(baseline[instance].patch),
                f'Original A patch provenance mismatch: {relative}')
        responses = [Response.from_record(r) for r in accounting['responses']]
        calls = integer(accounting['logical_model_queries'])
        require(calls is not None and calls >= len(responses), f'Invalid native call count: {relative}')
        require(integer(accounting['provider_responses_recorded']) == len(responses),
                f'Native response count mismatch: {relative}')
        close(sum((r.cost_usd for r in responses if r.cost_usd is not None), number(0)),
              accounting['known_cost_subtotal_usd'], f'Native response subtotal: {relative}')
        # Native trajectories can contain inherited baseline prefixes. Accounting
        # describes only this phase's new logical queries; never count the prefix.
        counters = accounting.get('own_dispatch_counters') or accounting.get('pilot_dispatch_counters') or {}
        p = Phase(instance, phase, run, responses, calls, store.link(relative + '/accounting.json'),
                  record.get('selected_patch') or '', record.get('native_status'),
                  number(accounting.get('elapsed_seconds')), integer(counters.get('reservations')),
                  integer(counters.get('errors')), integer(accounting.get('sdk_dispatch_reservations')),
                  record.get('review_stop_reason'), record['A_sha256'])
        result[instance] = p
    return result


def require_unique_ids(ids, description):
    seen = set()
    for instance in ids:
        require(instance not in seen, f'Duplicate {description} instance ID: {instance}')
        seen.add(instance)
    return seen


def read_performance(store, run):
    data = store.read(f'{run}/performance.json', True)
    manifest = store.read(f'{run}/manifest.json', True)
    evaluation = store.read(f'{run}/evaluation.json', True)
    require(data['evaluation']['run_id'] == evaluation['run_id'], f'Conflicting grader run: {run}')
    store.verify_original_hash(f'{run}/evaluation.json', data['evaluation_sha256'], True)
    store.verify_original_hash(f'{run}/manifest.json', data['manifest_sha256'], True)
    selected_ids = require_unique_ids(manifest['selected_ids'], 'grader manifest selected')
    if 'cohort_ids' in manifest:
        require_unique_ids(manifest['cohort_ids'], 'grader manifest cohort')
    require_unique_ids((t['instance_id'] for t in data['tasks']
                        if t['selected'] or t['instance_id'] in selected_ids), 'grader JSON')
    tasks = {t['instance_id']: t for t in data['tasks'] if t['selected']}
    require(set(tasks) == selected_ids, f'Grader selection mismatch: {run}')
    rows = list(csv.DictReader(store.read_text(f'{run}/performance.csv', True).splitlines()))
    require_unique_ids((r['instance_id'] for r in rows
                        if r['selected'].lower() == 'true' or r['instance_id'] in selected_ids), 'grader CSV')
    csv_tasks = {r['instance_id']: r for r in rows if r['selected'].lower() == 'true'}
    require(set(csv_tasks) == set(tasks), f'Grader CSV selection mismatch: {run}')
    for instance, task in tasks.items():
        require(csv_tasks[instance]['grading_status'] == task['grading_status'],
                f'Grader JSON/CSV outcome mismatch: {instance}')
    require(sum(t['grading_status'] == 'resolved' for t in tasks.values()) == data['counts']['resolved'],
            f'Grader resolved count mismatch: {run}')
    store.verify_original_hash(f'{run}/predictions.jsonl', manifest['files']['predictions.jsonl'], True)
    predictions = store.jsonl(f'{run}/predictions.jsonl', True)
    require(set(predictions).issubset(tasks), f'Unexpected grader predictions: {run}')
    harness_id = evaluation['run_id']
    require('/' not in harness_id and '..' not in harness_id, 'Invalid harness run identity')
    for instance, task in tasks.items():
        if task['grading_status'] not in ('resolved', 'unresolved'):
            continue
        prefix = f'{run}/evaluation/{harness_id}/logs/evaluation/{harness_id}/{MODEL_DIR}/{instance}'
        report = store.read(prefix + '/report.json', True)
        require(set(report) == {instance}, f'Grader report identity mismatch: {instance}')
        resolved = report[instance]['resolved']
        require(isinstance(resolved, bool) and resolved == (task['grading_status'] == 'resolved'),
                f'Grader performance/report mismatch: {run}/{instance}')
        require(store.read_text(prefix + '/patch.diff', True) == predictions[instance]['model_patch'],
                f'Grader report patch mismatch: {run}/{instance}')
    return tasks, manifest, predictions


def verify_baseline_grades(store, baseline):
    tasks, manifest, predictions = read_performance(store, 'eval-001')
    require(set(tasks) == set(baseline), 'Baseline grader is not the full ten-task cohort')
    for instance, p in baseline.items():
        graded_patch = predictions.get(instance, {}).get('model_patch', '')
        require(graded_patch == p.patch, f'Baseline grader prediction hash mismatch: {instance}')
        selected = manifest['tasks'][instance]
        attempt = selected['attempts'][selected['selected_attempt']]
        source = attempt.get('trajectory_source', '')
        require(f'/runs/{p.run_id}/' in source, f'Wrong baseline attempt selected: {instance}')
    return {i: t['grading_status'] for i, t in tasks.items()}, manifest


def load_high_baseline(store, cohort):
    accounting = store.read(f'{HIGH_EXPORT}/predictions.accounting.json')
    predictions = store.jsonl(f'{HIGH_EXPORT}/predictions.jsonl')
    require(accounting['model_name_or_path'] == MODEL and set(predictions) == set(cohort),
            'High baseline model or cohort mismatch')
    require(set(accounting['tasks']) == set(cohort), 'High baseline accounting cohort mismatch')
    result = {}
    for instance, pred in predictions.items():
        require(pred['model_name_or_path'] == MODEL, 'High prediction has an unexpected model')
        matches = [f'{shard}-baseline-high-steps100-001/{instance}/{instance}.traj.json'
                   for shard in 'abcde'
                   if store.path(f'{shard}-baseline-high-steps100-001/{instance}/{instance}.traj.json').is_file()]
        require(len(matches) == 1, f'Ambiguous/missing high trajectory: {instance}')
        relative = matches[0]
        raw = store.read_text(relative)
        trajectory = json.loads(raw)
        config = trajectory['info']['config']
        require(config['model']['model_name'] == MODEL and
                config['model']['model_kwargs'].get('reasoning_effort') == 'high' and
                config['agent']['step_limit'] == 100, f'Unexpected high baseline configuration: {instance}')
        a = accounting['tasks'][instance]
        store.verify_original_hash(relative, a['trajectory_sha256'])
        patch = pred['model_patch']
        require(patch == trajectory['info']['submission'], f'High patch provenance mismatch: {instance}')
        responses = trajectory_responses(trajectory)
        calls = integer(trajectory['info']['model_stats']['api_calls'])
        require(calls == len(responses) == a['provider_responses'] == a['logical_model_calls'],
                f'High call counts disagree: {instance}')
        require(calls <= 100, f'High baseline exceeds 100 queries: {instance}')
        close(sum((r.cost_usd for r in responses if r.cost_usd is not None), number(0)),
              a['known_cost_subtotal_usd'], f'High response prices: {instance}')
        result[instance] = Phase(instance, 'baseline_high100', relative.split('/')[0], responses, calls,
                                 store.link(relative), patch, trajectory['info']['exit_status'])
    close(sum(p.logical_model_calls for p in result.values()), accounting['logical_model_calls'], 'High calls')
    close(sum((r.cost_usd for p in result.values() for r in p.responses if r.cost_usd is not None), number(0)),
          accounting['known_cost_subtotal_usd'], 'High export cost')
    grade_root = f'{HIGH_GRADE}/logs/evaluation/{HIGH_HARNESS}'
    summary = store.read(grade_root + '/results.json', True)
    require(set(summary['submitted_ids']) == set(cohort) == set(summary['completed_ids']),
            'High grader summary cohort mismatch')
    outcomes, provenance = {}, {}
    for instance, p in result.items():
        prefix = f'{grade_root}/{MODEL_DIR}/{instance}'
        report = store.read(prefix + '/report.json', True)
        require(set(report) == {instance}, f'High report identity mismatch: {instance}')
        resolved = report[instance]['resolved']
        require(isinstance(resolved, bool), f'Invalid high grader resolution: {instance}')
        require(resolved == (instance in summary['resolved_ids']), f'High report/summary mismatch: {instance}')
        patch_path = prefix + '/patch.diff'
        require(sha256(store.read_text(patch_path, True)) == sha256(p.patch),
                f'High grader patch hash mismatch: {instance}')
        provenance[instance] = 'exact_prediction_vs_grader_patch_sha256'
        outcomes[instance] = 'resolved' if resolved else 'unresolved'
    return result, outcomes, provenance


def compose_repair_grades(store, baseline, baseline_outcomes, repair):
    tasks, manifest, predictions = read_performance(store, REPAIR_GRADE)
    require(set(tasks) == set(repair), 'Repair grading must select exactly the primary repair tasks')
    final = manifest['final_selection']
    require_unique_ids((r['instance_id'] for r in final['rows']), 'final selection manifest')
    rows = {r['instance_id']: r for r in final['rows']}
    require(set(rows) == set(baseline), 'Invalid final selection cohort')
    outcomes = dict(baseline_outcomes)
    provenance = {}
    for instance, original in baseline.items():
        row = rows[instance]
        if not original.patch.strip():
            require(row['A_sha256'] is None and row['selected_patch_sha256'] is None and
                    row['selected'] == 'missing' and row['changed'] is False and
                    baseline_outcomes[instance] != 'resolved',
                    f'Missing original generation incorrectly composed: {instance}')
            provenance[instance] = 'missing original A; retained DNF/not_graded, no patch hash or grade invented'
            continue
        require(row['A_sha256'] == sha256(original.patch), f'Inherited A hash mismatch: {instance}')
        if instance in repair:
            patch = repair[instance].patch
            require(row['changed'] is True, f'Primary repair unexpectedly unchanged: {instance}')
            require(predictions[instance]['model_patch'] == patch, f'Repair grader prediction mismatch: {instance}')
            require(manifest['selected_patch_sha256'][instance] == sha256(patch),
                    f'Repair selected patch hash mismatch: {instance}')
            outcomes[instance] = tasks[instance]['grading_status']
            provenance[instance] = store.link(f'{REPAIR_GRADE}/performance.json', True)
        else:
            patch = original.patch
            require(row['changed'] is False, f'Unaccounted changed patch: {instance}')
            provenance[instance] = store.link('eval-001/performance.json', True)
        require(row['selected_patch_sha256'] == sha256(patch), f'Final composition hash mismatch: {instance}')
    return outcomes, provenance
