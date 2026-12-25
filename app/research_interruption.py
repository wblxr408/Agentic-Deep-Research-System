"""Owner-requested recovery at a committed acquisition boundary."""
from datetime import UTC,datetime

_LIMIT_STOPS = {'token_limit', 'tool_call_limit', 'cost_limit', 'wall_clock_limit', 'time_budget_exhausted',
                'token_budget_exhausted', 'tool_budget_exhausted', 'model_time_budget_exhausted',
                'model_token_budget_exhausted', 'model_time_reservation_exhausted'}
_SEARCH_GAPS = {'administrator_required', 'irrelevant_results', 'access_denied', 'empty_content',
                'timeout', 'network', 'upstream_error', 'upstream_429', 'upstream_5xx'}


def search_attempts(state):
    """Read closed search receipts, excluding CLI arguments and provider content."""
    for history in state.get('tool_histories') or []:
        for call in history.get('tool_calls') or []:
            if call.get('tool_name') == 'execute_search':
                yield call.get('call_id'), (call.get('safety_json') or {}).get('channel_attempts') or []


def _repairable_search_ids(state):
    from app.channels.catalog import route_query
    root = state.get('session') or {}
    if (root.get('search_repair_attempts') or state.get('collected_evidence')
            or (state.get('review_status') or {}).get('evidence_count')
            or root.get('channels') not in (None, [], ['web'])
            or 'search' not in (state.get('guardrail_decision') or {}).get('enabled_tools', [])
            or ((state.get('query_understanding') or {}).get('data_governance') or {}).get('initial_class', 'public') != 'public'):
        return set()
    memory = state.get('failure_memory') or {}
    budget = state.get('budget_state') or {}
    limit = int(budget.get('max_retries_per_tool', memory.get('max_retries_per_tool', 2)))
    attempts = dict(search_attempts(state))
    calls = {item['node_id']: item.get('tool_call_id') for item in state.get('node_outcomes') or []}
    eligible = set()
    for node in (state.get('dag') or {}).get('nodes', []):
        if (node.get('node_type') != 'search' or node.get('status') != 'failed'
                or node.get('last_error_category') not in _SEARCH_GAPS
                or node.get('retry_count', 0) >= min(limit, node.get('max_retries', 2))
                or route_query(node.get('query', ''))[:2] != ('web', 'search')):
            continue
        # A permission denial by itself must never authorize retry. A previous
        # web attempt is required, even when an unavailable CLI was tried last.
        rows = attempts.get(calls.get(node['node_id']), [])
        if any(row.get('channel') == 'web' and row.get('call_count', 0) > 0
               and row.get('error_category') in _SEARCH_GAPS - {'administrator_required'} for row in rows):
            eligible.add(node['node_id'])
    return eligible


def budget_checkpoint_node(state):
    """Classify a committed read boundary, independent of any proposed new allowance."""
    root = state.get('session') or {}
    review = state.get('review_status') or {}
    manifest = state.get('plan_manifest') or {}
    nodes = (state.get('dag') or {}).get('nodes') or []
    if (state.get('status') not in {'paused', 'failed'} or not root.get('execution_id')
            or not root.get('owner_id') or not state.get('task_id') or root.get('session_id') != state['task_id']
            or state.get('analysis_workflow') or state.get('pending_approvals')
            or review.get('pending_approval_count') or review.get('cancellation')
            or (review.get('user_control') or {}).get('state') in {'requested', 'paused'}
            or int(root.get('execution_recovery_attempts') or 0) >= 2
            or any('payload' in item for item in (state.get('tool_result_envelopes') or {}).values())
            or any(node.get('waiting_approval') or node.get('status') == 'running'
                   or (node.get('node_type') not in {'search','browser','rag'} and not str(node.get('node_id') or '').startswith('root_synthesis'))
                   for node in nodes)):
        return None
    if state['status'] == 'failed':
        failure = review.get('workflow_failure') or {}
        if (failure.get('category') != 'execution_deadline_expired'
                or failure.get('execution_id') != root['execution_id']):
            return None
    elif review.get('reason') not in _LIMIT_STOPS | {'no_evidence'}:
        return None
    if not nodes:
        return 'planner' if (not manifest and not state.get('collected_evidence')
                             and review.get('reason') != 'no_evidence' and state.get('user_query')) else None
    if manifest.get('task_id') != state['task_id'] or manifest.get('execution_id') != root['execution_id']:
        return None
    if review.get('reason') == 'no_evidence':
        return 'dag_executor' if _repairable_search_ids(state) else None
    if any(node.get('node_type') in {'search','browser','rag'} and (
            node.get('status') == 'pending' or (node.get('status') == 'skipped'
                and node.get('last_error_category') == 'budget_exceeded')) for node in nodes):
        return 'dag_executor'
    if state.get('collected_evidence') and not state.get('analysis'):
        return 'analyst'
    return None


