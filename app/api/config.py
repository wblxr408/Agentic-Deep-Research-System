"""
LLM Configuration API - Frontend configurable LLM settings.

Allows runtime configuration of LLM provider, model, API key, etc.
Configuration is stored in database and overrides environment variables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Literal
from urllib.parse import urlsplit

import asyncpg
import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.config import get_settings, ProviderName
from app.core.time import utc_now_naive
from app.db.connection import get_db_pool
from app.db.json import dumps_json
from app.endpoint_resolver import DEFAULT_BASE_URLS, resolve_endpoint
from app.security.auth import Principal, require_principal
from app.security.crypto import decrypt_secret, encrypt_secret
from app.security.egress import (
    EgressSecurityError,
    allowed_local_llm_hosts,
    create_pinned_async_client,
    origin_key,
    validate_llm_endpoint_url,
)
from app.jev_decisions import JevDecisionConfig,public_config,stored_config,loaded_config
from app.model_scope import get_scoped_config, set_scoped_config

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/config", tags=["config"], dependencies=[Depends(require_principal)])
principal_dependency = Depends(require_principal)


# ==============================================================
# Request/Response Models
# ==============================================================

class LLMConfigRequest(BaseModel):
    """Request body for updating LLM configuration."""
    provider: Literal["qwen", "deepseek", "openai", "ollama", "anthropic", "agnes"] = Field(
        ...,
        description="LLM provider: qwen, deepseek, or openai"
    )
    model: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Model name, e.g., qwen-plus, deepseek-chat, gpt-4o"
    )
    api_key: str = Field(
        default="",
        description="API key for the provider (leave blank to reuse the owner's saved key for this provider)"
    )
    api_base: str | None = Field(
        default=None,
        description="Custom API base URL (optional, for proxies/ollama)"
    )
    temperature: float = Field(
        default=0.7,
        ge=0.0,
        le=2.0,
        description="Generation temperature"
    )
    max_tokens: int = Field(
        default=8192,
        ge=256,
        le=32768,
        description="Max tokens for generation"
    )
    # Fallback settings
    fallback_provider: Literal["qwen", "deepseek", "openai", "ollama", "anthropic", "agnes"] | None = Field(
        default=None,
        description="Fallback provider when primary fails"
    )
    fallback_model: str | None = Field(
        default=None,
        description="Fallback model name"
    )
    fallback_api_key: str | None = Field(
        default=None,
        description="Fallback API key"
    )
    routing: dict = Field(default_factory=dict)
    decision: JevDecisionConfig | None = None

    @field_validator('routing')
    @classmethod
    def validate_routing(cls,value):
        from app.model_routing import RoutingPolicy,policy_data
        return policy_data(RoutingPolicy.model_validate(value))


class LLMConfigResponse(BaseModel):
    """Response for LLM configuration."""
    provider: str
    model: str
    api_key_masked: str  # Masked for security
    api_base: str | None
    temperature: float
    max_tokens: int
    fallback_provider: str | None
    fallback_model: str | None
    has_fallback_api_key: bool
    updated_at: str | None
    routing: dict = Field(default_factory=dict)
    decision: dict = Field(default_factory=dict)


class LLMConfigStatus(BaseModel):
    """Status response for LLM configuration."""
    is_configured: bool
    provider: str | None
    model: str | None
    has_api_key: bool
    last_updated: str | None


class LLMTestRequest(BaseModel):
    """Request body for testing LLM endpoint reachability and auth."""
    provider: Literal["qwen", "deepseek", "openai", "ollama", "anthropic", "agnes"]
    model: str = Field(..., min_length=1, max_length=100)
    api_key: str = Field(default="")
    api_base: str | None = Field(default=None)


class LLMTestResponse(BaseModel):
    """Bounded connectivity test result (never echoes secrets or upstream HTML)."""
    ok: bool
    latency_ms: int
    status_code: int | None = None
    category: str
    message: str


# ==============================================================
# Helper Functions
# ==============================================================

def mask_api_key(api_key: str) -> str:
    """Mask API key for display, showing only first 8 and last 4 chars."""
    if len(api_key) <= 12:
        return "*" * len(api_key)
    return f"{api_key[:8]}...{api_key[-4:]}"


def _llm_config_key(owner_id: str) -> str:
    """Keep configuration keys unique while preserving owner isolation."""
    return f"llm:{owner_id}"


async def get_llm_config_from_db(owner_id: str) -> dict[str, Any] | None:
    """Get LLM configuration from database."""
    try:
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT config_data, updated_at
                FROM system_config
                WHERE owner_id = $1::uuid
                  AND config_key IN ($2, 'llm')
                ORDER BY CASE WHEN config_key = $2 THEN 0 ELSE 1 END
                LIMIT 1
                """,
                owner_id,
                _llm_config_key(owner_id),
            )
            if row:
                raw = row['config_data'] or {}
                data = json.loads(raw) if isinstance(raw, str) else dict(raw)
                data["api_key"] = decrypt_secret(data.get("api_key"))
                data["fallback_api_key"] = decrypt_secret(data.get("fallback_api_key"))
                data['decision'] = loaded_config(data.get('decision'))
                return {
                    "data": data,
                    "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
                }
    except (OSError, RuntimeError, ValueError, asyncpg.PostgresError) as exc:
        logger.warning("Failed to get personal LLM config: %s", type(exc).__name__)
        raise HTTPException(503, 'model_configuration_unavailable') from None
    return None


