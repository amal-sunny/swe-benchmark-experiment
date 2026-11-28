"""Sparse archived-review repair. Preparation/planning never dispatches a model.

Only accepted, reproduced archived candidates enter run_one. All other original
cohort rows retain A (or missing), without runtime imports, Docker, or grading.
Official grading is a separate post-freeze repair-grading command.
"""
from __future__ import annotations

import argparse
import os
import shutil

from .common import (BASE, baseline, digest, json_bytes, outside_prepared, parse_json,
                     read_regular, require, runtime_path)
from .metrics import _combine, phase_metrics, trajectory_metrics
from .pilot import MODEL, REASONING_EFFORTS, model_overrides, output_token_argument
from .pilot_review import retry_settings, sanitized_error_label
from . import repair_archive


def _read(path):
    return parse_json(read_regular(path))


def _destination(bundle, output):
    output = runtime_path(output)
    outside_prepared(output, runtime_path('.runtime/prepared'))
    require(output.is_relative_to(bundle) and output != bundle,
            'repair execution output must be inside its frozen bundle')
    require(not output.exists(), 'fresh execution output required; no overwrite/resume')
    require(output.parts[len(bundle.parts)] not in {'archive', 'seeds', 'prepared', 'mini-config'},
            'execution cannot overlap frozen inputs or runtime configuration')
    return output


def _write(output, name, value, *, raw=False):
    data = value if raw else json_bytes(value)
    baseline.write_new(output / name, data)
    return {'sha256': digest(data), 'bytes': len(data)}


def preflight(bundle, output, *, live=False):
    """No eligible candidates means NO credential/quota/Docker/Mini prerequisites.

    A live preflight probes only eligible image identities and local dependencies.
    It never restores abstaining tasks and never performs grading or downloads.
    """
    bundle = runtime_path(bundle)
    manifest, rows = repair_archive.load_bundle(bundle)
    output = _destination(bundle, output)
    settings = _read(bundle / 'settings.json')
    eligible = [r for r in rows if r['repair_eligible']]
    report = {'mode': 'execute_preflight' if live else 'offline_plan',
              'bundle': str(bundle), 'execution_output': str(output),
              'manifest_sha256': digest(read_regular(bundle / 'manifest.json')),
              'review_context': manifest['review_context'], 'settings': settings,
              'cohort_count': len(rows), 'repair_ids': [r['instance_id'] for r in eligible],
              'skip_ids': [r['instance_id'] for r in rows if not r['repair_eligible']],
              'max_new_logical_queries': settings['query_limit'] * len(eligible),
              'new_model_calls': 0, 'new_grading_calls': 0,
              'runtime_verified': False, 'images': {}, 'blockers': [],
              'requires_live_preflight': bool(eligible) and not live,
              'note': 'Only changed selected B is exported for later grading. No review reruns. '
                      'Logical caps do not bound retries, spending or elapsed time; '
                      'no cross-process financial hard guard.'}
    if not eligible:
        report.update(runtime_verified=True, requires_live_preflight=False, empty_plan=True)
        return report
    if not live:
        report['external_requirements'] = ['existing local pinned images and Docker daemon',
            'truthful shared quota environment and available allowance',
            'Gemini credential environment (no credential discovery)',
            'pinned Mini dependencies; no downloads/installs']
        return report
    from .pilot_runtime import host, local_image, quota_gate
    gate = quota_gate()
    retries = retry_settings()
    report['retry_settings'] = retries
    report['shared_quota'] = {'ledger': str(gate.path), **gate._metadata(),
        'reservations_last_known': gate.pilot_snapshot_reservations,
        'remaining_last_known': max(0, gate.allowance - gate.pilot_snapshot_reservations),
        'snapshot_note': 'shared concurrent snapshot, not a reservation or own dispatch count'}
    require(any(os.environ.get(k) for k in ('GEMINI_API_KEY', 'GOOGLE_API_KEY')),
            'Gemini credential environment absent; no credential discovery')
    require(shutil.which('docker'), 'Docker executable absent')
    daemon = host(['docker', 'info', '--format', '{{.ServerVersion}}'])
    require(daemon['returncode'] == 0 and not daemon.get('exception_info')
            and not daemon.get('output_truncated'), 'Docker daemon unavailable')
    for row in eligible:
        iid = row['instance_id']
        config = _read(bundle / 'seeds' / iid / 'native-config.json')
        expected = ('docker.io/swebench/sweb.eval.x86_64.' + iid.replace('__', '_1776_') + ':latest').lower()
        require(config['environment']['image'] == expected, 'repair image/task mismatch')
        image = local_image(expected)
        require(image == row['image_id'], 'local repair image differs from archived review image')
        report['images'][iid] = image
    from .pilot_review import runtime_imports
    runtime_imports(bundle)  # no provider dispatch; no dotenv or image downloads
    report['runtime_verified'] = True
    return report