def prepare_budget_checkpoint(state):
    """Reopen only the missing work. Retain usage, operation receipts and prior attempts."""
    root = state['session']
    retry_search = (state.get('review_status') or {}).get('reason') == 'no_evidence'
    retry_ids = _repairable_search_ids(state) if retry_search else set()
    if retry_search:
        if not retry_ids:
            raise ValueError('resume_search_not_available')
        root['search_repair_attempts'] = 1
        state.update(analysis='', final_report='', citations=[], verification=None)
    reset = set()
    queries = set()
    nodes = (state.get('dag') or {}).get('nodes', [])
    reset.update(retry_ids)
    reset.update(node['node_id'] for node in nodes if node.get('status') == 'skipped'
                 and node.get('last_error_category') == 'budget_exceeded'
                 and node.get('node_type') in {'search', 'browser', 'rag'})
    # A downstream read may have been skipped solely because its parent was
    # missing. Let the scheduler evaluate its original condition a second time.
    while True:
        children = {node['node_id'] for node in nodes if node.get('status') == 'skipped'
                    and node.get('last_error_category') in {'dependency_failed', 'condition_not_met'}
                    and node.get('node_type') in {'search', 'browser', 'rag'}
                    and reset.intersection(node.get('depends_on') or [])} - reset
        if not children:
            break
        reset.update(children)
    for node in nodes:
        if node['node_id'] in reset:
            queries.add((node['node_type'], node['query']))
            node.update(status='pending', terminal_failure=False, result=None,
                        last_error=None, last_error_category=None)
    memory = state.get('failure_memory') or {}
    memory['records'] = [item for item in memory.get('records', [])
                         if (item.get('node_type'), item.get('query')) not in queries]
    memory['repeat_blocked_nodes'] = [key for key in memory.get('repeat_blocked_nodes', []) if key not in reset]
    state['failure_memory'] = memory
    state['completed_nodes'] = [key for key in state.get('completed_nodes', []) if key not in reset]


def temporary_planner_throttling(body):
    if not isinstance(body,dict):return False
    error=body.get('error',body)
    if not isinstance(error,dict):return False
    return (error.get('type') in {'throttling_error','rate_limit_exceeded'}
        and str(error.get('code') or '') in {'429','rate_limit_exceeded'})


def planner_throttling_repair(record,state):
    """Recognize a retained pre-plan throttling failure from structured provider metadata first."""
    failure=(state.get('review_status') or {}).get('workflow_failure') or {}
    if (record['status']!='failed'
            or failure.get('execution_id')!=str(record['execution_id'])
            or failure.get('interrupted_batch') or state.get('dag') or state.get('plan_manifest')
            or state.get('analysis_workflow') or state.get('collected_evidence')
            or (state.get('planning_policy') or {}).get('strategy','hybrid')!='hybrid'):return False
    # Structured check works across OpenAI, Anthropic, Gemini, and OpenAI-compatible endpoints (WFL-12).
    provider_details = failure.get('provider_error_details') or {}
    if (failure.get('provider_http_status') == 429 or provider_details.get('http_status') == 429) and not provider_details.get('billing_rejected'):
        return True
    if failure.get('error_type') != 'RateLimitError':
        return False
    message=failure.get('message')
    prefix='Error code: 429 - '
    if not isinstance(message,str) or not message.startswith(prefix) or len(message)>4096:return False
    import ast
    try:body=ast.literal_eval(message[len(prefix):])
    except (SyntaxError,ValueError,TypeError,RecursionError):return False
    return temporary_planner_throttling(body)


def heartbeat_expired(value):
    if not isinstance(value,datetime):return False
    if value.tzinfo is None:value=value.replace(tzinfo=UTC)
    return (datetime.now(UTC)-value).total_seconds()>=120


def binding_repair(record,state):
    review=state.get('review_status') or {}
    failure=review.get('workflow_failure') or {}
    recovery=review.get('execution_recovery') or {}
    return (record['status']=='failed' and failure.get('error_type')=='PlanningError'
        and failure.get('message')=='plan_execution_binding_conflict'
        and failure.get('execution_id')==str(record['execution_id'])
        and recovery.get('reason')=='worker_interrupted'
        and recovery.get('execution_id')==str(record['execution_id']))


def acquisition_resume_node(record,state,budget):
    from app.execution_control import execution_is_active
    checkpoint = budget_checkpoint_node(state) if record['status'] == state.get('status') else None
    if checkpoint and (str(record['execution_id']) != (state.get('session') or {}).get('execution_id')
                       or budget.get('hard_stop_reason') or budget.get('model_stop_reason')
                       or (budget.get('max_cost_usd') is not None
                           and float(budget.get('used_cost_usd') or 0) >= float(budget['max_cost_usd']))):
        return None
    failure=(state.get('review_status') or {}).get('workflow_failure') or {}
    worker_lost=(record['status']=='failed' and failure.get('category')=='worker_lease_expired'
        and failure.get('execution_id')==str(record['execution_id']))
    if ((not checkpoint and ((record['status']!='running' and not binding_repair(record,state) and not planner_throttling_repair(record,state) and not worker_lost) or not heartbeat_expired(record.get('last_heartbeat_at'))))
            or execution_is_active(state.get('task_id'),record['execution_id']) or record.get('durable_execution_active')
            or state.get('analysis_workflow') or state.get('pending_approvals')
            or int((state.get('session') or {}).get('execution_recovery_attempts') or 0)>=2
            or budget.get('inflight_model_requests') or budget.get('reserved_inflight_tokens')
            or budget.get('reserved_inflight_tool_calls')):return None
    from app.research_limits import _elapsed_seconds
    try:
        elapsed = _elapsed_seconds(record.get('created_at'), state, budget)
    except ValueError:
        return None
    if budget.get('unlimited') is not True and (elapsed>=int(budget.get('max_wall_clock_seconds') or 0)
            or int(budget.get('used_total_tokens') or 0)>=int(budget.get('max_total_tokens') or 0)
            or int(budget.get('used_tool_calls') or 0)>=int(budget.get('max_tool_calls') or 0)):return None
    if any(row.get('status')=='running' for row in (state.get('dag') or {}).get('nodes',[])):return None
    if any(row.get('node_type')=='mcp' or (row.get('node_type') not in {'search','browser','rag'} and not str(row.get('node_id') or '').startswith('root_synthesis'))
            for row in (state.get('dag') or {}).get('nodes',[])):return None
    if any('payload' in row for row in (state.get('tool_result_envelopes') or {}).values()):return None
    return checkpoint or ('dag_executor' if state.get('dag') else 'planner')