async def save_llm_config_to_db(config: LLMConfigRequest, owner_id: str) -> None:
    """Save LLM configuration to database."""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO system_config (config_key, config_data, owner_id, updated_at)
            VALUES ($1, $2::jsonb, $3::uuid, $4)
            ON CONFLICT (config_key) DO UPDATE SET
                config_data = $2::jsonb,
                owner_id = $3::uuid,
                updated_at = $4
            """,
            _llm_config_key(owner_id),
            dumps_json({
                **config.model_dump(),
                "api_key": encrypt_secret(config.api_key),
                "fallback_api_key": encrypt_secret(config.fallback_api_key or ""),
                'decision': stored_config(config.decision),
            }),
            owner_id,
            utc_now_naive(),
        )


# ==============================================================
# Request/owned-execution configuration (never shared between users)
# ==============================================================

def get_runtime_llm_config() -> LLMConfigRequest | None:
    return get_scoped_config()


def set_runtime_llm_config(config: LLMConfigRequest) -> None:
    set_scoped_config(config)


async def load_runtime_llm_config_from_db() -> None:
    """Compatibility startup hook: no owner's credentials enter a global cache."""
    return None


# ==============================================================
# API Endpoints
# ==============================================================

@router.get("/llm", response_model=LLMConfigResponse)
async def get_llm_config(principal: Principal = principal_dependency):
    """
    Get current LLM configuration.

    Returns masked API key for security.
    Priority: Runtime config > DB config > Environment variables
    """
    # Check runtime config first
    if get_runtime_llm_config():
        config = get_runtime_llm_config()
        return LLMConfigResponse(
            provider=config.provider,
            model=config.model,
            api_key_masked=mask_api_key(config.api_key),
            api_base=config.api_base,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            fallback_provider=config.fallback_provider,
            fallback_model=config.fallback_model,
            has_fallback_api_key=bool(config.fallback_api_key),
            updated_at=None,
            routing=config.routing,
            decision=public_config(config.decision),
        )

    # Check DB config
    db_config = await get_llm_config_from_db(principal.id)
    if db_config:
        data = db_config["data"]
        return LLMConfigResponse(
            provider=data.get("provider", "qwen"),
            model=data.get("model", "qwen-plus"),
            api_key_masked=mask_api_key(data.get("api_key", "")),
            api_base=data.get("api_base"),
            temperature=data.get("temperature", 0.7),
            max_tokens=data.get("max_tokens", 8192),
            fallback_provider=data.get("fallback_provider"),
            fallback_model=data.get("fallback_model"),
            has_fallback_api_key=bool(data.get("fallback_api_key")),
            updated_at=db_config.get("updated_at"),
            routing=data.get('routing') or {},
            decision=public_config(data.get('decision')),
        )

    # Deployment credentials belong to administrators, not new registrants.
    if principal.role != 'admin':
        return LLMConfigResponse(provider='qwen', model='qwen-plus', api_key_masked='', api_base=None,
            temperature=0.7, max_tokens=8192, fallback_provider=None, fallback_model=None,
            has_fallback_api_key=False, updated_at=None, routing={})
    # Administrator fallback to environment variables
    settings = get_settings()
    return LLMConfigResponse(
        provider=settings.llm.provider,
        model=settings.llm.model,
        api_key_masked=mask_api_key(settings.llm.api_key) if settings.llm.api_key else "",
        api_base=settings.llm.api_base,
        temperature=settings.llm.temperature,
        max_tokens=settings.llm.max_tokens,
        fallback_provider=settings.llm.fallback_provider,
        fallback_model=settings.llm.fallback_model,
        has_fallback_api_key=bool(settings.llm.fallback_api_key),
        updated_at=None,
        routing=settings.llm.routing,
    )


