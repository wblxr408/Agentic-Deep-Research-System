"""An owner extension applies to one cumulative clock across queue and collection."""
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app import research_jobs, research_worker
from app.db.execution_control import decoded
from app.graph.compiler import _build_budget_state
from app.research_interruption import acquisition_resume_node


@pytest.fixture
def task():
    session, owner, execution = (str(uuid4()) for _ in range(3))
    now = datetime.now(UTC)
    oldest = now - timedelta(hours=2)
    binding = dict(session_id=session, owner_id=owner, execution_id=execution)
    budget = dict(max_total_tokens=20000, max_tool_calls=8, max_wall_clock_seconds=3600)
    state = dict(task_id=session, status='paused', review_status={'reason':'wall_clock_limit'},
                 created_at=(now - timedelta(minutes=25)).replace(tzinfo=None).isoformat(),
                 session={**binding, 'created_at':oldest.astimezone(timezone(timedelta(hours=8))).isoformat()},
                 plan_manifest={'task_id':session, 'execution_id':execution},
                 dag={'nodes':[dict(node_id='read', node_type='search', status='pending')]},
                 budget_state=budget)
    root = dict(id=session, status='running', review_status={},
                created_at=(now-timedelta(minutes=5)).replace(tzinfo=None), **binding)
    return root, dict(resume_state=state, **binding), oldest.replace(tzinfo=None)


async def test_enqueue_preserves_earlier_session_start_as_naive_utc(task):
    root, payload, oldest = task
    conn = SimpleNamespace(fetchrow=AsyncMock(return_value=root), execute=AsyncMock())
    await research_jobs.enqueue(conn, **payload)
    claimed = decoded(conn.execute.await_args.args[-1])
    assert datetime.fromisoformat(claimed['original_created_at']) == oldest


def test_collection_requires_more_time_if_an_older_session_exhausted_the_allowance(task):
    root, payload, _ = task
    state = payload['resume_state']
    assert acquisition_resume_node({**root, 'status':'paused'}, state, state['budget_state']) is None


@pytest.mark.parametrize('elapsed', [0, 9000])
def test_next_batch_charges_the_earliest_start_and_never_refunds_elapsed_seconds(task, elapsed):
    _, payload, _ = task
    state = payload['resume_state']
    state['budget_state']['elapsed_wall_clock_seconds'] = elapsed
    budget = _build_budget_state(state)
    assert budget['hard_stop_reason'] == 'wall_clock_limit'
    assert budget['elapsed_wall_clock_seconds'] >= max(7200, elapsed)


async def test_reconcile_distinguishes_old_expiry_from_a_queued_owner_extension(task, monkeypatch):
    root, payload, _ = task
    renewed = {**root, 'id':str(uuid4()), 'execution_id':str(uuid4()),
               'created_at':datetime.now(UTC)-timedelta(hours=2),
               'review_status':{'initial_budget':{'max_wall_clock_seconds':600}},
               'job_status':'queued', 'payload':{'resume_state':{'budget_state':{'max_wall_clock_seconds':10800}}}}
    conn = SimpleNamespace(fetch=AsyncMock(return_value=[
        {**root, 'job_status':'queued', 'payload':payload}, renewed]), execute=AsyncMock())
    fail = AsyncMock()
    monkeypatch.setattr(research_jobs, 'persist_workflow_failure', fail)
    await research_jobs.reconcile(conn)
    assert [(call.args[1]['session_id'], call.args[3]) for call in fail.await_args_list] == [
        (root['id'], 'execution_deadline_expired')]


async def test_claimed_job_never_starts_billable_work_after_its_snapshot_expired(task, monkeypatch):
    root, payload, _ = task

    class Store:
        @asynccontextmanager
        async def acquire(self):
            yield self
        transaction = acquire
        fetchrow = AsyncMock(side_effect=[{**root, 'payload':payload}, root])
        execute = AsyncMock()

    save, run = AsyncMock(), AsyncMock()
    monkeypatch.setattr('app.db.connection.init_db', AsyncMock(return_value=Store()))
    monkeypatch.setattr('app.db.connection.close_db', AsyncMock())
    monkeypatch.setattr('app.db.execution_control.persist_workflow_failure', save)
    monkeypatch.setattr('app.skills.get_skill_registry', lambda: SimpleNamespace(load=AsyncMock()))
    monkeypatch.setattr('app.api.research.run_research_workflow', run)
    await research_worker.execute(root['execution_id'], str(uuid4()))
    run.assert_not_awaited()
    assert save.await_args.args[3] == 'execution_deadline_expired'
