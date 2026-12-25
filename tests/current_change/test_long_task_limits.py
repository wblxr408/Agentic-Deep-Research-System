"""The preview, dispatched work and owner revisions must agree on real limits."""
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks

from app.api import research
from app.guardrails import get_research_budget
from app.research_limits import BudgetRevision, limits_view, read_budget, revise_budget
from app.security.auth import Principal


@pytest.fixture
def service(monkeypatch):
    class Store:
        @asynccontextmanager
        async def acquire(self):
            yield self
        transaction = acquire

        async def fetchrow(self, _insert, session_id, *args):
            return {'id': session_id}

    registry = SimpleNamespace(resolve_for_session=AsyncMock(
        return_value=SimpleNamespace(as_dict=lambda: {'resolved_skills': []})))
    queued = AsyncMock()
    monkeypatch.setattr(research, 'load_user_preference', AsyncMock(return_value=None))
    monkeypatch.setattr(research, 'get_db_pool', AsyncMock(return_value=Store()))
    monkeypatch.setattr(research, 'get_skill_registry', lambda _: registry)
    monkeypatch.setattr(research, 'bind_owner_model', AsyncMock())
    monkeypatch.setattr('app.llm_client.get_llm_client_config', lambda: {'provider': 'ollama'})
    monkeypatch.setattr('app.research_jobs.enqueue', queued)
    return Principal(str(uuid4()), 'writer', 'session'), queued


@pytest.mark.parametrize('query,options', [
    ('东南大学的推理优化模型的研究', {}),
    ('比较新型储能技术的可行性', {'depth': 'deep'}),
    ('比较新型储能技术的可行性', {'additional_constraints': '请做长程调研'}),
    ('请对海上风电技术开展长程研究', {}),
])
async def test_workload_advice_is_a_manual_option_and_never_caps_default_work(service, query, options):
    owner, queue = service
    request = research.ResearchRequest(query=query, query_options=options)
    advice = await research.recommend_research_budget(request, owner)
    preview = await research.preview_query_understanding(request, owner)
    start = request.model_copy(update={'query_preview_id': preview['interpretation_id']})
    response = await research.create_research(start, BackgroundTasks(), owner)
    queued = queue.await_args.kwargs['initial_budget']
    plain = get_research_budget('medium')
    assert advice['recommended']['max_wall_clock_seconds'] > plain['max_wall_clock_seconds']
    assert advice['recommended']['max_tool_calls'] > plain['max_tool_calls']
    assert advice['defaults'] == advice['recommended']
    assert queued['unlimited'] is advice['unlimited'] is True
    assert queued['max_cost_usd'] is None
    assert limits_view(queued) == limits_view(response.budget) == preview['budget_advice']['selected']
    assert all(value is None for value in preview['budget_advice']['selected'].values())
    assert all(advice['long_form'][key] >= value for key, value in advice['defaults'].items())


@pytest.mark.parametrize('query', [
    '东南大学是什么时候成立的？',
    '我是东南大学的学生，分析家用冰箱能耗',
    '请不要做长程调研，概述海上风电',
])
async def test_simple_questions_and_affiliations_keep_their_length_default(service, query):
    owner, _ = service
    advice = await research.recommend_research_budget(research.ResearchRequest(query=query), owner)
    assert advice['defaults'] == limits_view(get_research_budget('medium'))
    assert all(advice['long_form'][key] >= value for key, value in limits_view(get_research_budget('long')).items())


async def test_manual_limits_override_a_larger_workload_default(service):
    owner, queue = service
    limits = {'max_total_tokens': 52000, 'max_tool_calls': 11, 'max_wall_clock_seconds': 360}
    request = research.ResearchRequest(query='全面调研东南大学的技术路线',
        query_options={'depth': 'deep'}, budget_limits=limits)
    preview = await research.preview_query_understanding(request, owner)
    await research.create_research(request, BackgroundTasks(), owner)
    assert preview['budget_advice']['defaults']['max_wall_clock_seconds'] > 2700
    assert preview['budget_advice']['unlimited'] is queue.await_args.kwargs['initial_budget']['unlimited'] is False
    assert queue.await_args.kwargs['initial_budget']['max_cost_usd'] == get_research_budget('medium')['max_cost_usd']
    assert limits == preview['budget_advice']['selected'] == limits_view(queue.await_args.kwargs['initial_budget'])