async def _resolve_owner_saved_key_and_origin(
    principal: Principal,
    provider: str,
) -> tuple[str, tuple[str, str, int] | None]:
    """Resolve an owner's saved API key AND its bound canonical origin (SEC-01 / A2AB-07/09)."""
    default_origin = origin_key(DEFAULT_BASE_URLS.get(provider))
    db_config = await get_llm_config_from_db(principal.id)
    if db_config:
        data = db_config["data"]
        if data.get("provider") == provider and data.get("api_key"):
            saved_origin = origin_key(data.get("api_base")) or default_origin
            return str(data["api_key"]), saved_origin
    key = _profile_key(principal.id, provider)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        record = await conn.fetchval(
            "SELECT config_data FROM system_config WHERE config_key=$1 AND owner_id=$2::uuid",
            key,
            principal.id,
        )
    if record is not None:
        data = json.loads(record) if isinstance(record, str) else dict(record)
        saved = decrypt_secret(data.get("api_key"))
        if saved:
            saved_origin = origin_key(data.get("api_base")) or default_origin
            return saved, saved_origin
    if principal.role == "admin":
        settings = get_settings()
        if settings.llm.provider == provider and settings.llm.api_key:
            env_origin = origin_key(settings.llm.api_base) or default_origin
            return settings.llm.api_key, env_origin
    return "", None


async def _resolve_owner_saved_key(principal: Principal, provider: str) -> str:
    """Resolve an owner's existing saved API key for the same provider (A2AB-03)."""
    saved, _ = await _resolve_owner_saved_key_and_origin(principal, provider)
    return saved


def _validate_configured_api_base(api_base: str | None, provider: str) -> str | None:
    """Synchronously validate a stored/requested api_base against SSRF rules before persisting."""
    if not api_base:
        return None
    cleaned = api_base.strip().rstrip("/")
    if not cleaned:
        return None
    try:
        validate_llm_endpoint_url(
            cleaned,
            resolve=False,
            allow_local_override=(provider == "ollama"),
        )
    except EgressSecurityError as exc:
        raise HTTPException(400, exc.code) from None
    return cleaned


async def _resolve_owner_fallback_key(principal: Principal, fallback_provider: str | None) -> str | None:
    if not fallback_provider:
        return None
    db_config = await get_llm_config_from_db(principal.id)
    if db_config:
        data = db_config["data"]
        if data.get("fallback_provider") == fallback_provider and data.get("fallback_api_key"):
            return str(data["fallback_api_key"])
    reused, saved_origin = await _resolve_owner_saved_key_and_origin(principal, fallback_provider)
    default_origin = origin_key(DEFAULT_BASE_URLS.get(fallback_provider))
    if reused and saved_origin == default_origin:
        return reused
    return None


