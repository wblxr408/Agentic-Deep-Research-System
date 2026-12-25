"""Durable dispatch, detached execution and bounded event replay on PostgreSQL.

Only explicit create/resume handlers enqueue work. A missing worker never grants
permission to replay unknown requests or reset a root's deadline.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from app.db.execution_control import decoded, persist_workflow_failure, tool_receipt
from app.db.json import dumps_json
from app.research_limits import dispatch_clock
from app.security.sandbox import build_sanitized_env, popen_isolation_kwargs

logger = logging.getLogger(__name__)
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS research_execution_jobs (
 execution_id UUID PRIMARY KEY,session_id UUID NOT NULL REFERENCES research_sessions(id) ON DELETE CASCADE,
 owner_id UUID NOT NULL,payload JSONB NOT NULL,status TEXT NOT NULL DEFAULT 'queued',
 claim_token UUID,worker_pid INTEGER,lease_until TIMESTAMPTZ,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),finished_at TIMESTAMPTZ,error_category TEXT
);
CREATE INDEX IF NOT EXISTS idx_research_jobs_dispatch ON research_execution_jobs(status,created_at);
CREATE TABLE IF NOT EXISTS research_execution_events (
 id BIGSERIAL PRIMARY KEY,session_id UUID NOT NULL REFERENCES research_sessions(id) ON DELETE CASCADE,
 execution_id UUID NOT NULL,event_type TEXT NOT NULL,payload JSONB NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_research_events_replay ON research_execution_events(session_id,execution_id,id);
"""


def max_concurrent_jobs() -> int:
    raw = os.environ.get("RESEARCH_MAX_CONCURRENT_JOBS") or os.environ.get("RESEARCH_MAX_CONCURRENT_WORKERS") or "4"
    try:
        return max(1, min(16, int(raw)))
    except ValueError:
        return 4


def _prune_worker_logs(log_dir: Path, *, max_files: int = 200, max_age_seconds: int = 86400 * 7) -> None:
    try:
        entries = sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    cutoff = time.time() - max_age_seconds
    for idx, path in enumerate(entries):
        try:
            if idx >= max_files or path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            continue


async def enqueue(conn, **values):
    """The caller's root transition transaction also commits its dispatch intent."""
    root = await conn.fetchrow(
        "SELECT status,execution_id,created_at FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid",
        str(values["session_id"]),
        str(values["owner_id"]),
    )
    if not root or root["status"] != "running" or str(root["execution_id"]) != str(values["execution_id"]):
        raise ValueError("research_dispatch_binding_changed")
    values["original_created_at"], _ = dispatch_clock(root["created_at"], values, {})
    if values.get("frozen_model_routing"):
        from app.model_routing import validate_current

        validate_current(values["frozen_model_routing"])
    elif values.get("resume_state") is None:
        from app.data_governance import model_class
        from app.model_routing import freeze_model_routing

        understanding = values.get("query_understanding") or {}
        values["frozen_model_routing"] = freeze_model_routing(
            private=bool(values.get("use_internal_docs")),
            data_class=model_class((understanding.get("data_governance") or {}).get("initial_class", "public")),
            deep=(understanding.get("slots") or {}).get("depth") == "deep",
            complexity=(understanding.get("complexity") or {}).get("level", "moderate"),
        )
    await conn.execute(
        """INSERT INTO research_execution_jobs(execution_id,session_id,owner_id,payload)
           VALUES($1::uuid,$2::uuid,$3::uuid,$4::jsonb) ON CONFLICT(execution_id) DO NOTHING""",
        str(values["execution_id"]),
        str(values["session_id"]),
        str(values["owner_id"]),
        dumps_json(values),
    )


async def _settle_lost_reads(conn, session_id, owner_id):
    """Close expired read reservations only after the owning worker is fenced."""
    rows = await conn.fetch(
        """
        SELECT s.execution_id, t.operation_id, t.payload, NOW() AS observed_at
        FROM research_sessions s
        JOIN research_execution_jobs j ON j.execution_id=s.execution_id
            AND j.session_id=s.id AND j.owner_id=s.owner_id
        JOIN research_tool_receipts t ON t.session_id=s.id AND t.owner_id=s.owner_id
            AND t.execution_id=s.execution_id
        WHERE s.id=$1::uuid AND s.owner_id=$2::uuid AND s.status='failed'
          AND s.review_status #>> '{workflow_failure,category}'='worker_lease_expired'
          AND j.status='interrupted' AND j.error_category='worker_lease_expired'
          AND (j.lease_until IS NULL OR j.lease_until < NOW()) AND t.payload->>'status'='inflight'
          AND t.payload->>'tool' IN ('browser','search','rag')
        FOR UPDATE OF s""",
        session_id,
        owner_id,
    )
    for row in rows:
        receipt = decoded(row["payload"])
        try:
            expires = datetime.fromisoformat(receipt["expires_at"])
        except (ValueError, KeyError, TypeError):
            continue
        if (
            expires.tzinfo is None
            or expires.astimezone(UTC) >= row["observed_at"]
            or receipt.get("operation_id") != row["operation_id"]
            or type(receipt.get("call_allowance")) is not int
            or receipt["call_allowance"] <= 0
        ):
            continue
        root = dict(session_id=str(session_id), owner_id=str(owner_id), execution_id=str(row["execution_id"]))
        await tool_receipt(
            conn,
            root,
            {**receipt, **root, "task_id": str(session_id), "node_type": receipt["tool"]},
            error="worker_lease_expired",
        )


