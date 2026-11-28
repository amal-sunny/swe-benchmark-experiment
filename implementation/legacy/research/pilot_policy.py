"""Review-only phase control; public investigation is allowed before finalization."""
from copy import deepcopy


def denial_result(reason):
    return {'returncode': 2, 'output': (
        'Controller policy denial: ' + reason + '. Submit with pilot-submit-review\\n{RAW JSON}; '
        'use {"decision":"abstain","reason":"No demonstrated residual failure on A."} '
        'if no candidate is ready. No sandbox command was executed.'),
        'exception_info': None, 'reason_code': reason, 'output_truncated': False,
        'command_completed': True, 'elapsed_seconds': 0,
        'extra': {'policy_denial': True, 'validation_accepted': False}}


def review_loop(agent, box, *, exceptions=None):
    from .mini_agent import continue_agent
    from .pilot import POLICY
    from .pilot_review import parse_candidate, _tool_failure
    start, loop = agent.n_calls, None
    limit, slots = POLICY['max_queries_per_seed'], POLICY['finalization_queries']
    candidate = {'decision': 'none', 'stop_reason': 'task_query_budget_exhausted'}
    while agent.n_calls - start < limit:
        if box.health_fault:
            candidate = _tool_failure(box)
            break
        remaining = limit - (agent.n_calls - start)
        box.submission_only = remaining <= slots
        if box.submission_only:
            agent.add_messages({'role': 'user', 'content':
                f'Review finalization: {remaining} logical queries remaining, including this query, '
                f'inside the {limit}-query task limit. No further sandbox inspection is allowed. '
                'Submit the observed candidate now, or explicitly abstain. Invalid format may be '
                'corrected only with a remaining query. Use the bash command envelope '
                'pilot-submit-review\n{RAW JSON} (actual newline, no shell quoting). '
                'Assistant-only JSON cannot submit. No extra query or unused-query transfer is available.'})
        with box.model_wait():
            loop = continue_agent(agent, additional_budget=1, exceptions=exceptions)
        if box.health_fault:
            candidate = _tool_failure(box)
            break
        if loop.errors:
            candidate = {'decision': 'none', 'stop_reason': 'runtime_error'}
            break
        if loop.native_exit is not None:
            try:
                final = parse_candidate(loop.native_exit)
            except (ValueError, TypeError, KeyError, SyntaxError):
                candidate = {'decision': 'none', 'stop_reason': 'invalid_submission'}
                break
            if final is None:
                candidate = {'decision': 'none', 'stop_reason': 'native_exit'}
            else:
                candidate = deepcopy(final)
                candidate['stop_reason'] = ('candidate_submitted' if final['decision'] == 'candidate'
                                            else 'explicit_abstention')
                candidate['submission_query_index'] = agent.n_calls - start
            break
    else:
        if getattr(box, 'invalid_submission_attempts', 0):
            candidate['stop_reason'] = 'invalid_submission'
    return candidate, loop


def terminal_counts(results):
    """Mutually exclusive measured outcomes; stdout never promotes a candidate."""
    counts = dict.fromkeys(('reproduced_candidate', 'submitted_candidate_not_reproduced',
                           'explicit_abstention', 'query_budget_exhausted',
                           'invalid_submission', 'environment_blocked',
                           'infrastructure_failure', 'other_native_exit'), 0)
    for result in results:
        reason = result.get('submission_stop_reason', result.get('stop_reason'))
        if (result.get('review_stop_reason') == 'environment_blocked'
                and result.get('failure_scope') == 'task'
                and result.get('failure_code') == 'public_import_failed'
                and result.get('campaign_stop_required') is False):
            key = 'environment_blocked'
        elif result.get('runtime_error') or result.get('failure_scope'):
            key = 'infrastructure_failure'
        elif result.get('candidate', {}).get('decision') == 'candidate':
            key = ('reproduced_candidate' if result.get('gate', {}).get('structural_gate_passed')
                   else 'submitted_candidate_not_reproduced')
        else:
            key = {'explicit_abstention': 'explicit_abstention',
                   'task_query_budget_exhausted': 'query_budget_exhausted',
                   'invalid_submission': 'invalid_submission'}.get(reason, 'other_native_exit')
        counts[key] += 1
    return counts