async def _resolve_config_keys(config: LLMConfigRequest, principal: Principal) -> LLMConfigRequest:
    validated_base = _validate_configured_api_base(config.api_base, config.provider)
    requested_origin = origin_key(validated_base or DEFAULT_BASE_URLS.get(config.provider))
    effective_key = (config.api_key or "").strip()
    if not effective_key:
        saved_key, saved_origin = await _resolve_owner_saved_key_and_origin(principal, config.provider)
        if saved_key:
            if saved_origin != requested_origin:
                raise HTTPException(422, "api_key_required_when_api_base_changes")
            effective_key = saved_key
    if not effective_key and config.provider != "ollama":
        raise HTTPException(422, "api_key_required")
    effective_fallback = (config.fallback_api_key or "").strip() or None
    if config.fallback_provider and not effective_fallback:
        effective_fallback = await _resolve_owner_fallback_key(principal, config.fallback_provider)
    decision = config.decision
    if decision is not None and decision.api_base:
        _validate_configured_api_base(decision.api_base, decision.provider)
    if 'decision' not in config.model_fields_set or decision is not None and not decision.api_key.strip():
        saved = await get_llm_config_from_db(principal.id)
        previous = ((saved or {}).get('data') or {}).get('decision')
        if 'decision' not in config.model_fields_set:
            decision = JevDecisionConfig.model_validate(previous) if previous else None
        elif decision is not None and previous:
            prev_origin = origin_key(previous.get('api_base') or DEFAULT_BASE_URLS.get(previous.get('provider', '')))
            next_origin = origin_key(decision.api_base or DEFAULT_BASE_URLS.get(decision.provider))
            if prev_origin != next_origin:
                raise HTTPException(422, "api_key_required_when_api_base_changes")
            decision = decision.model_copy(update={'api_key': previous.get('api_key') or ''})
    if decision is not None and decision.enabled and not decision.api_key.strip():
        raise HTTPException(422, 'decision_api_key_required')
    return config.model_copy(
        update={
            "api_base": validated_base,
            "api_key": effective_key,
            "fallback_api_key": effective_fallback if config.fallback_provider else None,
            'decision': decision,
        }
    )


async def _validate_llm_test_url(base_url: str, provider: str) -> str:
    """Validate outbound LLM probe destination against SSRF / multicast / private targets (A2AB-07 v2.0)."""
    try:
        await asyncio.to_thread(
            validate_llm_endpoint_url,
            base_url,
            resolve=True,
            allow_local_override=(provider == "ollama"),
        )
    except EgressSecurityError as exc:
        raise HTTPException(400, exc.code) from None
    return base_url.rstrip("/")


@router.post("/llm", response_model=LLMConfigResponse)
async def update_llm_config(config: LLMConfigRequest, principal: Principal = principal_dependency):
    """
    Update LLM configuration.

    Configuration is saved to database and set as runtime config.
    This affects only this owner's subsequent research executions.
    """
    resolved = await _resolve_config_keys(config, principal)
    logger.info(f"Updating LLM config: provider={resolved.provider}, model={resolved.model}")

    # Validate provider-specific model names
    provider_models = {
        "qwen": ["qwen-plus", "qwen-turbo", "qwen-max", "qwen-long", "qwen2.5-72b-instruct"],
        "deepseek": ["deepseek-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-coder", "deepseek-reasoner"],
        "openai": ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo", "gpt-3.5-turbo", "o1", "o1-mini"],
    }

    if resolved.provider in provider_models:
        valid_models = provider_models[resolved.provider]
        if resolved.model not in valid_models:
            logger.warning(
                f"Model '{resolved.model}' may not be valid for provider '{resolved.provider}'. "
                f"Valid models: {valid_models}"
            )

    # Save to database
    await save_llm_config_to_db(resolved, principal.id)

    # Set runtime config
    set_runtime_llm_config(resolved)

    return LLMConfigResponse(
        provider=resolved.provider,
        model=resolved.model,
        api_key_masked=mask_api_key(resolved.api_key),
        api_base=resolved.api_base,
        temperature=resolved.temperature,
        max_tokens=resolved.max_tokens,
        fallback_provider=resolved.fallback_provider,
        fallback_model=resolved.fallback_model,
        has_fallback_api_key=bool(resolved.fallback_api_key),
        updated_at=utc_now_naive().isoformat(),
        routing=resolved.routing,
        decision=public_config(resolved.decision),
    )


def _profile_key(owner_id: str, provider: str) -> str:
    from app.endpoint_resolver import DEFAULT_BASE_URLS
    if provider not in DEFAULT_BASE_URLS:
        raise HTTPException(400, 'unsupported_model_profile')
    return f'mp:{owner_id}:{provider}'


