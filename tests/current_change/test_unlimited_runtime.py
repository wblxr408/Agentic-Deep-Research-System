"""Consumer contracts for uncapped tasks and limited per-operation dispatch."""
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.db import execution_control as db
from app.graph.compiler import _build_budget_state, _stage_model_budget, dag_executor_node, should_continue_dag
from app.graph.state import DAGDefinition, PlanNode, serialize_dag
from app.guardrails import get_research_budget
from app.llm_budget import TokenBudgetExceeded
from app.planning_control import PlanningPolicy, compile_plan
from app.research_diagnostics import diagnose_stop
from app.research_interruption import prepare_budget_checkpoint


def active():
    task, owner, execution = (str(uuid4()) for _ in range(3))
    budget = dict(get_research_budget('medium'), unlimited=True, max_total_tokens=None, max_cost_usd=None,
                  max_wall_clock_seconds=None, max_tool_calls=None, used_total_tokens=3_120_000,
                  used_tool_calls=520, used_cost_usd=12.8)
    return dict(task_id=task, session=dict(owner_id=owner, session_id=task, execution_id=execution),
                user_query='东南大学 AI 系统', status='running', budget_state=budget,
                created_at=(datetime.now(UTC)-timedelta(days=8)).isoformat())


def test_long_running_root_continues_to_account_for_cost_and_dispatch_bound_search():
    state = active()
    budget = _build_budget_state(state)
    assert budget['hard_stop_reason'] is None and not budget['warning']
    assert budget['used_cost_usd']==12.8 and budget['used_total_tokens']==3_120_000
    assert budget['elapsed_wall_clock_seconds']>=8*86400 and budget['used_tool_calls']==520
    dag = DAGDefinition(dag_name='public acquisition', nodes=[
        PlanNode(node_id='find', node_type='search', query=state['user_query'])])
    dag, manifest = compile_plan(dag, task_id=state['task_id'], execution_id=state['session']['execution_id'],
        interpretation_id=None, revision=1, allowed_tools={'search'}, policy=PlanningPolicy(), budget=budget, reason='initial')
    state.update(dag=serialize_dag(dag), plan_manifest=manifest)
    batch = dag_executor_node(state)
    dispatched=batch['tool_handoffs']['find']
    assert 0 < dispatched['call_allowance'] <= 8
    assert 0 < (datetime.fromisoformat(dispatched['expires_at'])-datetime.now(UTC)).total_seconds() <= 90
    state['dag']['nodes'][0].update(status='failed', last_error_category='network', retry_count=1)
    assert should_continue_dag(state)=='continue'


@pytest.mark.parametrize('stage',['planner','analyst','report'])
def test_no_stage_deadline_or_cumulative_token_hold_but_request_context_still_applies(stage):
    budget = _stage_model_budget(active(), stage)
    assert budget.call_deadline('research') is None
    budget.context_limit=12000
    for _ in range(3):
        _, receipt=budget.reserve(dict(messages=[{'content':'AI systems'}], max_tokens=8100), 'research')
        budget.settle(receipt, interrupted=True)
    assert budget.available() == 12000 and budget.usage()['total_tokens'] > 24000
    with pytest.raises(TokenBudgetExceeded) as exc:
        budget.reserve(dict(messages=[{'content':'x'*13000}], max_tokens=512), 'research',
                       route={'context_tokens':12000})
    assert exc.value.reason=='model_context_capability_exceeded'


@pytest.mark.parametrize('kind', ['model','tool'])
@pytest.mark.asyncio
async def test_settled_usage_does_not_block_unlimited_dispatch_but_unknown_grants_fail_closed(monkeypatch,kind):
    from types import SimpleNamespace
    from app import config
    monkeypatch.setattr(config, 'get_settings', lambda:SimpleNamespace(security=SimpleNamespace(auth_enabled=True)))
    state=active()
    root=state['session']
    task=dict(root,status='running',active_owner=True,review_status={'budget_state':state['budget_state']})
    conn=AsyncMock()
    conn.fetchrow.side_effect = [task,None,task,None]
    monkeypatch.setattr(db,'receipt_budget',AsyncMock(side_effect=lambda conn,sid,owner,budget: budget))
    monkeypatch.setattr(db,'persist_receipt_budget',AsyncMock())
    async def admit():
        if kind=='tool':
            handoff=dict(root,task_id=state['task_id'],operation_id='read1',node_id='find',node_type='search',
                         expires_at=datetime.now(UTC).isoformat(),call_allowance=3)
            return await db.tool_receipt(conn,root,handoff,admission=True)
        record=dict(call_id=str(uuid4()),status='inflight',reserved_tokens=3000,reserved_known_cost_usd=0.25)
        return await db.model_receipt(conn,root,record,admission=True)
    assert await admit()
    state['budget_state'].pop('unlimited')
    assert not await admit()


def test_diagnosing_an_unlimited_task_does_not_show_a_zero_balance():
    state=active()
    state.update(status='paused',review_status={'reason':'insufficient_context_budget'},
        analysis_workflow={'active_phase':'research','failed_attempts':{'research':[{'admission':{
            'prompt_bound':15000,'requested_output_tokens':2000,'available_tokens':12000}}]}})
    result=diagnose_stop(state)
    assert result['remaining_tokens'] is None and result['remaining_seconds'] is None
    assert result['action']=='settings' and not result['blockers']


def test_budget_renewal_rechecks_only_descendants_of_skipped_work():
    state=active()
    nodes=[dict(node_id=node_id,node_type='browser',query=node_id,status='skipped',
                last_error_category=reason,depends_on=deps) for node_id,reason,deps in [
        ('secondary','condition_not_met',['read']),('read','dependency_failed',['primary']),
        ('primary','budget_exceeded',[]),('denied','tool_not_allowed',['primary']),
        ('unrelated','condition_not_met',[])]]
    state.update(status='paused', review_status={'reason':'tool_call_limit'},dag={'nodes':nodes},
                 completed_nodes=[node['node_id'] for node in nodes])
    prepare_budget_checkpoint(state)
    assert set(state['completed_nodes'])=={'denied','unrelated'}
    assert {node['node_id'] for node in nodes if node['status']=='pending'}=={'primary','read','secondary'}


def test_admin_aggregate_distinguishes_mixed_grants():
    from app.admin_analytics import summarize
    rows=[{'status':'running','used_tokens':120000,'unlimited':True,'max_tokens':None},
          {'status':'running','used_tokens':200,'max_tokens':30000}]
    overview=summarize(rows,[],[])['overview']
    assert overview['unlimited_tasks']==1 and overview['used_tokens']==120200
    assert overview['token_allowance']==30000
