"""
Database connection management and models.

PostgreSQL + pgvector for document storage and hybrid retrieval.
Redis for session cache and LLM response cache.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import asyncpg

from app.config import get_settings
from app.db.matching import MATCHING_SCHEMA_SQL
from app.db.presets import PRESET_SCHEMA_SQL
from app.db.report_delivery import SCHEMA_SQL as REPORT_DELIVERY_SCHEMA_SQL
from app.db.research_quality import SCHEMA_SQL as RESEARCH_QUALITY_SCHEMA_SQL
from app.db.execution_control import SCHEMA_SQL as EXECUTION_CONTROL_SCHEMA_SQL
from app.db.retrieval_indexes import RETRIEVAL_SCHEMA_SQL
from app.source_lifecycle import SCHEMA_SQL as LIFECYCLE_SCHEMA_SQL
from app.db.text_search import regconfig_sql_literal, resolve_text_search_config
from app.db.accounts import migrate_accounts
from app.db.skill_versions import SCHEMA_SQL as SKILL_VERSIONS_SCHEMA_SQL
from app.db.source_sync import SCHEMA_SQL as SOURCE_SYNC_SCHEMA_SQL
from app.db.source_cdc import SCHEMA_SQL as SOURCE_CDC_SCHEMA_SQL
from app.db.document_processing import SCHEMA_SQL as DOCUMENT_PROCESSING_SCHEMA_SQL
from app.db.source_assets import SCHEMA_SQL as SOURCE_ASSETS_SCHEMA_SQL

if TYPE_CHECKING:
    import redis.asyncio as redis

logger = logging.getLogger(__name__)

# Global pool instances & event-loop-scoped synchronization locks
_db_pool: Any | None = None
_redis_client: Any | None = None
_fts_config: str | None = None
_pgvector_iterative_scan: bool | None = None
_db_init_lock_pair: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
_redis_init_lock_pair: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
_wakeup_bus: DbWakeupBus | None = None

DEFAULT_WAKEUP_CHANNELS: tuple[str, ...] = (
    "adrs_sse_events",
    "adrs_auth_revoked",
    "adrs_dispatch",
    "adrs_cancel",
)


def _get_db_init_lock() -> asyncio.Lock:
    global _db_init_lock_pair
    loop = asyncio.get_running_loop()
    if _db_init_lock_pair is None or _db_init_lock_pair[0] is not loop:
        _db_init_lock_pair = (loop, asyncio.Lock())
    return _db_init_lock_pair[1]


def _get_redis_init_lock() -> asyncio.Lock:
    global _redis_init_lock_pair
    loop = asyncio.get_running_loop()
    if _redis_init_lock_pair is None or _redis_init_lock_pair[0] is not loop:
        _redis_init_lock_pair = (loop, asyncio.Lock())
    return _redis_init_lock_pair[1]


class DbWakeupBus:
    """Single dedicated PostgreSQL LISTEN/NOTIFY multiplexer for low-latency cross-worker wakeups."""

    def __init__(self, channels: tuple[str, ...] = DEFAULT_WAKEUP_CHANNELS) -> None:
        self._channels = channels
        self._subscribers: dict[str, set[Callable[[str, str], None]]] = {ch: set() for ch in channels}
        self._conn: asyncpg.Connection | None = None
        self._runner_task: asyncio.Task[Any] | None = None
        self._stop_event: asyncio.Event | None = None
        self._connected_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def subscribe(self, channel: str, callback: Callable[[str, str], None]) -> None:
        self._subscribers.setdefault(channel, set()).add(callback)

    def unsubscribe(self, channel: str, callback: Callable[[str, str], None]) -> None:
        bucket = self._subscribers.get(channel)
        if bucket is not None:
            bucket.discard(callback)

    def notify_local(self, channel: str, payload: str = "") -> None:
        """Immediately wake in-process subscribers without waiting for a PG round-trip."""
        callbacks = list(self._subscribers.get(channel) or ())
        for cb in callbacks:
            try:
                cb(channel, payload)
            except Exception:
                logger.debug("DbWakeupBus subscriber callback error on channel=%s", channel, exc_info=True)

    def _on_pg_notify(self, _conn: Any, _pid: int, channel: str, payload: str) -> None:
        self.notify_local(channel, payload)

    async def ensure_started(self) -> bool:
        """Start the dedicated background listener if not already running on the current loop."""
        loop = asyncio.get_running_loop()
        if (
            self._runner_task is not None
            and not self._runner_task.done()
            and self._loop is loop
        ):
            return self._conn is not None
        self._loop = loop
        self._stop_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._runner_task = loop.create_task(self._run(), name="adrs-db-wakeup-bus")
        try:
            await asyncio.wait_for(self._connected_event.wait(), timeout=0.5)
        except (asyncio.TimeoutError, Exception):
            pass
        return self._conn is not None

    async def _run(self) -> None:
        backoff = 1.0
        assert self._stop_event is not None
        assert self._connected_event is not None
        while not self._stop_event.is_set():
            conn: asyncpg.Connection | None = None
            try:
                dsn = get_settings().database.url
                conn = await asyncpg.connect(dsn, timeout=5.0)
                self._conn = conn
                for ch in self._channels:
                    await conn.add_listener(ch, self._on_pg_notify)
                backoff = 1.0
                self._connected_event.set()
                while not self._stop_event.is_set():
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=25.0)
                    except asyncio.TimeoutError:
                        # Lightweight liveness ping on the dedicated listener socket.
                        await conn.fetchval("SELECT 1")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("DbWakeupBus listener disconnected (%s); retrying in %.1fs", type(exc).__name__, backoff)
                self._connected_event.clear()
                self._conn = None
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 15.0)
            finally:
                self._conn = None
                if conn is not None:
                    try:
                        if not conn.is_closed():
                            await conn.close()
                    except Exception:
                        pass

    async def wait(
        self,
        channel: str,
        *,
        timeout: float = 15.0,
        predicate: Callable[[str], bool] | None = None,
    ) -> str | None:
        """Wait for a notification matching predicate on channel, or return None on timeout."""
        await self.ensure_started()
        event = asyncio.Event()
        matched_payload: list[str] = []

        def _handler(_ch: str, payload: str) -> None:
            if predicate is None or predicate(payload):
                if not matched_payload:
                    matched_payload.append(payload)
                event.set()

        self.subscribe(channel, _handler)
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return matched_payload[0] if matched_payload else ""
        except asyncio.TimeoutError:
            return None
        finally:
            self.unsubscribe(channel, _handler)

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._runner_task is not None and not self._runner_task.done():
            self._runner_task.cancel()
            try:
                await self._runner_task
            except (asyncio.CancelledError, Exception):
                pass
        self._runner_task = None
        if self._conn is not None:
            try:
                if not self._conn.is_closed():
                    await self._conn.close()
            except Exception:
                pass
            self._conn = None


def get_wakeup_bus() -> DbWakeupBus:
    global _wakeup_bus
    if _wakeup_bus is None:
        _wakeup_bus = DbWakeupBus()
    return _wakeup_bus


async def notify_db_channel(conn: Any | None, channel: str, payload: str = "") -> None:
    """Emit PostgreSQL NOTIFY (when conn is provided) and wake local in-process subscribers."""
    safe_payload = (payload or "")[:7500]
    if conn is not None:
        try:
            await conn.execute("SELECT pg_notify($1, $2)", channel, safe_payload)
        except Exception:
            logger.debug("pg_notify failed for channel=%s", channel, exc_info=True)
    if _wakeup_bus is not None:
        _wakeup_bus.notify_local(channel, safe_payload)


def _parse_semver_tuple(raw: str | None) -> tuple[int, int]:
    if not raw:
        return (0, 0)
    match = re.match(r"^\s*(\d+)\.(\d+)", str(raw))
    if not match:
        return (0, 0)
    return int(match.group(1)), int(match.group(2))


async def pgvector_supports_iterative_scan(conn: Any | None = None) -> bool:
    """Detect pgvector >= 0.8 once per process for safe HNSW iterative_scan support."""
    global _pgvector_iterative_scan
    if _pgvector_iterative_scan is not None:
        return _pgvector_iterative_scan
    try:
        if conn is not None:
            version = await conn.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        else:
            pool = await get_db_pool()
            async with pool.acquire() as acquired:
                version = await acquired.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        _pgvector_iterative_scan = _parse_semver_tuple(version) >= (0, 8)
    except Exception:
        _pgvector_iterative_scan = False
    return _pgvector_iterative_scan


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 200) -> int:
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        return max(minimum, min(maximum, int(raw)))
    except ValueError:
        return default


async def init_db(
    *,
    initialize_schema: bool = True,
    prepared_schema: bool = False,
    min_size: int | None = None,
    max_size: int | None = None,
) -> asyncpg.Pool:
    """
    Initialize PostgreSQL connection pool and create tables if needed.
    """
    global _db_pool, _fts_config, _pgvector_iterative_scan
    if _db_pool is not None:
        return _db_pool

    async with _get_db_init_lock():
        if _db_pool is not None:
            return _db_pool

        settings = get_settings()
        resolved_min = min_size if min_size is not None else _env_int("DB_POOL_MIN_SIZE", 2, minimum=1, maximum=50)
        resolved_max = max_size if max_size is not None else _env_int("DB_POOL_MAX_SIZE", 20, minimum=resolved_min, maximum=200)
        pool = await asyncpg.create_pool(
            settings.database.url,
            min_size=resolved_min,
            max_size=resolved_max,
            command_timeout=60.0,
            max_inactive_connection_lifetime=300.0,
            statement_cache_size=256,
        )
        if not initialize_schema:
            # Detached jobs attach to an already committed API schema; repeated
            # ALTERs must not block another root's active tool receipts.
            async with pool.acquire() as conn:
                _fts_config = await resolve_text_search_config(conn, log=logger)
                await pgvector_supports_iterative_scan(conn)
            _db_pool = pool
            return pool

        # Create tables under guaranteed try/finally advisory lock protection
        async with pool.acquire() as conn:
            _fts_config = await resolve_text_search_config(conn, log=logger)
            from app.db.schema_state import VERSION, prepare_metadata, mark_ready, require_idle_upgrade
            await conn.execute('SELECT pg_advisory_lock(1938402,2)')
            try:
                await prepare_metadata(conn)
                current_version = await conn.fetchval('SELECT version FROM app_schema_generation WHERE singleton=TRUE')
                if prepared_schema and current_version != VERSION:
                    from app.db.schema_state import install_product_schema
                    await require_idle_upgrade(conn)
                    await install_product_schema(conn)
                    await mark_ready(conn)
                if prepared_schema or current_version == VERSION:
                    await pgvector_supports_iterative_scan(conn)
                    _db_pool = pool
                    return pool
                await require_idle_upgrade(conn)
                fts_config_sql = regconfig_sql_literal(_fts_config)
                await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
                await pgvector_supports_iterative_scan(conn)
                await conn.execute(f"""
                    CREATE TABLE IF NOT EXISTS documents (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        source_id UUID,
                        source_name TEXT,
                        source_type VARCHAR(20) DEFAULT 'manual',
                        chunk_index INTEGER DEFAULT 0,
                        chunk_count INTEGER DEFAULT 1,
                        content TEXT NOT NULL,
                        metadata JSONB DEFAULT '{{}}',
                        embedding VECTOR({settings.rag.embed_dimension}),
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS source_id UUID")
                await conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS source_name TEXT")
                await conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS source_type VARCHAR(20) DEFAULT 'manual'")
                await conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS chunk_index INTEGER DEFAULT 0")
                await conn.execute("ALTER TABLE documents ADD COLUMN IF NOT EXISTS chunk_count INTEGER DEFAULT 1")
                try:
                    await conn.execute(f"""
                        CREATE INDEX IF NOT EXISTS idx_documents_fts
                        ON documents USING gin (to_tsvector({fts_config_sql}, content))
                    """)
                except (OSError, RuntimeError, asyncpg.PostgresError) as exc:
                    logger.warning(
                        "Failed to create FTS index with config '%s', falling back to 'simple': %s",
                        _fts_config,
                        exc,
                    )
                    _fts_config = "simple"
                    await conn.execute("""
                        CREATE INDEX IF NOT EXISTS idx_documents_fts
                        ON documents USING gin (to_tsvector('simple', content))
                    """)
                # Partial HNSW index for fast approximate vector search (A2AB-03 scoped pre-filter).
                try:
                    await conn.execute("""
                        CREATE INDEX IF NOT EXISTS idx_documents_embedding_hnsw
                        ON documents USING hnsw (embedding vector_cosine_ops)
                        WITH (m = 16, ef_construction = 64)
                        WHERE embedding IS NOT NULL
                    """)
                except (OSError, RuntimeError, asyncpg.PostgresError) as exc:
                    logger.debug("Skipped HNSW vector index creation (dimension/extension limit): %s", exc)

                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS document_sources (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        name TEXT NOT NULL,
                        group_name TEXT NOT NULL,
                        source_type VARCHAR(20) DEFAULT 'manual',
                        file_name TEXT,
                        file_ext VARCHAR(20),
                        status VARCHAR(20) DEFAULT 'active',
                        original_text TEXT,
                        chunk_size INTEGER DEFAULT 400,
                        chunk_overlap INTEGER DEFAULT 80,
                        metadata JSONB DEFAULT '{}',
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_document_sources_group
                    ON document_sources (group_name)
                """)

                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS research_sessions (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        user_query TEXT NOT NULL,
                        status VARCHAR(20) DEFAULT 'pending',
                        research_plan JSONB DEFAULT '[]',
                        skill_context JSONB DEFAULT '{}',
                        guardrail_decision JSONB DEFAULT NULL,
                        guardrail_trace JSONB DEFAULT '[]',
                        evidence_status JSONB DEFAULT NULL,
                        review_status JSONB DEFAULT NULL,
                        prompt_profile VARCHAR(50),
                        prompt_template TEXT,
                        enabled_tools JSONB DEFAULT '[]',
                        final_report TEXT,
                        citations JSONB DEFAULT '[]',
                        agent_trace JSONB DEFAULT '[]',
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW(),
                        completed_at TIMESTAMP
                    )
                """)
                await conn.execute("""
                    ALTER TABLE research_sessions
                    ADD COLUMN IF NOT EXISTS skill_context JSONB DEFAULT '{}'
                """)
                await conn.execute("ALTER TABLE research_sessions ADD COLUMN IF NOT EXISTS request_payload JSONB")
                await conn.execute("ALTER TABLE research_sessions ADD COLUMN IF NOT EXISTS execution_id UUID")
                await conn.execute("ALTER TABLE research_sessions ADD COLUMN IF NOT EXISTS total_tokens INTEGER DEFAULT 0")
                await conn.execute("ALTER TABLE research_sessions ADD COLUMN IF NOT EXISTS total_cost_usd NUMERIC(10, 6) DEFAULT 0")
                await conn.execute("ALTER TABLE research_sessions DROP CONSTRAINT IF EXISTS research_sessions_status_check")
                await conn.execute("ALTER TABLE research_sessions ADD CONSTRAINT research_sessions_status_check CHECK (status IN ('pending', 'running', 'completed', 'failed', 'paused', 'canceled'))")

                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS citations (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        session_id UUID REFERENCES research_sessions(id) ON DELETE CASCADE,
                        citation_id VARCHAR(20),
                        source_url TEXT,
                        source_title TEXT,
                        source_type VARCHAR(20),
                        extracted_evidence TEXT,
                        relevance_score FLOAT,
                        access_timestamp TIMESTAMP,
                        created_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_citations_session
                    ON citations (session_id)
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS tool_call_audit (
                        call_id TEXT PRIMARY KEY,
                        session_id UUID REFERENCES research_sessions(id) ON DELETE CASCADE,
                        node_id VARCHAR(64),
                        agent_type VARCHAR(50) NOT NULL,
                        tool_name VARCHAR(100) NOT NULL,
                        args_json JSONB DEFAULT '{}',
                        args_hash VARCHAR(64),
                        status VARCHAR(32) NOT NULL,
                        error_category VARCHAR(64),
                        error_message TEXT,
                        retry_count INTEGER DEFAULT 0,
                        result_summary TEXT,
                        result_hash VARCHAR(64),
                        tokens_used INTEGER DEFAULT 0,
                        cost_usd NUMERIC(10, 6) DEFAULT 0,
                        decision_id VARCHAR(100),
                        approved_by VARCHAR(100),
                        server_fingerprint VARCHAR(255),
                        safety_json JSONB DEFAULT '{}',
                        usage_source VARCHAR(32) DEFAULT 'provider',
                        estimated BOOLEAN DEFAULT FALSE,
                        started_at TIMESTAMP,
                        completed_at TIMESTAMP,
                        created_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                # Unknown results use 'unknown-' + the complete operation identity.
                # Preserve that identity for existing databases as well as fresh ones.
                await conn.execute("ALTER TABLE tool_call_audit ALTER COLUMN call_id TYPE TEXT")
                await conn.execute("""
                    ALTER TABLE tool_call_audit
                    ADD COLUMN IF NOT EXISTS safety_json JSONB DEFAULT '{}'
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_tool_call_audit_session
                    ON tool_call_audit (session_id)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_tool_call_audit_session_created
                    ON tool_call_audit (session_id, created_at DESC)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_tool_call_audit_tool
                    ON tool_call_audit (tool_name)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_tool_call_audit_status
                    ON tool_call_audit (status)
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS session_budget_state (
                        session_id UUID PRIMARY KEY REFERENCES research_sessions(id) ON DELETE CASCADE,
                        max_total_tokens INTEGER DEFAULT 0,
                        max_cost_usd NUMERIC(10, 6) DEFAULT 0,
                        max_tool_calls INTEGER DEFAULT 0,
                        max_wall_clock_seconds INTEGER DEFAULT 0,
                        max_retries_per_tool INTEGER DEFAULT 0,
                        used_total_tokens INTEGER DEFAULT 0,
                        used_cost_usd NUMERIC(10, 6) DEFAULT 0,
                        used_tool_calls INTEGER DEFAULT 0,
                        elapsed_wall_clock_seconds INTEGER DEFAULT 0,
                        hard_stop_reason VARCHAR(64),
                        estimated_usage_count INTEGER DEFAULT 0,
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS approval_requests (
                        approval_id VARCHAR(64) PRIMARY KEY,
                        session_id UUID REFERENCES research_sessions(id) ON DELETE CASCADE,
                        node_id VARCHAR(64),
                        tool_name VARCHAR(100) NOT NULL,
                        risk_level VARCHAR(20) DEFAULT 'high',
                        reason TEXT,
                        request_payload_json JSONB DEFAULT '{}',
                        status VARCHAR(20) DEFAULT 'pending',
                        requested_at TIMESTAMP DEFAULT NOW(),
                        resolved_at TIMESTAMP,
                        resolved_by VARCHAR(100),
                        comment TEXT
                    )
                """)
                # A2AB-06 approval binding & fencing columns (idempotent additive DDL).
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS task_revision INTEGER DEFAULT 0")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS auth_version INTEGER DEFAULT 1")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS policy_version VARCHAR(64) DEFAULT 'v1'")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS action_digest VARCHAR(64)")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS consumed_at TIMESTAMPTZ")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS fencing_token VARCHAR(64)")
                await conn.execute("ALTER TABLE approval_requests ADD COLUMN IF NOT EXISTS rendered_summary_json JSONB DEFAULT '{}'")
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_approval_requests_session
                    ON approval_requests (session_id)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_approval_requests_session_status
                    ON approval_requests (session_id, status, requested_at DESC)
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS session_runtime_state (
                        session_id UUID PRIMARY KEY REFERENCES research_sessions(id) ON DELETE CASCADE,
                        runtime_status VARCHAR(50) NOT NULL,
                        public_status VARCHAR(20) NOT NULL,
                        current_batch_json JSONB DEFAULT '[]',
                        retryable_failure_count INTEGER DEFAULT 0,
                        terminal_failure_reason TEXT,
                        pending_approval_count INTEGER DEFAULT 0,
                        checkpoint_seq INTEGER DEFAULT 0,
                        last_checkpoint_ref TEXT,
                        last_heartbeat_at TIMESTAMP DEFAULT NOW(),
                        harness_state_version INTEGER DEFAULT 1
                    )
                """)
                await conn.execute("ALTER TABLE session_runtime_state ADD COLUMN IF NOT EXISTS state_snapshot_json JSONB")
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS mcp_server_registry (
                        server_id VARCHAR(100) PRIMARY KEY,
                        transport VARCHAR(50) NOT NULL,
                        endpoint TEXT NOT NULL,
                        trust_status VARCHAR(20) DEFAULT 'untrusted',
                        allowed_tools_json JSONB DEFAULT '[]',
                        read_only_default BOOLEAN DEFAULT TRUE,
                        secret_policy_json JSONB DEFAULT '{}',
                        fingerprint VARCHAR(255) NOT NULL,
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS system_config (
                        config_key VARCHAR(50) PRIMARY KEY,
                        config_data JSONB NOT NULL DEFAULT '{}',
                        description TEXT,
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_system_config_key
                    ON system_config (config_key)
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS skills (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        markdown_content TEXT NOT NULL,
                        metadata_json JSONB NOT NULL DEFAULT '{}',
                        is_deleted BOOLEAN DEFAULT FALSE,
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_skills_updated_at
                    ON skills (updated_at DESC)
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS skill_meta (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        slug VARCHAR(120) NOT NULL UNIQUE,
                        name VARCHAR(120) NOT NULL,
                        description TEXT NOT NULL,
                        current_version INTEGER NOT NULL DEFAULT 1,
                        enabled BOOLEAN DEFAULT TRUE,
                        priority INTEGER DEFAULT 100,
                        tags_json JSONB DEFAULT '[]',
                        keywords_json JSONB DEFAULT '[]',
                        trigger_patterns_json JSONB DEFAULT '[]',
                        allowed_tools_json JSONB DEFAULT '[]',
                        agent_hints_json JSONB DEFAULT '{}',
                        domain VARCHAR(100),
                        tenant_id VARCHAR(100),
                        project_id VARCHAR(100),
                        scope VARCHAR(20) DEFAULT 'global',
                        coarse_terms_json JSONB DEFAULT '[]',
                        metadata_json JSONB DEFAULT '{}',
                        is_deleted BOOLEAN DEFAULT FALSE,
                        created_at TIMESTAMP DEFAULT NOW(),
                        updated_at TIMESTAMP DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_skill_meta_updated_at
                    ON skill_meta (updated_at DESC)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_skill_meta_enabled
                    ON skill_meta (enabled, is_deleted, priority DESC)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_skill_meta_scope
                    ON skill_meta (scope, tenant_id, project_id)
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS skill_content (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        skill_id UUID REFERENCES skill_meta(id) ON DELETE CASCADE,
                        version INTEGER NOT NULL,
                        markdown_content TEXT NOT NULL,
                        body TEXT NOT NULL,
                        overview TEXT DEFAULT '',
                        prompt TEXT DEFAULT '',
                        constraints TEXT DEFAULT '',
                        content_hash VARCHAR(64),
                        created_at TIMESTAMP DEFAULT NOW(),
                        UNIQUE(skill_id, version)
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_skill_content_skill_version
                    ON skill_content (skill_id, version DESC)
                """)

                # Security state is authoritative in PostgreSQL. Redis remains a cache and
                # must never decide whether a credential is valid.
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS auth_principals (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        username VARCHAR(120) NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        session_version INTEGER NOT NULL DEFAULT 1,
                        is_active BOOLEAN NOT NULL DEFAULT TRUE,
                        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMP NOT NULL DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        principal_id UUID NOT NULL REFERENCES auth_principals(id) ON DELETE CASCADE,
                        token_hash CHAR(64) NOT NULL UNIQUE,
                        session_version INTEGER NOT NULL,
                        expires_at TIMESTAMP NOT NULL,
                        revoked_at TIMESTAMP,
                        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                        last_used_at TIMESTAMP NOT NULL DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS auth_api_tokens (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        principal_id UUID NOT NULL REFERENCES auth_principals(id) ON DELETE CASCADE,
                        token_hash CHAR(64) NOT NULL UNIQUE,
                        token_prefix VARCHAR(16) NOT NULL,
                        label VARCHAR(120) NOT NULL,
                        session_version INTEGER NOT NULL,
                        expires_at TIMESTAMP,
                        revoked_at TIMESTAMP,
                        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                        last_used_at TIMESTAMP
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_auth_sessions_valid
                    ON auth_sessions (token_hash, expires_at) WHERE revoked_at IS NULL
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_auth_api_tokens_valid
                    ON auth_api_tokens (token_hash) WHERE revoked_at IS NULL
                """)
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS capability_health_audit (
                        id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                        capability VARCHAR(80) NOT NULL,
                        state VARCHAR(20) NOT NULL,
                        reason_code VARCHAR(120),
                        created_at TIMESTAMP NOT NULL DEFAULT NOW()
                    )
                """)
                # A2AB-10 global/per-tenant kill-switch table
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS security_kill_switches (
                        scope VARCHAR(120) PRIMARY KEY,
                        active BOOLEAN NOT NULL DEFAULT FALSE,
                        reason TEXT,
                        activated_by VARCHAR(120),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
                # A2AB-18 append-only WORM causal audit log with hash chain
                await conn.execute("""
                    CREATE TABLE IF NOT EXISTS security_causal_audit_log (
                        seq BIGSERIAL PRIMARY KEY,
                        chain_id VARCHAR(128) NOT NULL,
                        event_id UUID NOT NULL DEFAULT gen_random_uuid(),
                        span_id VARCHAR(64) NOT NULL,
                        parent_span_id VARCHAR(64),
                        session_id UUID,
                        owner_id UUID,
                        actor_id VARCHAR(120),
                        event_type VARCHAR(80) NOT NULL,
                        payload_json JSONB NOT NULL DEFAULT '{}',
                        prev_hash CHAR(64) NOT NULL,
                        event_hash CHAR(64) NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_causal_audit_chain_seq
                    ON security_causal_audit_log (chain_id, seq ASC)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_causal_audit_session_seq
                    ON security_causal_audit_log (session_id, seq ASC)
                """)
                await conn.execute("""
                    CREATE OR REPLACE FUNCTION prevent_audit_mutation()
                    RETURNS TRIGGER AS $$
                    BEGIN
                        RAISE EXCEPTION 'security_causal_audit_log is append-only (WORM)';
                    END;
                    $$ LANGUAGE plpgsql
                """)
                await conn.execute("""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_trigger WHERE tgname = 'trg_security_causal_audit_worm'
                        ) THEN
                            CREATE TRIGGER trg_security_causal_audit_worm
                            BEFORE UPDATE OR DELETE ON security_causal_audit_log
                            FOR EACH ROW EXECUTE FUNCTION prevent_audit_mutation();
                        END IF;
                    END $$;
                """)

                # Every private resource keeps its original explicit owner.
                for table in ("documents", "document_sources", "research_sessions", "tool_call_audit", "approval_requests", "system_config", "skill_meta"):
                    await conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS owner_id UUID")
                await conn.execute("CREATE INDEX IF NOT EXISTS idx_documents_owner ON documents (owner_id)")
                await conn.execute("CREATE INDEX IF NOT EXISTS idx_document_sources_owner ON document_sources (owner_id)")
                await conn.execute("CREATE INDEX IF NOT EXISTS idx_research_sessions_owner ON research_sessions (owner_id)")
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_research_sessions_owner_activity
                    ON research_sessions (owner_id, COALESCE(completed_at, updated_at, created_at) DESC, id DESC)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_research_sessions_status_updated
                    ON research_sessions (status, updated_at DESC)
                """)
                await conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_research_sessions_execution
                    ON research_sessions (execution_id) WHERE execution_id IS NOT NULL
                """)
                try:
                    await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
                    await conn.execute("""
                        CREATE INDEX IF NOT EXISTS idx_research_sessions_query_trgm
                        ON research_sessions USING gin (user_query gin_trgm_ops)
                    """)
                except (OSError, RuntimeError, asyncpg.PostgresError) as exc:
                    logger.debug("Skipped pg_trgm index on research_sessions.user_query: %s", exc)
                await conn.execute("CREATE INDEX IF NOT EXISTS idx_skill_meta_owner ON skill_meta (owner_id)")
                await conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_skill_meta_owner_active ON skill_meta (owner_id, is_deleted, enabled)"
                )
                await migrate_accounts(conn)
                # Only legacy unowned rows are adopted; registration never claims them.
                for table in ("documents", "document_sources", "research_sessions", "tool_call_audit", "approval_requests", "system_config", "skill_meta"):
                    await conn.execute(f"""UPDATE {table} SET owner_id=(SELECT id FROM auth_principals
                        WHERE role='admin' ORDER BY created_at,id LIMIT 1) WHERE owner_id IS NULL
                        AND EXISTS(SELECT 1 FROM auth_principals WHERE role='admin')""")

                await conn.execute(MATCHING_SCHEMA_SQL)
                await conn.execute(PRESET_SCHEMA_SQL)
                await conn.execute(REPORT_DELIVERY_SCHEMA_SQL)
                await conn.execute(SKILL_VERSIONS_SCHEMA_SQL)
                await conn.execute(RESEARCH_QUALITY_SCHEMA_SQL)
                await conn.execute(EXECUTION_CONTROL_SCHEMA_SQL)
                await conn.execute(RETRIEVAL_SCHEMA_SQL)
                await conn.execute(LIFECYCLE_SCHEMA_SQL)
                await conn.execute(SOURCE_SYNC_SCHEMA_SQL)
                await conn.execute(SOURCE_CDC_SCHEMA_SQL)
                await conn.execute(DOCUMENT_PROCESSING_SCHEMA_SQL)
                await conn.execute(SOURCE_ASSETS_SCHEMA_SQL)
                from app.research_jobs import SCHEMA_SQL as RESEARCH_JOBS_SCHEMA_SQL
                await conn.execute(RESEARCH_JOBS_SCHEMA_SQL)
                from app.db.schema_state import install_product_schema
                await install_product_schema(conn)
                await conn.execute("""
                    DO $$
                    BEGIN
                        IF to_regclass('public.research_events') IS NOT NULL THEN
                            CREATE INDEX IF NOT EXISTS idx_research_events_session_id_desc
                            ON research_events (session_id, id DESC);
                        END IF;
                    END $$;
                """)
                await mark_ready(conn)
            finally:
                try:
                    await conn.execute('SELECT pg_advisory_unlock(1938402,2)')
                except Exception:
                    logger.debug("Advisory unlock after init_db failed (connection may have closed)", exc_info=True)

        _db_pool = pool
        logger.info("Database initialized successfully (pool min=%d max=%d)", resolved_min, resolved_max)
        return pool