@router.get('/llm/profiles')
async def saved_model_profiles(principal: Principal = principal_dependency):
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        records = await conn.fetch('''SELECT config_data, updated_at FROM system_config
            WHERE owner_id=$1::uuid AND config_key LIKE $2 ORDER BY updated_at DESC''',
            principal.id, f'mp:{principal.id}:%')
    result = []
    for row in records:
        data = row['config_data']
        data = json.loads(data) if isinstance(data, str) else dict(data)
        result.append({'provider': data['provider'], 'model': data['model'], 'api_base': data.get('api_base'),
            'has_api_key': bool(data.get('api_key')), 'updated_at': row['updated_at'].isoformat()})
    return {'profiles': result}


@router.post('/llm/profiles/{provider}')
async def save_model_profile(provider: ProviderName, config: LLMConfigRequest, principal: Principal = principal_dependency):
    key = _profile_key(principal.id, provider)
    if config.provider != provider:
        raise HTTPException(400, 'model_profile_provider_mismatch')
    resolved = await _resolve_config_keys(config, principal)
    pool = await get_db_pool()
    data = {**resolved.model_dump(), 'api_key': encrypt_secret(resolved.api_key),
            'fallback_api_key': encrypt_secret(resolved.fallback_api_key or ''),
            'decision':stored_config(resolved.decision)}
    async with pool.acquire() as conn:
        updated = await conn.fetchval('''INSERT INTO system_config(config_key, config_data, owner_id, updated_at)
            VALUES($1,$2::jsonb,$3::uuid,$4) ON CONFLICT(config_key) DO UPDATE
            SET config_data=EXCLUDED.config_data, updated_at=EXCLUDED.updated_at
            WHERE system_config.owner_id=EXCLUDED.owner_id RETURNING updated_at''',
            key, dumps_json(data), principal.id, utc_now_naive())
    if updated is None:
        raise HTTPException(409, 'model_profile_owner_conflict')
    return {'provider': provider, 'model': resolved.model, 'api_base': resolved.api_base,
            'has_api_key': bool(resolved.api_key), 'updated_at': updated.isoformat()}


@router.post('/llm/profiles/{provider}/activate', response_model=LLMConfigResponse)
async def activate_model_profile(provider: ProviderName, principal: Principal = principal_dependency):
    key = _profile_key(principal.id, provider)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        record = await conn.fetchval('SELECT config_data FROM system_config WHERE config_key=$1 AND owner_id=$2::uuid',
                                    key, principal.id)
    if record is None:
        raise HTTPException(404, 'model_profile_not_found')
    data = json.loads(record) if isinstance(record, str) else dict(record)
    data['api_key'] = decrypt_secret(data.get('api_key'))
    data['fallback_api_key'] = decrypt_secret(data.get('fallback_api_key'))
    data['decision'] = loaded_config(data.get('decision'))
    return await update_llm_config(LLMConfigRequest.model_validate(data), principal)