async def _sweep_expired_failed_reads(conn) -> None:
    """Periodic global sweep settling expired inflight tool receipts on already-failed sessions (WFL-10)."""
    orphans = await conn.fetch(
        """
        SELECT DISTINCT s.id, s.owner_id
        FROM research_sessions s
        JOIN research_tool_receipts t ON t.session_id=s.id AND t.owner_id=s.owner_id
            AND t.execution_id=s.execution_id
        WHERE s.status='failed'
          AND s.review_status #>> '{workflow_failure,category}'='worker_lease_expired'
          AND t.payload->>'status'='inflight'
          AND t.payload->>'tool' IN ('browser','search','rag')
        LIMIT 16"""
    )
    for orphan in orphans:
        await _settle_lost_reads(conn, orphan["id"], orphan["owner_id"])


async def reconcile(conn, *, session_id=None, owner_id=None):
    """Fence stale/expired execution state; never dispatch old research."""
    rows = await conn.fetch(
        """SELECT s.id,s.owner_id,s.execution_id,s.created_at,s.review_status,
                  r.last_heartbeat_at,j.status AS job_status,j.lease_until,j.payload
           FROM research_sessions s LEFT JOIN session_runtime_state r ON r.session_id=s.id
           LEFT JOIN research_execution_jobs j ON j.execution_id=s.execution_id
           WHERE s.status='running' AND s.owner_id IS NOT NULL AND ($1::uuid IS NULL OR s.id=$1::uuid)
             AND ($2::uuid IS NULL OR s.owner_id=$2::uuid)
             AND ((j.status='running' AND j.lease_until<NOW()) OR
                  (COALESCE(j.status,'legacy')!='running' AND
                   COALESCE(r.last_heartbeat_at,s.created_at)<NOW()-INTERVAL '120 seconds'))
           ORDER BY s.created_at LIMIT 64 FOR UPDATE OF s SKIP LOCKED""",
        session_id,
        owner_id,
    )
    for row in rows:
        review = decoded(row["review_status"])
        payload = decoded(row["payload"])
        try:
            _, remaining = dispatch_clock(row["created_at"], payload, review)
            expired = remaining is not None and remaining <= 0
        except ValueError:
            expired = True
        if row["job_status"] == "queued" and not expired:
            continue
        category = "execution_deadline_expired" if expired else "worker_lease_expired"
        binding = {
            "session_id": str(row["id"]),
            "owner_id": str(row["owner_id"]),
            "execution_id": str(row["execution_id"]) if row["execution_id"] is not None else None,
        }
        await persist_workflow_failure(conn, binding, RuntimeError(category), category)
        if binding["execution_id"] is None:
            continue
        await conn.execute(
            """UPDATE research_execution_jobs SET status='interrupted',error_category=$2,
               finished_at=NOW(),updated_at=NOW() WHERE execution_id=$1::uuid AND status IN ('queued','running')""",
            binding["execution_id"],
            category,
        )
        if category == "worker_lease_expired" and not session_id:
            await _settle_lost_reads(conn, row["id"], row["owner_id"])
    if session_id and owner_id:
        await _settle_lost_reads(conn, session_id, owner_id)
    elif not session_id:
        await _sweep_expired_failed_reads(conn)


async def retain_event(session_id, execution_id, event_type, data):
    from app.db.connection import get_db_pool

    pool = await get_db_pool()
    value = dumps_json(data)
    if len(value.encode("utf-8")) > 262144:
        value = dumps_json({"execution_id": execution_id, "delivery_gap": True, "recovery": "reload_saved_research"})
    from app.execution_control import current_publication_connection

    @asynccontextmanager
    async def connection():
        existing = current_publication_connection()
        if existing is not None:
            yield existing
        else:
            async with pool.acquire() as acquired:
                yield acquired

    async with connection() as conn:
        event_id = await conn.fetchval(
            """INSERT INTO research_execution_events(session_id,execution_id,event_type,payload)
               SELECT s.id,s.execution_id,$3,$4::jsonb FROM research_sessions s
               WHERE s.id=$1::uuid AND s.execution_id=$2::uuid RETURNING id""",
            session_id,
            execution_id,
            event_type,
            value,
        )
        if event_id and event_id % 64 == 0:
            await conn.execute(
                """DELETE FROM research_execution_events WHERE session_id=$1::uuid AND id<
                   COALESCE((SELECT id FROM research_execution_events WHERE session_id=$1::uuid ORDER BY id DESC OFFSET 599 LIMIT 1),0)""",
                session_id,
            )
    return event_id