def _selection_rows(bundle, rows):
    result = []
    for row in rows:
        iid = row['instance_id']
        prediction = _read(bundle / 'seeds' / iid / 'prediction.json') if row['eligible'] else None
        result.append({'instance_id': iid, 'original_eligible': row['eligible'],
                       'repair_eligible': row['repair_eligible'], 'routing_reason': row['routing_reason'],
                       'selected': 'A' if row['eligible'] else 'missing', 'changed': False,
                       'A_sha256': row['A_sha256'], 'selected_patch_sha256': row['A_sha256'],
                       'prediction': prediction, 'repair_result': None,
                       'execution_status': 'pending_repair' if row['repair_eligible'] else 'skipped'})
    return result


def _validated_result(result, row, settings):
    require(isinstance(result, dict) and result.get('instance_id') == row['instance_id'],
            'repair result task mismatch')
    require(type(result.get('changed')) is bool and type(result.get('campaign_stop_required')) is bool,
            'invalid repair result disposition')
    accounting = result.get('accounting')
    require(isinstance(accounting, dict), 'missing repair accounting')
    used = accounting.get('logical_model_queries')
    require(used is None or type(used) is int and 0 <= used <= settings['query_limit'],
            'invalid repair query accounting')
    require(used is not None or result['campaign_stop_required'], 'unknown usage must stop dispatch')
    patch = result.get('selected_patch')
    require(patch is None or isinstance(patch, str), 'invalid native submission type')
    if patch is not None:
        changed = digest(patch.encode()) != row['A_sha256']
        require(result['changed'] == changed
                and result.get('status') == ('submitted_B' if changed else 'unchanged_A'),
                'invalid selected repair patch')
    else:
        require(not result['changed'] and result.get('status') in ('fallback_A', 'runtime_error'),
                'selected patch/change mismatch')
    return result


def _unknown_result(iid, error):
    # The runner may have dispatched before failing. Never call this zero-cost or
    # zero-query: preserve its task artifacts, mark unknown and stop the campaign.
    accounting = phase_metrics([], logical_queries=None)
    accounting.update(pilot_dispatch_counters=None, accounting_error='runner_exception',
                      known_cost_subtotal_usd=None,
                      billing_cost_usd=None, failed_dispatch_billing='unknown')
    return {'instance_id': iid, 'selected_patch': None, 'changed': False,
            'status': 'runtime_error', 'fallback_reason': 'runner_exception',
            'runtime_error': sanitized_error_label(error), 'failure_scope': 'campaign',
            'failure_code': 'runner_exception', 'campaign_stop_required': True, 'accounting': accounting}


