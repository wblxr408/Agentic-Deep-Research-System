"""One deployment generation; normal API restarts do not repeat live DDL."""
VERSION='adrs-rel-20261226-v2'


async def install_product_schema(conn):
    """Shared by API bootstrap and the offline upgrade after base table creation."""
    from app.research_product import PRODUCT_SCHEMA_SQL as RESEARCH_PRODUCT_SCHEMA_SQL
    from app.mcp_drawing_hub import MCP_HUB_SCHEMA_SQL as MCP_DRAWING_SCHEMA_SQL

    await conn.execute("""
        ALTER TABLE research_sessions ADD COLUMN IF NOT EXISTS review_status JSONB DEFAULT '{}'::jsonb;
        ALTER TABLE research_episodic_memory
            ADD COLUMN IF NOT EXISTS trust_tier TEXT NOT NULL DEFAULT 'quarantined',
            ADD COLUMN IF NOT EXISTS provenance JSONB NOT NULL DEFAULT '{}'::jsonb,
            ADD COLUMN IF NOT EXISTS validation_status TEXT NOT NULL DEFAULT 'pending';
    """)
    await conn.execute(RESEARCH_PRODUCT_SCHEMA_SQL)
    await conn.execute(MCP_DRAWING_SCHEMA_SQL)


async def prepare_metadata(conn):
    await conn.execute('''CREATE TABLE IF NOT EXISTS app_schema_generation (
        singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK(singleton),version TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())''')

async def mark_ready(conn):
    await prepare_metadata(conn)
    await conn.execute('''INSERT INTO app_schema_generation(singleton,version) VALUES(TRUE,$1)
        ON CONFLICT(singleton) DO UPDATE SET version=EXCLUDED.version,updated_at=NOW()''',VERSION)

async def require_idle_upgrade(conn):
    if await conn.fetchval("SELECT to_regclass('research_execution_jobs')"):
        active=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM research_execution_jobs WHERE status='running' AND lease_until>NOW())")
        if active:raise RuntimeError('schema_upgrade_requires_idle_research')
    if await conn.fetchval("SELECT to_regclass('research_sessions')"):
        active=await conn.fetchval("SELECT EXISTS(SELECT 1 FROM research_sessions WHERE status='running' AND updated_at>NOW()-INTERVAL '120 seconds')")
        if active:raise RuntimeError('schema_upgrade_requires_idle_research')
