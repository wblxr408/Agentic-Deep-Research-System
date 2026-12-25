"""Durable session mirrors must make progress independently of historical snapshots."""
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from app.execution_control import ExecutionControl
from app.governance.harness import HarnessSupervisor


async def test_live_checkpoints_and_lease_survive_an_unavailable_archive_and_overlay_it_once(tmp_path, monkeypatch):
    sid, owner, execution = (str(uuid4()) for _ in range(3))
    harness = HarnessSupervisor(str(tmp_path))
    archived = harness._load()
    archived['tasks'] = [
        {'id':sid, 'runtime_status':'terminal_failed', 'checkpoint':{'checkpoint_seq':1}},
        {'id':'dependent', 'runtime_status':'pending', 'depends_on':[sid]},
    ]
    harness._save(archived)
    budget = {'used_tool_calls':8, 'max_tool_calls':9, 'used_total_tokens':7400}
    snapshot = {'task_id':sid, 'session':{'execution_id':execution,'owner_id':owner},
                'current_executing_nodes':['search'], 'budget_state':budget}
    root = {'status':'running', 'runtime_status':'running', 'checkpoint_seq':2,
            'review_status':{'budget_state':budget}, 'state_snapshot_json':snapshot,
            'total_tokens':7400, 'total_cost_usd':0.07}

    class Store:
        @asynccontextmanager
        async def acquire(self):
            yield self
        transaction = acquire
        execute = AsyncMock()
        fetchrow = AsyncMock(return_value=root)

    monkeypatch.setattr('app.db.connection.get_db_pool', AsyncMock(return_value=Store()))
    monkeypatch.setattr('app.config.get_settings', lambda: SimpleNamespace(
        harness=SimpleNamespace(state_root=str(tmp_path), worker_id='worker')))
    control = ExecutionControl(sid, owner, execution)
    # Simulate a read or write failure on an unrelated, historical volume.
    previous_open = Path.open
    def unavailable(path, *args, **kwargs):
        if path in (harness.tasks_path, harness.backup_path):
            raise OSError('archive temporarily unavailable')
        return previous_open(path, *args, **kwargs)

    with monkeypatch.context() as archive:
        archive.setattr(Path, 'open', unavailable)
        assert await control.mirror_runtime()
        root['checkpoint_seq'] = 3
        snapshot['current_executing_nodes'] = ['read']
        assert await control.mirror_runtime()
        fresh = HarnessSupervisor(str(tmp_path))
        assert fresh.renew_lease(sid, worker_id='next')['lease']['claimed_by'] == 'next'
        latest = fresh.get_task(sid)
        assert latest['checkpoint']['checkpoint_seq'] == 3
        assert latest['checkpoint']['current_batch'] == ['read']
        assert latest['checkpoint']['state_snapshot']['budget_state'] == budget

    summary = fresh.get_status_summary()
    assert (summary['tasks_total'], summary['running'], summary['terminal_failed'], summary['blocked']) == (2,1,0,0)
    assert fresh.validate_dependencies()['blocked'] == 0
    root.update(status='canceled', runtime_status='canceled', checkpoint_seq=4)
    assert await control.mirror_runtime()
    finished = HarnessSupervisor(str(tmp_path))
    assert finished.get_task(sid)['runtime_status'] == 'canceled'
    assert finished.get_status_summary()['canceled'] == 1
    assert finished.get_task('dependent')['runtime_status'] == 'pending'
