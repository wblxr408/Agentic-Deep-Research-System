"""An expired pre-dispatch session must not block a newly queued research request."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import pytest

from app.config import get_settings
from app.db import connection
from app.db.execution_control import SCHEMA_SQL
from app import research_jobs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "legacy_id,review,snapshot",
    [
        (None, None, None),
        (None, {"preserve": 1}, {"session": {"note": "retained"}}),
        (uuid4(), None, {"session": "old format"}),
    ],
)
async def test_stale_session_does_not_block_or_replay_the_next_job(
    monkeypatch, tmp_path, legacy_id, review, snapshot
):
    conn = await asyncpg.connect(get_settings().database.url, timeout=6)
    owner, old, new, execution = (uuid4() for _ in range(4))
    launches = []

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield conn

    async def acquire_pool():
        return Pool()

    def launch(command, **options):
        launches.append(command[-2])
        return SimpleNamespace(pid=701, poll=lambda: None)

    monkeypatch.setattr(connection, "get_db_pool", acquire_pool)
    monkeypatch.setattr("app.config.get_settings", get_settings)
    monkeypatch.setattr(research_jobs, "__file__", str(tmp_path / "app" / "research_jobs.py"))
    monkeypatch.setattr(
        research_jobs,
        "subprocess",
        SimpleNamespace(Popen=launch, DEVNULL=-3, CREATE_NO_WINDOW=1, CREATE_NEW_PROCESS_GROUP=2),
    )
    try:
        async with conn.transaction():
            await conn.execute("""
                CREATE TEMP TABLE auth_principals (id uuid PRIMARY KEY, is_active boolean);
                CREATE TEMP TABLE research_sessions (
                  id uuid PRIMARY KEY, owner_id uuid,execution_id uuid,status text,review_status jsonb,
                  created_at timestamp,updated_at timestamp,completed_at timestamp,
                  total_tokens integer,total_cost_usd numeric);
                CREATE TEMP TABLE session_runtime_state (
                  session_id uuid PRIMARY KEY,public_status text,runtime_status text,state_snapshot_json jsonb,
                  terminal_failure_reason text,checkpoint_seq integer,last_checkpoint_ref text,
                  current_batch_json jsonb,pending_approval_count integer,last_heartbeat_at timestamp);
                CREATE TEMP TABLE session_budget_state (
                  session_id uuid PRIMARY KEY,used_total_tokens integer,used_cost_usd numeric,used_tool_calls integer);
                CREATE TEMP TABLE approval_requests (session_id uuid,status text);
                SET LOCAL search_path TO pg_temp;
            """)
            await conn.execute(SCHEMA_SQL)
            await conn.execute(research_jobs.SCHEMA_SQL)
            await conn.execute("INSERT INTO auth_principals VALUES ($1,true)", owner)
            await conn.execute(
                """INSERT INTO research_sessions
                (id,owner_id,execution_id,status,review_status,created_at,total_tokens,total_cost_usd)
                VALUES ($1,$2,$3,'running',$4::jsonb,NOW()-interval '40 days',321,1),
                       ($5,$2,$6,'running','{}',NOW(),0,0)""",
                old,
                owner,
                legacy_id,
                json.dumps(review),
                new,
                execution,
            )
            if snapshot is not None:
                await conn.execute(
                    """INSERT INTO session_runtime_state(session_id,state_snapshot_json)
                    VALUES($1,$2::jsonb)""",
                    old,
                    json.dumps(snapshot),
                )
            await conn.execute(
                """INSERT INTO research_execution_jobs
                (execution_id,session_id,owner_id,payload,status) VALUES ($1,$2,$3,'{}','queued')""",
                execution,
                new,
                owner,
            )
            dispatcher = research_jobs.ResearchDispatcher()
            await dispatcher._dispatch()
            await dispatcher._dispatch()
            assert launches == [str(execution)]
            expired = await conn.fetchrow(
                """SELECT s.status,s.total_tokens,s.review_status,r.state_snapshot_json
                FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id WHERE s.id=$1""",
                old,
            )
            assert expired["status"] == "failed" and expired["total_tokens"] == 321
            saved = json.loads(expired["state_snapshot_json"])
            assert saved["session"]["execution_id"] == (str(legacy_id) if legacy_id else None)
            assert saved["review_status"]["last_error_category"] == "execution_deadline_expired"
            if review:
                assert (
                    saved["session"]["note"] == "retained"
                    and json.loads(expired["review_status"])["preserve"] == 1
                )
            job = await conn.fetchrow(
                "SELECT status,worker_pid FROM research_execution_jobs WHERE session_id=$1", new
            )
            assert tuple(job) == ("running", 701)
    finally:
        await conn.close()
