"""Default research is uncapped, finite owner choices remain enforceable."""
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from pydantic import ValidationError

from app import research_jobs, research_worker
from app.api import research
from app.guardrails import get_research_budget
from app.research_interruption import acquisition_resume_node
from app.research_limits import BudgetRevision, read_budget, revise_budget
from app.security.auth import Principal


MANUAL = dict(max_total_tokens=75000, max_tool_calls=20, max_wall_clock_seconds=900)
OPEN = dict(unlimited=True, max_total_tokens=None, max_tool_calls=None,
            max_wall_clock_seconds=None, max_cost_usd=None)


class Store:
    @asynccontextmanager
    async def acquire(self):
        yield self
    transaction = acquire

    async def fetchrow(self, _insert, session_id, *args):
        return {'id':session_id}


async def test_default_preview_and_queued_research_share_no_ceiling_until_the_owner_sets_one(monkeypatch):
    owner = Principal(str(uuid4()), 'writer', 'session')
    registry = SimpleNamespace(resolve_for_session=AsyncMock(
        return_value=SimpleNamespace(as_dict=lambda: {'resolved_skills': []})))
    queued = AsyncMock()
    monkeypatch.setattr(research, 'load_user_preference', AsyncMock(return_value=None))
    monkeypatch.setattr(research, 'get_db_pool', AsyncMock(return_value=Store()))
    monkeypatch.setattr(research, 'get_skill_registry', lambda _: registry)
    monkeypatch.setattr(research, 'bind_owner_model', AsyncMock())
    monkeypatch.setattr('app.llm_client.get_llm_client_config', lambda: {'provider': 'ollama'})
    monkeypatch.setattr(research_jobs, 'enqueue', queued)
    for limits in (None, MANUAL):
        request = research.ResearchRequest(query='深入调研高校的推理优化技术', budget_limits=limits)
        advice = await research.recommend_research_budget(request, owner)
        preview = await research.preview_query_understanding(request, owner)
        response = await research.create_research(
            request.model_copy(update={'query_preview_id':preview['interpretation_id']}), BackgroundTasks(), owner)
        budget = queued.await_args.kwargs['initial_budget']
        expected = OPEN if limits is None else {**MANUAL, 'unlimited':False, 'max_cost_usd':0.5}
        assert {key:budget.get(key) for key in expected} == expected
        assert {key:response.budget.get(key) for key in expected} == expected
        assert advice.get('unlimited') is preview['budget_advice'].get('unlimited') is expected['unlimited']
        assert preview['budget_advice']['selected'] == {key:expected[key] for key in MANUAL}
        assert all(advice['recommended'][key] > 0 for key in MANUAL)


@pytest.fixture
def checkpoint(monkeypatch):
    sid, owner, execution = (str(uuid4()) for _ in range(3))
    created = datetime.now(UTC)-timedelta(minutes=3)
    budget = {**get_research_budget('medium'), 'used_total_tokens':1000, 'used_tool_calls':3,
              'used_cost_usd':0.1, 'max_cost_usd':0.36, 'hard_stop_reason':'wall_clock_limit'}
    review = {'reason':'wall_clock_limit', 'budget_state':budget}
    state = dict(task_id=sid, status='paused', session=dict(session_id=sid, owner_id=owner, execution_id=execution),
                 review_status=review, budget_state=budget, created_at=created.isoformat(),
                 plan_manifest=dict(task_id=sid, execution_id=execution),
                 dag={'nodes':[dict(node_id='pending', node_type='search', status='pending')]})
    row = dict(id=sid, owner_id=owner, session_id=sid, execution_id=execution, created_at=created,
               review_status=review, status='paused', total_tokens=1000, total_cost_usd=0.1,
               state_snapshot_json=state, request_payload={'query':'调研储能技术'})
    conn = SimpleNamespace(fetchrow=AsyncMock(return_value=row), fetch=AsyncMock(return_value=[]), execute=AsyncMock())
    async def persist(_conn, _sid, _owner, updated):
        review['budget_state'] = updated
        state['budget_state'] = updated
    saved = AsyncMock(side_effect=persist)
    monkeypatch.setattr('app.db.execution_control.persist_receipt_budget', saved)
    return conn, row, state, saved