@pytest.fixture
def paused(monkeypatch):
    session_id, owner, execution_id = (str(uuid4()) for _ in range(3))
    started = datetime.now(UTC) - timedelta(hours=9)
    budget = {**get_research_budget('medium'), 'used_total_tokens': 2_150_000,
              'max_total_tokens': 2_300_000, 'used_cost_usd': .17,
              'hard_stop_reason': 'wall_clock_limit', 'budget_revision': 1}
    state = {'task_id': session_id, 'created_at': started.isoformat(), 'status': 'paused',
             'runtime_status': 'budget_exhausted', 'budget_state': budget,
             'session': {'session_id': session_id, 'owner_id': owner, 'execution_id': execution_id}}
    row = {'status': 'paused', 'execution_id': execution_id, 'created_at': started.replace(tzinfo=None),
           'total_tokens': budget['used_total_tokens'], 'total_cost_usd': budget['used_cost_usd'],
           'review_status': {'reason': 'model_time_reservation_exhausted', 'budget_state': budget},
           'request_payload': {'query': '东南大学的推理优化模型的研究', 'query_options': {'depth': 'deep'}},
           'state_snapshot_json': state, 'checkpoint_seq': 3}
    store = SimpleNamespace(fetchrow=AsyncMock(return_value=row), fetch=AsyncMock(return_value=[]), execute=AsyncMock())
    persisted = AsyncMock()
    monkeypatch.setattr('app.db.execution_control.persist_receipt_budget', persisted)
    return store, row, session_id, owner, persisted


async def test_expired_owner_revision_extends_from_original_start_and_keeps_charges(paused):
    conn, row, sid, owner, persisted = paused
    _, _, _, view = await read_budget(conn, sid, owner)
    offer = view['advice']['recommended']
    assert offer['max_wall_clock_seconds'] >= view['usage']['elapsed_seconds'] + 1800
    assert offer['max_total_tokens'] >= view['limits']['max_total_tokens']
    assert view['revision_limits']['max_wall_clock_seconds'] == 7 * 24 * 3600
    event = BudgetRevision(limits=offer, expected_revision=1, execution_id=row['execution_id'], request_id=uuid4())
    result = await revise_budget(conn, sid, owner, event)
    settled = persisted.await_args.args[-1]
    assert result['status'] == 'paused' and result['revision'] == 2
    assert settled['used_total_tokens'] == row['total_tokens'] and settled['used_cost_usd'] == row['total_cost_usd']
    assert settled['max_cost_usd'] == row['review_status']['budget_state']['max_cost_usd']
    assert settled['hard_stop_reason'] is None
    assert settled['elapsed_wall_clock_seconds'] >= 9 * 3600
    row['review_status']['budget_state'] = settled
    replay = await revise_budget(conn, sid, owner, event)
    assert replay['replayed'] and replay['revision'] == result['revision']
    persisted.assert_awaited_once()


async def test_newer_database_time_cannot_shorten_the_frozen_elapsed_time(paused):
    conn, row, sid, owner, _ = paused
    row['created_at'] = datetime.now(UTC) - timedelta(hours=1)
    _, _, _, view = await read_budget(conn, sid, owner)
    assert view['usage']['elapsed_seconds'] >= 9 * 3600


async def test_recommendation_leaves_the_full_original_work_window_after_a_late_pause(paused):
    conn, row, sid, owner, _ = paused
    row['created_at'] = datetime.now(UTC) - timedelta(minutes=89)
    row['state_snapshot_json']['created_at'] = row['created_at'].isoformat()
    _, _, _, view = await read_budget(conn, sid, owner)
    remaining = view['advice']['recommended']['max_wall_clock_seconds'] - view['usage']['elapsed_seconds']
    assert remaining >= view['advice']['estimated']['max_wall_clock_seconds']