@router.post("/llm/test", response_model=LLMTestResponse)
async def test_llm_connection(payload: LLMTestRequest, principal: Principal = principal_dependency):
    """
    Bounded connectivity & authentication test for the owner's selected LLM endpoint.
    Enforces origin-bound key reuse (SEC-01 / A2AB-09) and IP-pinned outbound SSRF checks (A2AB-07 v2.0).
    """
    validated_base = _validate_configured_api_base(payload.api_base, payload.provider)
    requested_origin = origin_key(validated_base or DEFAULT_BASE_URLS.get(payload.provider))
    effective_key = (payload.api_key or "").strip()
    if not effective_key:
        saved_key, saved_origin = await _resolve_owner_saved_key_and_origin(principal, payload.provider)
        if saved_key:
            if saved_origin != requested_origin:
                raise HTTPException(422, "api_key_required_when_api_base_changes")
            effective_key = saved_key
    if not effective_key and payload.provider != "ollama":
        return LLMTestResponse(
            ok=False,
            latency_ms=0,
            status_code=422,
            category="api_key_required",
            message="请先输入 API Key 或使用已保存同服务商密钥的方案",
        )
    try:
        endpoint = resolve_endpoint(payload.provider, effective_key, validated_base)
    except (ValueError, EgressSecurityError) as exc:
        detail = exc.code if isinstance(exc, EgressSecurityError) else "unsupported_llm_provider"
        raise HTTPException(400, detail) from None
    base_url = await _validate_llm_test_url(endpoint.base_url, payload.provider)
    local_hosts = allowed_local_llm_hosts()
    if payload.provider == "ollama":
        local_hosts = local_hosts | {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
    parsed_host = (urlsplit(base_url).hostname or "").lower()
    is_local_allowed = parsed_host in local_hosts
    started = time.perf_counter()
    timeout = httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0)
    try:
        async with create_pinned_async_client(
            timeout=timeout,
            require_https=not is_local_allowed,
            allow_local_hosts=local_hosts,
            follow_redirects=False,
        ) as client:
            if endpoint.openai_compatible:
                probe_url = f"{base_url}/models"
                resp = await client.get(probe_url, headers=endpoint.headers)
                if resp.status_code in (404, 405):
                    resp = await client.post(
                        f"{base_url}/chat/completions",
                        headers={**endpoint.headers, "Content-Type": "application/json"},
                        json={
                            "model": payload.model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 1,
                        },
                    )
            else:
                v1_base = base_url if base_url.endswith("/v1") else f"{base_url}/v1"
                resp = await client.get(f"{v1_base}/models", headers=endpoint.headers)
                if resp.status_code in (404, 405):
                    resp = await client.post(
                        f"{v1_base}/messages",
                        headers={**endpoint.headers, "Content-Type": "application/json"},
                        json={
                            "model": payload.model,
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 1,
                        },
                    )
    except EgressSecurityError as exc:
        raise HTTPException(400, exc.code) from None
    except httpx.TimeoutException:
        elapsed = int((time.perf_counter() - started) * 1000)
        return LLMTestResponse(
            ok=False,
            latency_ms=elapsed,
            status_code=None,
            category="timeout",
            message="连接超时，请检查网络或 API Base 地址",
        )
    except httpx.RequestError:
        elapsed = int((time.perf_counter() - started) * 1000)
        return LLMTestResponse(
            ok=False,
            latency_ms=elapsed,
            status_code=None,
            category="network_error",
            message="无法连接模型服务，请确认地址与证书可用",
        )

    elapsed = int((time.perf_counter() - started) * 1000)
    code = resp.status_code
    if 200 <= code < 300:
        return LLMTestResponse(
            ok=True,
            latency_ms=elapsed,
            status_code=code,
            category="ok",
            message="连接成功，接口鉴权正常",
        )
    if code in (301, 302, 303, 307, 308):
        return LLMTestResponse(
            ok=False,
            latency_ms=elapsed,
            status_code=code,
            category="redirect_blocked",
            message="目标地址返回跳转，已按安全策略拦截，请填写最终 API 地址",
        )
    if code in (401, 403):
        return LLMTestResponse(
            ok=False,
            latency_ms=elapsed,
            status_code=code,
            category="auth_failed",
            message="鉴权失败，请检查 API Key 是否有效或有对应模型权限",
        )
    if code == 429:
        return LLMTestResponse(
            ok=False,
            latency_ms=elapsed,
            status_code=code,
            category="rate_limited",
            message="接口触发限流或额度不足，请稍后重试",
        )
    if code == 400:
        return LLMTestResponse(
            ok=False,
            latency_ms=elapsed,
            status_code=code,
            category="bad_request",
            message="接口拒绝请求，请检查模型名称与服务商是否匹配",
        )
    return LLMTestResponse(
        ok=False,
        latency_ms=elapsed,
        status_code=code,
        category="upstream_error",
        message=f"上游接口返回状态码 {code}",
    )


@router.get("/llm/status", response_model=LLMConfigStatus)
async def get_llm_status(principal: Principal = principal_dependency):
    """
    Get LLM configuration status.

    Returns whether LLM is configured and has valid API key.
    """
    # Check if we have a valid config
    has_config = False
    provider = None
    model = None
    has_key = False
    last_updated = None

    if get_runtime_llm_config():
        config = get_runtime_llm_config()
        has_config = True
        provider = config.provider
        model = config.model
        has_key = bool(config.api_key)
    else:
        db_config = await get_llm_config_from_db(principal.id)
        if db_config:
            has_config = True
            data = db_config["data"]
            provider = data.get("provider")
            model = data.get("model")
            has_key = bool(data.get("api_key"))
            last_updated = db_config.get("updated_at")
        elif principal.role == 'admin':
            settings = get_settings()
            has_config = bool(settings.llm.api_key)
            provider = settings.llm.provider
            model = settings.llm.model
            has_key = bool(settings.llm.api_key)

    return LLMConfigStatus(
        is_configured=has_config and (has_key or provider == "ollama"),
        provider=provider,
        model=model,
        has_api_key=has_key,
        last_updated=last_updated,
    )