async def test_explicit_unlimited_revision_keeps_usage_and_replay_then_restores_the_prior_cost_cap(checkpoint):
    conn, row, state, saved = checkpoint
    sid, owner = row['id'], row['owner_id']
    args = dict(expected_revision=0, execution_id=row['execution_id'], request_id=uuid4())
    with pytest.raises(ValidationError):
        BudgetRevision(**args)
    _, _, _, old = await read_budget(conn, sid, owner)
    assert old.get('unlimited') is False and old['advice'].get('unlimited') is False
    opening = BudgetRevision(limits=None, **args)
    result = await revise_budget(conn, sid, owner, opening)
    assert result['unlimited'] is True and result['advice']['unlimited'] is True
    assert all(result['limits'][key] > 0 for key in MANUAL)
    frozen = state['budget_state']
    assert {key:frozen[key] for key in OPEN} == OPEN
    assert frozen['hard_stop_reason'] is None
    assert frozen['used_tool_calls'] == 3 and frozen['used_total_tokens'] == 1000 and frozen['used_cost_usd'] == 0.1
    assert acquisition_resume_node(row, state, frozen) == 'dag_executor'
    replay = await revise_budget(conn, sid, owner, opening)
    assert replay['replayed'] and replay['unlimited']
    saved.assert_awaited_once()
    closing = BudgetRevision(limits=MANUAL, expected_revision=1, execution_id=row['execution_id'], request_id=uuid4())
    closed = await revise_budget(conn, sid, owner, closing)
    assert closed['limits'] == MANUAL and closed['unlimited'] is False
    assert state['budget_state']['max_cost_usd'] == 0.36 and not state['budget_state']['unlimited']


async def test_explicit_unlimited_can_recover_an_eight_day_checkpoint_with_closed_receipts(checkpoint):
    conn, row, state, saved = checkpoint
    row['created_at'] -= timedelta(days=8)
    state['budget_state']['used_tool_calls'] = 270
    state['budget_state']['model_requests'] = [{'call_id':'waiting', 'status':'inflight', 'reserved_tokens':1200}]
    try:
        request = BudgetRevision(limits=None, expected_revision=0, execution_id=row['execution_id'], request_id=uuid4())
    except ValidationError:
        pytest.fail('owner cannot request an uncapped continuation')
    with pytest.raises(ValueError):
        await revise_budget(conn, row['id'], row['owner_id'], request)
    saved.assert_not_awaited()
    state['budget_state']['model_requests'] = []
    confirmed = await revise_budget(conn, row['id'], row['owner_id'], request)
    assert confirmed['unlimited'] and confirmed['usage']['tool_calls'] == 270
    assert confirmed['usage']['elapsed_seconds'] >= 8 * 86400
    assert acquisition_resume_node(row, state, state['budget_state']) == 'dag_executor'


async def test_unlimited_queues_survive_while_lost_worker_leases_still_fail(checkpoint, monkeypatch):
    _, row, state, _ = checkpoint
    state['budget_state'].update(OPEN)
    queued = {**row, 'created_at':datetime.now(UTC)-timedelta(days=16), 'job_status':'queued',
              'payload':{'resume_state':state}}
    lost = {**queued, 'job_status':'running', 'id':str(uuid4()), 'execution_id':str(uuid4())}
    conn = SimpleNamespace(fetch=AsyncMock(return_value=[queued,lost]), execute=AsyncMock())
    fail = AsyncMock()
    monkeypatch.setattr(research_jobs,'persist_workflow_failure',fail)
    await research_jobs.reconcile(conn)
    assert [(call.args[1]['session_id'], call.args[3]) for call in fail.await_args_list] == [
        (lost['id'], 'worker_lease_expired')]


async def test_worker_honors_unlimited_after_long_queue_and_preserves_nested_timeout_classification(checkpoint,monkeypatch):
    _, row, state, _ = checkpoint
    state['budget_state'].update(OPEN)
    row.update(status='running', created_at=datetime.now(UTC)-timedelta(days=21))
    payload = {**state['session'], 'resume_state':state}
    conn = Store()
    conn.fetchrow = AsyncMock(side_effect=[{**row, 'payload':payload}, row])
    conn.execute = AsyncMock()
    save, run = AsyncMock(), AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr('app.db.connection.init_db', AsyncMock(return_value=conn))
    monkeypatch.setattr('app.db.connection.close_db', AsyncMock())
    monkeypatch.setattr('app.db.execution_control.persist_workflow_failure', save)
    monkeypatch.setattr('app.skills.get_skill_registry', lambda: SimpleNamespace(load=AsyncMock()))
    monkeypatch.setattr('app.api.research.run_research_workflow', run)
    await research_worker.execute(row['execution_id'],str(uuid4()))
    run.assert_awaited_once()
    assert save.await_args.args[3] == 'execution_interrupted'
