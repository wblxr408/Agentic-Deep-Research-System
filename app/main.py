"""
FastAPI application entry point.

Initializes the app, middleware, routes, and startup/shutdown handlers.
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import (
    auth_router,
    channels_router,
    backup_router,
    config_router,
    documents_router,
    health_router,
    research_router,
    skills_router,
    workspaces_router,
    personal_connections_router,
    source_sync_router,
    source_sync_events_router,
    source_cdc_router,
)
from app.api.config import load_runtime_llm_config_from_db
from app.api.admin import router as admin_router
from app.api.mcp_hub import router as mcp_hub_router
from app.api.research_product import router as research_product_router
from app.config import get_settings
from app.db.connection import close_db, init_db
from app.security.middleware import LayoutUploadLimitMiddleware,SecurityHeadersMiddleware,StreamingGZipMiddleware
from app.disclosure import install_log_redaction,structured_log_projection
from app.skills import get_skill_registry

# ==============================================================
# Structured Logging Setup
# ==============================================================

def setup_logging():
    """Configure structured logging with structlog."""
    install_log_redaction()
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structured_log_projection,
            structlog.processors.JSONRenderer()
                if sys.stderr.isatty() is False
                else structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )


setup_logging()
logger = structlog.get_logger(__name__)

# ==============================================================
# Lifespan Management
# ==============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan: startup and shutdown handlers."""
    settings = get_settings()
    logger.info("Starting DeepIntel API", version="1.3.0")
    try:
        settings.validate_startup_security()
        if settings.security.environment == "production":
            if "postgres:postgres@" in (settings.database.url or "").lower():
                raise ValueError("DATABASE_URL must not use default postgres:postgres credentials in production")
    except ValueError as exc:
        logger.error("Production security configuration rejected", error=str(exc))
        raise RuntimeError("invalid production security configuration") from exc

    # Startup
    try:
        import os
        await init_db(prepared_schema=os.environ.get('DATABASE_SCHEMA_PREPARED','false').lower() in {'true','1','yes'})
        await load_runtime_llm_config_from_db()
        await get_skill_registry().load()
        logger.info("Database initialized")
    except Exception as e:
        logger.error("Database initialization failed", error=str(e))
        raise

    from app.layout_operations import LayoutDispatcher
    layout_dispatcher=LayoutDispatcher()
    layout_dispatcher.start()
    from app.source_sync import SourceSyncDispatcher
    source_sync_dispatcher=SourceSyncDispatcher()
    source_sync_dispatcher.start()
    from app.source_cdc import CdcDispatcher
    cdc_dispatcher=CdcDispatcher()
    await cdc_dispatcher.start()
    from app.research_jobs import ResearchDispatcher
    research_dispatcher=ResearchDispatcher()
    import os
    import asyncio
    from app.research_product import run_research_schedules
    schedule_task = None
    if os.environ.get('RESEARCH_DISPATCHER_ENABLED','true').lower() in {'true','1','yes'}:
        research_dispatcher.start()
        schedule_task = asyncio.create_task(run_research_schedules(), name="research-schedules")
    try:
        yield
    finally:
        # Stop child processes before releasing their database pool. A later
        # process can reclaim unfinished leases within the original deadline.
        logger.info("Shutting down DeepIntel API")
        if schedule_task:
            schedule_task.cancel()
            await asyncio.gather(schedule_task, return_exceptions=True)
        await research_dispatcher.stop()
        await cdc_dispatcher.stop()
        await source_sync_dispatcher.stop()
        await layout_dispatcher.stop()
        try:
            from app.llm_client import aclose_llm_http_pools

            await aclose_llm_http_pools()
        except Exception as exc:
            logger.warning("Failed to close pooled LLM HTTP clients cleanly", error=type(exc).__name__)
        await close_db()


# ==============================================================
# App Factory
# ==============================================================

def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()

    is_production = settings.security.environment == "production"

    app = FastAPI(
        title="Agentic Deep Research System",
        description=(
            "An autonomous AI research platform powered by LangGraph. "
            "Supports multi-agent workflows, browser automation, RAG, "
            "and citation-grounded report generation."
        ),
        version="1.3.0",
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None if is_production else "/redoc",
        openapi_url=None if is_production else "/openapi.json",
    )

    # Starlette wraps middlewares LIFO: register inner-to-outer so incoming requests hit
    # TrustedHost -> CORS (handles OPTIONS preflights) -> SecurityHeaders -> GZip -> LayoutUploadLimit -> Router.
    app.add_middleware(LayoutUploadLimitMiddleware)
    app.add_middleware(StreamingGZipMiddleware, minimum_size=1000)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.api.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-CSRF-Token",
            "If-Match",
            "Last-Event-ID",
            "X-Request-Id",
            "X-Share-Passcode",
        ],
    )
    trusted_hosts = [h.strip() for h in (settings.api.trusted_hosts or []) if h and h.strip()]
    if trusted_hosts and "*" not in trusted_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=trusted_hosts)

    # Register routes
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(channels_router)
    app.include_router(backup_router)
    app.include_router(mcp_hub_router)
    app.include_router(research_product_router)
    app.include_router(research_router)
    app.include_router(config_router)
    app.include_router(documents_router)
    app.include_router(skills_router)
    app.include_router(workspaces_router)
    app.include_router(personal_connections_router)
    app.include_router(source_sync_router)
    app.include_router(source_sync_events_router)
    app.include_router(source_cdc_router)

    # Root endpoint
    @app.get("/")
    async def root():
        payload = {
            "name": "Agentic Deep Research System",
            "version": "1.3.0",
            "health": "/api/v1/health",
            "ready": "/api/v1/ready",
        }
        if not is_production:
            payload["docs"] = "/docs"
        return payload

    return app


# Create app instance
app = create_app()


# ==============================================================
# Development Server Entry Point
# ==============================================================

if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.api.host,
        port=settings.api.port,
        reload=settings.api.reload,
        log_level=settings.api.log_level.lower(),
    )