@router.get("/llm/providers")
async def get_available_providers():
    """
    Get available LLM providers and their models.

    Returns a list of supported providers and their recommended models.
    """
    return {
        "providers": [
            {
                "id": "agnes",
                "name": "Agnes",
                "description": "文本与代码任务，中国站接口",
                "models": [
                    {"id": "agnes-3.0-flash", "name": "Agnes 3.0 Flash", "description": "文本、代码与工具调用"},
                    {"id": "agnes-2.5-flash", "name": "Agnes 2.5 Flash", "description": "通用文本与代码任务"},
                    {"id": "agnes-2.5-pro", "name": "Agnes 2.5 Pro", "description": "复杂分析与推理"},
                    {"id": "agnes-3.0-pro", "name": "Agnes 3.0 Pro", "description": "旗舰推理，支持百万 token 上下文"},
                ],
                "api_base_default": "https://api.agnes-ai.cn/v1",
                "recommended": False,
            },
            {
                "id": "qwen",
                "name": "通义千问 (Qwen)",
                "description": "阿里云大模型，中文能力强，工具调用优秀",
                "models": [
                    {"id": "qwen-plus", "name": "Qwen Plus", "description": "推荐，性价比高"},
                    {"id": "qwen-turbo", "name": "Qwen Turbo", "description": "速度快，成本低"},
                    {"id": "qwen-max", "name": "Qwen Max", "description": "最强能力"},
                    {"id": "qwen-long", "name": "Qwen Long", "description": "超长上下文"},
                ],
                "api_base_default": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "recommended": True,
            },
            {
                "id": "deepseek",
                "name": "DeepSeek",
                "description": "DeepSeek API",
                "models": [
                    {"id": "deepseek-flash", "name": "DeepSeek Flash", "description": "通用研究与结构化分析"},
                    {"id": "deepseek-v4-pro", "name": "DeepSeek Pro", "description": "复杂研究分析"},
                    {"id": "deepseek-chat", "name": "DeepSeek Chat", "description": "通用对话模型"},
                    {"id": "deepseek-coder", "name": "DeepSeek Coder", "description": "代码专用"},
                    {"id": "deepseek-reasoner", "name": "DeepSeek Reasoner", "description": "深度推理"},
                ],
                "api_base_default": "https://api.deepseek.com/v1",
                "recommended": True,
            },
            {
                "id": "openai",
                "name": "OpenAI",
                "description": "GPT 系列，国际领先",
                "models": [
                    {"id": "gpt-4o", "name": "GPT-4o", "description": "最新旗舰"},
                    {"id": "gpt-4o-mini", "name": "GPT-4o Mini", "description": "轻量快速"},
                    {"id": "gpt-4-turbo", "name": "GPT-4 Turbo", "description": "经典强力"},
                    {"id": "o1", "name": "o1", "description": "深度推理"},
                    {"id": "o1-mini", "name": "o1 Mini", "description": "轻量推理"},
                ],
                "api_base_default": "https://api.openai.com/v1",
                "recommended": False,
            },
            {
                "id": "ollama",
                "name": "Ollama",
                "description": "本机 OpenAI 兼容模型服务",
                "models": [],
                "api_base_default": "http://localhost:11434/v1",
                "recommended": False,
            },
            {
                "id": "anthropic",
                "name": "Anthropic",
                "description": "Claude 原生 Messages API",
                "models": [],
                "api_base_default": "https://api.anthropic.com",
                "recommended": False,
            },
        ],
        "default": {
            "provider": "qwen",
            "model": "qwen-plus",
        },
    }


@router.delete("/llm")
async def reset_llm_config(principal: Principal = principal_dependency):
    """
    Reset LLM configuration to environment defaults.

    Removes runtime and database configuration.
    """
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute('DELETE FROM system_config WHERE owner_id=$1::uuid AND config_key IN ($2,\'llm\')',
            principal.id, _llm_config_key(principal.id))
    set_scoped_config(None)
    return {"message": "Personal LLM configuration reset"}