async def get_db_pool() -> asyncpg.Pool:
    """Get the database connection pool."""
    if _db_pool is None:
        return await init_db()
    return _db_pool


async def get_text_search_config() -> str:
    """Return the resolved PostgreSQL text search configuration."""
    global _fts_config
    if _fts_config is not None:
        return _fts_config

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        _fts_config = await resolve_text_search_config(conn, log=logger)
    return _fts_config


async def get_redis() -> redis.Redis:
    """Get the Redis client with bounded connection pool and socket timeouts."""
    global _redis_client
    if _redis_client is not None:
        return _redis_client
    async with _get_redis_init_lock():
        if _redis_client is None:
            import redis.asyncio as redis
            settings = get_settings()
            _redis_client = redis.from_url(
                settings.redis.url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=3.0,
                max_connections=50,
                retry_on_timeout=True,
                health_check_interval=30,
            )
    return _redis_client


async def close_db():
    """Close all database, wakeup bus, and Redis connections."""
    global _db_pool, _redis_client, _fts_config, _pgvector_iterative_scan, _wakeup_bus
    if _wakeup_bus is not None:
        await _wakeup_bus.stop()
        _wakeup_bus = None
    if _db_pool:
        await _db_pool.close()
        _db_pool = None
    _fts_config = None
    _pgvector_iterative_scan = None
    if _redis_client:
        await _redis_client.close()
        _redis_client = None