def execute(bundle, output, report=None):
    """Explicit live boundary; import/call native runtime only for routed candidates."""
    bundle = runtime_path(bundle)
    manifest, rows = repair_archive.load_bundle(bundle)
    output = _destination(bundle, output)
    report = preflight(bundle, output, live=True) if report is None else report
    require(report['blockers'] == [] and report['runtime_verified']
            and report['manifest_sha256'] == digest(read_regular(bundle / 'manifest.json'))
            and report['bundle'] == str(bundle) and report['execution_output'] == str(output),
            'blocked or mismatched execution preflight')
    eligible = [r for r in rows if r['repair_eligible']]
    require(report['repair_ids'] == [r['instance_id'] for r in eligible], 'preflight routing mismatch')
    require(report['images'] == {r['instance_id']: r['image_id'] for r in eligible},
            'preflight image identities mismatch')
    settings = _read(bundle / 'settings.json')
    require(settings == report['settings'], 'preflight settings mismatch')
    output.mkdir(parents=True, exist_ok=False)
    artifacts = {'preflight.json': _write(output, 'preflight.json', report)}
    selected = _selection_rows(bundle, rows)
    by_id = {r['instance_id']: r for r in selected}
    termination, attempts = 'completed', []
    for row in eligible:
        iid = row['instance_id']
        target = by_id[iid]
        try:
            require(manifest['source_identity'] == repair_archive.source_identity(), 'consumer source drift')
            # Revalidate immutable evidence and all routing before each paid task.
            repair_archive.load_bundle(bundle)
            from .repair_native import run_one
            result = run_one(bundle / 'seeds' / iid, _read(bundle / 'seeds' / iid / 'task.json'),
                             settings, report['images'][iid], output / iid)
            result = _validated_result(result, row, settings)
        except (Exception, KeyboardInterrupt) as error:
            result = _unknown_result(iid, error)
        attempts.append(result)
        target.update(repair_result=result, execution_status='attempted')
        if result['changed']:
            prediction = dict(target['prediction'], model_patch=result['selected_patch'])
            target.update(selected='B', changed=True, prediction=prediction,
                          selected_patch_sha256=digest(result['selected_patch'].encode()))
        # New checkpoint filename per task: never overwrite a prior selection.
        _write(output, 'selection-checkpoint-' + str(len(attempts)) + '.json', selected)
        if result['campaign_stop_required']:
            termination = 'campaign_stopped'
            break
    for row in selected:
        if row['execution_status'] == 'pending_repair':
            row['execution_status'] = 'campaign_stopped_before_repair'
    from .repair_grading import export_predictions
    exported = export_predictions(output, selected)
    for name in exported['files']:
        path = output / name
        raw = read_regular(path)
        artifacts[name] = {'sha256': digest(raw), 'bytes': len(raw)}
    selected_A = [trajectory_metrics(_read(bundle / 'seeds' / r['instance_id'] / 'original.traj.json'))
                  for r in rows if r['eligible']]
    original = _read(bundle / 'source-audit.json')['original_accounting']['aggregate']
    review = _read(bundle / 'review-metrics.json')
    repair = _combine([r['accounting'] for r in attempts])
    selection = {'schema': 1, 'mode': 'conditional_repair', 'repair_bundle': str(bundle),
                 'repair_manifest_sha256': digest(read_regular(bundle / 'manifest.json')),
                 'cohort_sha256': digest(read_regular(bundle / 'cohort.json')),
                 'review_context': manifest['review_context'], 'settings': settings,
                 'cohort_count': len(rows), 'repair_eligible_count': len(eligible),
                 'repair_attempted_count': len(attempts), 'changed_count': sum(r['changed'] for r in selected),
                 'termination_reason': termination, 'rows': selected,
                 'accounting': {'original_all_attempts': original, 'selected_A_reference': _combine(selected_A),
                                'archived_review': review, 'attempted_repair': repair,
                                'additional_policy': _combine([review, repair]),
                                'standalone_policy': _combine([original, review, repair])},
                 'new_grading_calls': 0,
                 'submission_policy': 'native_submission_no_post_checks',
                 'semantic_note': 'No post-submission tests gate selection. '
                                  'No grading labels used in routing, repair, or selection. '
                                  'Do not reselect A/B after official grading.'}
    artifacts['final-selection.json'] = _write(output, 'final-selection.json', selection)
    artifacts['final-selection.sha256'] = _write(output, 'final-selection.sha256',
        (artifacts['final-selection.json']['sha256'] + '\n').encode(), raw=True)
    _write(output, 'execution-manifest.json', {'schema': 1,
        'repair_manifest_sha256': selection['repair_manifest_sha256'], 'artifacts': artifacts})
    return selection


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    modes = cli.add_subparsers(dest='command', required=True)
    prepare = modes.add_parser('prepare', help='offline: freeze archived evidence, sparse routing and repair settings')
    prepare.add_argument('--review-bundle', required=True)
    prepare.add_argument('--review-execution', required=True)
    prepare.add_argument('--bundle', required=True)
    prepare.add_argument('--prepared-dir', default='.runtime/prepared')
    prepare.add_argument('--repair-queries', type=int, required=True, help='positive independent repair cap; no review-slot transfer')
    prepare.add_argument('--reasoning-effort', choices=REASONING_EFFORTS)
    prepare.add_argument('--max-output-tokens', type=output_token_argument)
    for name in ('plan', 'execute'):
        cmd = modes.add_parser(name)
        cmd.add_argument('--bundle', required=True)
        cmd.add_argument('--execution-output', required=True)
    args = cli.parse_args(argv)
    try:
        if args.command == 'prepare':
            settings = {'query_limit': args.repair_queries,
                        'model_overrides': model_overrides(args.reasoning_effort, args.max_output_tokens)}
            result = repair_archive.prepare(args.review_bundle, args.review_execution, args.bundle,
                                             args.prepared_dir, settings)
        elif args.command == 'plan':
            result = preflight(args.bundle, args.execution_output)
        else:
            result = execute(args.bundle, args.execution_output)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, ImportError) as error:
        # Explicit validation messages contain no provider exception text. Native
        # runtime errors are sanitized inside run_one before reaching this layer.
        print(json_bytes({'blockers': [str(error)], 'new_grading_calls': 0}).decode())
        return 2
    print(json_bytes(result).decode())
    return 2 if result.get('blockers') or result.get('termination_reason') == 'campaign_stopped' else 0