@pytest.mark.parametrize('fault', [None, 'wrong_execution', 'unrelated_failure', 'unsafe', 'owner_mismatch', 'inflight'])
async def test_timeout_revision_only_for_the_owned_recoverable_checkpoint(paused, monkeypatch, fault):
    conn, row, sid, owner, persisted = paused
    state = row['state_snapshot_json']
    state['status'] = row['status'] = 'failed'
    state['runtime_status'] = 'terminal_failed'
    failure = {'category': 'workflow_error' if fault == 'unrelated_failure' else 'execution_deadline_expired',
               'execution_id': str(uuid4()) if fault == 'wrong_execution' else row['execution_id']}
    row['review_status']['workflow_failure'] = failure
    if fault == 'owner_mismatch':
        state['session']['owner_id'] = str(uuid4())
    if fault == 'inflight':
        row['review_status']['budget_state']['model_requests'] = [
            {'call_id': str(uuid4()), 'status': 'inflight', 'reserved_tokens': 2500}]
    def recovery_target(checkpoint):
        if fault != 'unsafe' and checkpoint['review_status']['workflow_failure'] == failure:
            return 'analyst'
    monkeypatch.setattr('app.research_interruption.budget_checkpoint_node', recovery_target, raising=False)
    _, _, _, view = await read_budget(conn, sid, owner)
    event = BudgetRevision(limits={'max_total_tokens': 3_000_000, 'max_tool_calls': 64,
        'max_wall_clock_seconds': 42000}, expected_revision=1, execution_id=row['execution_id'], request_id=uuid4())
    if fault:
        with pytest.raises(ValueError):
            await revise_budget(conn, sid, owner, event)
        persisted.assert_not_awaited()
        return
    try:
        revised = await revise_budget(conn, sid, owner, event)
    except ValueError as exc:
        pytest.fail(f'Recoverable expired task could not be extended: {exc}')
    assert view['budget_recovery_available']
    assert revised['status'] == 'failed' and revised['execution_id'] == row['execution_id']
    assert revised['limits']['max_wall_clock_seconds'] == 42000
    assert persisted.await_args.args[-1]['used_total_tokens'] == row['total_tokens']


async def test_owner_extension_preserves_working_time_and_tokens_for_a_resumed_legacy_stage(paused):
    from app.adaptive_budget import stage_allocation

    conn, row, sid, owner, persisted = paused
    row['review_status']['budget_state']['budget_policy_version'] = 3
    event = BudgetRevision(limits={'max_total_tokens': 2_500_000, 'max_tool_calls': 64,
        'max_wall_clock_seconds': 9 * 3600 + 600}, expected_revision=1,
        execution_id=row['execution_id'], request_id=uuid4())
    await revise_budget(conn, sid, owner, event)
    revised = persisted.await_args.args[-1]
    analysis = stage_allocation(row['state_snapshot_json'], revised, 'analyst')
    assert analysis['stage_limit'] > 1024 and analysis['audit_hold'] > 0 and analysis['report_hold'] > 0
    assert 0 < revised['audit_seconds_reserve'] < 600
    assert revised['budget_policy_version'] == 3


@pytest.mark.parametrize('clock', ['absent', 'future'])
async def test_no_fresh_deadline_for_a_task_without_a_verifiable_original_clock(paused, clock):
    conn, row, sid, owner, persisted = paused
    row['created_at'] = (datetime.now(UTC) + timedelta(days=1)) if clock == 'future' else None
    row['state_snapshot_json'].pop('created_at')
    event = BudgetRevision(limits={'max_total_tokens': 2_500_000, 'max_tool_calls': 64,
        'max_wall_clock_seconds': 42000}, expected_revision=1,
        execution_id=row['execution_id'], request_id=uuid4())
    with pytest.raises(ValueError):
        await revise_budget(conn, sid, owner, event)
    persisted.assert_not_awaited()


async def test_saved_collection_boundary_can_only_be_extended_after_the_worker_releases_it(paused):
    from app.research_interruption import acquisition_resume_node

    conn, row, sid, owner, persisted = paused
    execution = row['execution_id']
    row.update(status='failed', durable_execution_active=True)
    row['review_status']['workflow_failure'] = {'category':'execution_deadline_expired', 'execution_id':execution}
    state = row['state_snapshot_json']
    state.update(status='failed', runtime_status='terminal_failed', review_status=row['review_status'],
        plan_manifest={'task_id':sid, 'execution_id':execution}, dag={'nodes':[
            {'node_id':'n1', 'node_type':'search', 'status':'pending', 'query':'储能研究'}]})
    event = BudgetRevision(limits={'max_total_tokens': 2_500_000, 'max_tool_calls': 64,
        'max_wall_clock_seconds': 42000}, expected_revision=1, execution_id=execution, request_id=uuid4())
    with pytest.raises(ValueError):
        await revise_budget(conn, sid, owner, event)
    persisted.assert_not_awaited()
    row['durable_execution_active'] = False
    await revise_budget(conn, sid, owner, event)
    revised = persisted.await_args.args[-1]
    assert acquisition_resume_node(row, state, revised) == 'dag_executor'