async def event_rows(session_id, execution_id, cursor):
    from app.db.connection import get_db_pool

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return await conn.fetch(
            """SELECT id,event_type,payload FROM research_execution_events
               WHERE session_id=$1::uuid AND execution_id=$2::uuid AND id>$3 ORDER BY id LIMIT 100""",
            session_id,
            execution_id,
            cursor,
        )


class ResearchDispatcher:
    """Dispatch committed requests to bounded, independently owned OS processes."""

    def __init__(self):
        self.task = None
        self.children: dict[str, tuple[subprocess.Popen, str]] = {}
        self._last_prune = 0.0

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        # Running children own their leases. API shutdown does not cancel them.

    async def _reap_dead_children(self, conn) -> None:
        """Immediately expire DB leases for child workers that crashed early (WFL-10)."""
        dead: list[tuple[str, str, int]] = []
        alive: dict[str, tuple[subprocess.Popen, str]] = {}
        for exec_id, (proc, tok) in self.children.items():
            code = proc.poll()
            if code is None:
                alive[exec_id] = (proc, tok)
            else:
                dead.append((exec_id, tok, code))
        self.children = alive
        for exec_id, tok, code in dead:
            updated = await conn.fetchval(
                """UPDATE research_execution_jobs
                   SET lease_until=NOW()-INTERVAL '1 second', updated_at=NOW()
                   WHERE execution_id=$1::uuid AND claim_token=$2::uuid AND status='running'
                   RETURNING execution_id""",
                exec_id,
                tok,
            )
            if updated:
                logger.warning("Research worker %s exited early (code=%s); expiring lease immediately", exec_id, code)

    async def _dispatch(self):
        from app.db.connection import get_db_pool

        pool = await get_db_pool()
        async with pool.acquire() as conn, conn.transaction():
            await self._reap_dead_children(conn)
            await reconcile(conn)
            await conn.execute(
                """UPDATE research_execution_jobs j SET status='superseded',finished_at=NOW(),updated_at=NOW()
                   WHERE j.status='queued' AND NOT EXISTS(SELECT 1 FROM research_sessions s WHERE s.id=j.session_id
                       AND s.execution_id=j.execution_id AND s.status='running')"""
            )
            await conn.execute("SELECT pg_advisory_xact_lock(1938402,1)")
            active = await conn.fetchval(
                "SELECT COUNT(*) FROM research_execution_jobs WHERE status='running' AND lease_until>NOW()"
            )
            if active >= max_concurrent_jobs():
                return
            from app.config import get_settings

            local = not get_settings().security.auth_enabled
            row = await conn.fetchrow(
                """SELECT j.execution_id FROM research_execution_jobs j
                   JOIN research_sessions s ON s.id=j.session_id AND s.owner_id=j.owner_id
                   LEFT JOIN auth_principals p ON p.id=j.owner_id
                   WHERE j.status='queued' AND s.status='running'
                     AND s.execution_id=j.execution_id
                     AND (p.is_active=TRUE OR ($1 AND j.owner_id='00000000-0000-0000-0000-000000000000'::uuid))
                   ORDER BY j.created_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
                local,
            )
            if not row:
                return
            token = str(uuid4())
            execution = str(row["execution_id"])
            await conn.execute(
                "UPDATE research_execution_jobs SET status='running',claim_token=$2::uuid,lease_until=NOW()+INTERVAL '120 seconds',updated_at=NOW() WHERE execution_id=$1::uuid",
                execution,
                token,
            )
        root = Path(__file__).resolve().parent.parent
        log_dir = root / "outputs" / "research-workers"
        log_dir.mkdir(parents=True, exist_ok=True)
        now = time.monotonic()
        if now - self._last_prune > 3600:
            _prune_worker_logs(log_dir)
            self._last_prune = now
        try:
            # Sanitized worker env (SEC-09): pass claim_token via env instead of argv.
            worker_env = build_sanitized_env(
                "worker",
                extra={"PYTHONUTF8": "1", "ADRS_WORKER_CLAIM_TOKEN": token},
            )
            iso_kwargs = popen_isolation_kwargs()
            with (log_dir / (execution + ".log")).open("ab") as output:
                process = subprocess.Popen(
                    [sys.executable, "-m", "app.research_worker", execution],
                    cwd=str(root),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=output,
                    env=worker_env,
                    close_fds=True,
                    **iso_kwargs,
                )
            self.children[execution] = (process, token)
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE research_execution_jobs SET worker_pid=$3 WHERE execution_id=$1::uuid AND claim_token=$2::uuid",
                    execution,
                    token,
                    process.pid,
                )
        except OSError as error:
            logger.error("Research worker launch failed: %s", type(error).__name__)
            async with pool.acquire() as conn, conn.transaction():
                await conn.execute(
                    "UPDATE research_execution_jobs SET lease_until=NOW()-INTERVAL '121 seconds' WHERE execution_id=$1::uuid AND claim_token=$2::uuid",
                    execution,
                    token,
                )
                await reconcile(conn)

    async def _loop(self):
        while True:
            try:
                await self._dispatch()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning("Research dispatch unavailable: %s", type(error).__name__)
            await asyncio.sleep(2)