# ==============================================================
# SQLAlchemy-style models (using raw asyncpg for simplicity)
# ==============================================================

class Document:
    """Document model for the knowledge base."""

    @staticmethod
    async def create(
        content: str,
        metadata: dict[str, Any],
        embedding: list[float] | None = None,
        source_id: str | None = None,
        source_name: str | None = None,
        source_type: str = "manual",
        chunk_index: int = 0,
        chunk_count: int = 1,
        owner_id: str | None = None,
    ) -> str:
        """Create a new document and return its ID."""
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO documents (
                    source_id, source_name, source_type,
                    chunk_index, chunk_count,
                    content, metadata, embedding, owner_id
                )
                VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8::vector, $9::uuid)
                RETURNING id
                """,
                source_id,
                source_name,
                source_type,
                chunk_index,
                chunk_count,
                content,
                metadata,
                embedding,
                owner_id,
            )
            return str(row["id"])

    @staticmethod
    async def search_by_vector(
        embedding: list[float],
        owner_id: str,
        top_k: int = 10,
    ) -> list[dict[str, Any]]:
        """Search documents by vector similarity with strict owner pre-filter (A2AB-03)."""
        pool = await get_db_pool()
        use_iterative = await pgvector_supports_iterative_scan()
        sql = """
            WITH scoped AS MATERIALIZED (
                SELECT id, content, metadata, embedding
                FROM documents
                WHERE owner_id = $2::uuid AND embedding IS NOT NULL
            )
            SELECT id, content, metadata,
                   1 - (embedding <=> $1::vector) AS similarity
            FROM scoped
            ORDER BY embedding <=> $1::vector
            LIMIT $3
        """
        async with pool.acquire() as conn:
            if use_iterative:
                async with conn.transaction():
                    try:
                        await conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
                        await conn.execute("SET LOCAL hnsw.max_scan_tuples = 20000")
                    except asyncpg.PostgresError:
                        pass
                    rows = await conn.fetch(sql, embedding, owner_id, top_k)
            else:
                rows = await conn.fetch(sql, embedding, owner_id, top_k)
            return [dict(r) for r in rows]

    @staticmethod
    async def count(owner_id: str) -> int:
        """Count total documents."""
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT COUNT(*) FROM documents WHERE owner_id = $1::uuid", owner_id)
            return int(row["count"])


class DocumentSource:
    """Document source model."""

    @staticmethod
    async def create(
        *,
        name: str,
        group_name: str,
        source_type: str = "manual",
        file_name: str | None = None,
        file_ext: str | None = None,
        original_text: str | None = None,
        chunk_size: int = 400,
        chunk_overlap: int = 80,
        metadata: dict[str, Any] | None = None,
        owner_id: str | None = None,
    ) -> str:
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO document_sources (
                    name, group_name, source_type, file_name, file_ext,
                    original_text, chunk_size, chunk_overlap, metadata, owner_id
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::uuid)
                RETURNING id
                """,
                name,
                group_name,
                source_type,
                file_name,
                file_ext,
                original_text,
                chunk_size,
                chunk_overlap,
                metadata or {},
                owner_id,
            )
            return str(row["id"])
