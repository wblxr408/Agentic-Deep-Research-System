"""One explicitly queued research execution, independent of the API process."""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sys

from app.research_limits import dispatch_clock
from app.workflow_errors import ExecutionCanceled, ExecutionControlSignal, ExecutionSuperseded

logger = logging.getLogger(__name__)


async def _init_worker_pool():
    from app.db.connection import init_db

    sig = inspect.signature(init_db)
    kwargs = {"initialize_schema": False}
    if "max_size" in sig.parameters:
        kwargs["max_size"] = 4
    if "min_size" in sig.parameters:
        kwargs["min_size"] = 1
    return await init_db(**kwargs)


async def execute(execution_id: str, token: str):
    from app.disclosure import install_log_redaction

    install_log_redaction()
    from app.db.connection import close_db
    from app.db.execution_control import decoded, persist_workflow_failure

    pool = await _init_worker_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM research_execution_jobs WHERE execution_id=$1::uuid AND claim_token=$2::uuid AND status='running' AND lease_until>NOW()",
            execution_id,
            token,
        )
        values = decoded(row["payload"]) if row else {}
        root = (
            await conn.fetchrow(
                "SELECT created_at,review_status,status,execution_id FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid",
                str(row["session_id"]),
                str(row["owner_id"]),
            )
            if row
            else None
        )
    if not root or root["status"] != "running" or str(root["execution_id"]) != execution_id:
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE research_execution_jobs SET status='superseded',finished_at=NOW(),lease_until=NULL WHERE execution_id=$1::uuid AND claim_token=$2::uuid AND status='running'",
                execution_id,
                token,
            )
        await close_db()
        return
    binding = {
        "session_id": str(row["session_id"]),
        "owner_id": str(row["owner_id"]),
        "execution_id": execution_id,
    }
    if any(str(values.get(key)) != value for key, value in binding.items()):
        async with pool.acquire() as conn, conn.transaction():
            await persist_workflow_failure(
                conn,
                binding,
                RuntimeError("research_dispatch_binding_changed"),
                "research_dispatch_binding_changed",
            )
            await conn.execute(
                "UPDATE research_execution_jobs SET status='rejected',error_category='research_dispatch_binding_changed',finished_at=NOW(),lease_until=NULL WHERE execution_id=$1::uuid AND claim_token=$2::uuid",
                execution_id,
                token,
            )
        await close_db()
        return
    try:
        values["original_created_at"], remaining = dispatch_clock(
            root["created_at"], values, decoded(root["review_status"])
        )
    except ValueError:
        remaining = 0

    async def heartbeat():
        consecutive_errors = 0
        while True:
            await asyncio.sleep(15)
            try:
                async with pool.acquire() as conn:
                    renewed = await conn.fetchval(
                        "UPDATE research_execution_jobs SET lease_until=NOW()+INTERVAL '120 seconds',updated_at=NOW() WHERE execution_id=$1::uuid AND claim_token=$2::uuid AND status='running' RETURNING execution_id",
                        execution_id,
                        token,
                    )
                consecutive_errors = 0
                if not renewed:
                    task.cancel()
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                consecutive_errors += 1
                logger.warning("Worker lease heartbeat error (%d/3): %s", consecutive_errors, type(exc).__name__)
                if consecutive_errors >= 3:
                    task.cancel()
                    return

    expired = remaining is not None and remaining <= 0
    deadline = asyncio.timeout(None if remaining is None else max(0.001, remaining))

    async def run():
        if expired:
            raise TimeoutError("execution_deadline_expired")
        async with deadline:
            from app.skills import get_skill_registry

            await get_skill_registry().load()
            from app.api.research import run_research_workflow

            await run_research_workflow(**values)

    task = asyncio.create_task(run())
    beat = asyncio.create_task(heartbeat())
    job_status = "finished"
    job_error_category: str | None = None
    try:
        await task
    except (ExecutionCanceled, ExecutionSuperseded) as sig:
        job_status = "superseded" if isinstance(sig, ExecutionSuperseded) else "canceled"
        job_error_category = sig.category
    except ExecutionControlSignal as sig:
        job_status = "failed"
        job_error_category = sig.category
        async with pool.acquire() as conn, conn.transaction():
            await persist_workflow_failure(conn, binding, sig, sig.category)
    except BaseException as error:
        is_timeout = deadline.expired() or expired or isinstance(error, TimeoutError)
        job_error_category = "execution_deadline_expired" if is_timeout else "execution_interrupted"
        job_status = "timed_out" if is_timeout else "interrupted"
        async with pool.acquire() as conn, conn.transaction():
            await persist_workflow_failure(conn, binding, error, job_error_category)
    finally:
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)
        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE research_execution_jobs
                   SET status=$3, error_category=COALESCE(error_category, $4),
                       finished_at=NOW(), lease_until=NULL, updated_at=NOW()
                   WHERE execution_id=$1::uuid AND claim_token=$2::uuid AND status='running'""",
                execution_id,
                token,
                job_status,
                job_error_category,
            )
        await close_db()


def _main() -> None:
    execution_id = sys.argv[1]
    # Prefer env-based claim token so process argv never exposes the lease secret (SEC-09).
    token = os.environ.pop("ADRS_WORKER_CLAIM_TOKEN", None) or (sys.argv[2] if len(sys.argv) > 2 else "")
    if not token:
        raise SystemExit("missing_worker_claim_token")
    asyncio.run(execute(execution_id, token))


if __name__ == "__main__":
    _main()
