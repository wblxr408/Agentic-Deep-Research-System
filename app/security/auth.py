"""Account authentication, non-blocking bcrypt, debounced writes, and active revocation signaling (A2AB-04/08/09)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import asyncpg
import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings


async def get_db_pool():
    from app.db.connection import get_db_pool as _get_db_pool

    return await _get_db_pool()

logger = logging.getLogger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)
credentials_dependency = Depends(bearer_scheme)
RESERVED_USERNAMES = {"admin", "root", "system", "support", "api", "anonymous"}

VALID_TOKEN_SCOPES: frozenset[str] = frozenset({
    "research:read",
    "research:write",
    "documents:read",
    "documents:write",
    "skills:write",
    "admin",
})
DEFAULT_USER_TOKEN_SCOPES: tuple[str, ...] = ("research:read", "research:write")

# Pre-computed dummy bcrypt hash for constant-time login comparison (SEC-10).
_DUMMY_BCRYPT_HASH = bcrypt.hashpw(b"adrs-constant-time-dummy-secret", bcrypt.gensalt(rounds=12)).decode("utf-8")

# Bounded 60s debounce table to avoid DB write-on-every-read (PRF-09).
_LAST_USED_DEBOUNCE_SECONDS = 60.0
_LAST_USED_MAX_KEYS = 10_000
_last_used_cache: OrderedDict[str, float] = OrderedDict()

AUTH_REVOKED_CHANNEL = "adrs_auth_revoked"


@dataclass(frozen=True)
class Principal:
    id: str
    username: str
    auth_type: str
    credential_hash: str | None = field(default=None, repr=False, compare=False)
    role: str = "user"
    session_version: int = 1
    scopes: tuple[str, ...] = ()


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("password must be at least 8 characters")
    if len(password.encode("utf-8")) > 72:
        raise ValueError("password must not exceed 72 UTF-8 bytes")
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


async def hash_password_async(password: str) -> str:
    return await asyncio.to_thread(hash_password, password)


def verify_password(password: str, encoded: str) -> bool:
    if len(password.encode("utf-8")) > 72:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), encoded.encode("utf-8"))
    except ValueError:
        return False


async def verify_password_async(password: str, encoded: str) -> bool:
    return await asyncio.to_thread(verify_password, password, encoded)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_secret(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def _should_touch_last_used(digest: str) -> bool:
    now = time.monotonic()
    last = _last_used_cache.get(digest)
    if last is not None and now - last < _LAST_USED_DEBOUNCE_SECONDS:
        return False
    _last_used_cache[digest] = now
    _last_used_cache.move_to_end(digest)
    while len(_last_used_cache) > _LAST_USED_MAX_KEYS:
        _last_used_cache.popitem(last=False)
    return True


async def publish_auth_revocation(
    conn: asyncpg.Connection | None,
    *,
    principal_id: str,
    reason: str,
    token_digest: str | None = None,
) -> None:
    """Broadcast immediate revocation via PostgreSQL NOTIFY + local SSE manager (A2AB-04 & PRF-09)."""
    payload = json.dumps(
        {
            "principal_id": str(principal_id),
            "reason": reason,
            "token_hash_prefix": token_digest[:16] if token_digest else None,
            "ts": datetime.now(UTC).isoformat(),
        },
        separators=(",", ":"),
    )
    try:
        if conn is not None:
            await conn.execute("SELECT pg_notify($1, $2)", AUTH_REVOKED_CHANNEL, payload)
        else:
            pool = await get_db_pool()
            async with pool.acquire() as acquired:
                await acquired.execute("SELECT pg_notify($1, $2)", AUTH_REVOKED_CHANNEL, payload)
    except Exception as exc:
        logger.warning("Failed to publish %s notification: %s", AUTH_REVOKED_CHANNEL, type(exc).__name__)
    try:
        from app.observability.sse_manager import get_sse_manager

        manager = get_sse_manager()
        notifier = getattr(manager, "notify_revocation", None)
        if callable(notifier):
            maybe = notifier(principal_id=str(principal_id), reason=reason)
            if asyncio.iscoroutine(maybe):
                await maybe
    except Exception:
        pass


def has_scope(principal: Principal, required_scope: str) -> bool:
    if principal.auth_type != "api_token" or not principal.scopes:
        return True
    if "admin" in principal.scopes and principal.role == "admin":
        return True
    return required_scope in principal.scopes


def require_scope(required_scope: str):
    async def _check(principal: Principal = principal_dependency) -> Principal:
        if not has_scope(principal, required_scope):
            raise HTTPException(status_code=403, detail=f"insufficient_token_scope:{required_scope}")
        return principal

    return Depends(_check)


async def is_initialized() -> bool:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return bool(await conn.fetchval("SELECT EXISTS(SELECT 1 FROM auth_principals)"))


async def bootstrap_admin(username: str, password: str) -> Principal:
    normalized = normalize_username(username)
    encoded = await hash_password_async(password)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(73120401)")
        if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM auth_principals)"):
            raise RuntimeError("administrator already initialized")
        row = await conn.fetchrow(
            """INSERT INTO auth_principals (username, password_hash, role)
               VALUES ($1, $2, 'admin') RETURNING id, username, session_version""",
            normalized,
            encoded,
        )
        owner_id = row["id"]
        for table in ("documents", "document_sources", "research_sessions", "tool_call_audit", "approval_requests", "system_config", "skill_meta"):
            await conn.execute(f"UPDATE {table} SET owner_id = $1 WHERE owner_id IS NULL", owner_id)
    return Principal(
        id=str(row["id"]),
        username=row["username"],
        auth_type="bootstrap",
        role="admin",
        session_version=int(row["session_version"]),
    )


def normalize_username(username: str) -> str:
    normalized = username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_.-]{3,120}", normalized) or normalized in RESERVED_USERNAMES:
        raise ValueError("username_invalid_or_reserved")
    return normalized


async def registration_enabled() -> bool:
    if not get_settings().security.auth_enabled or not get_settings().security.registration_enabled:
        return False
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return bool(await conn.fetchval("SELECT enabled FROM auth_registration_policy WHERE singleton=TRUE"))


async def register_user(username: str, password: str) -> Principal:
    normalized = normalize_username(username)
    encoded = await hash_password_async(password)
    pool = await get_db_pool()
    try:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(73120401)")
            if not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM auth_principals)"):
                raise HTTPException(409, "administrator_setup_required")
            enabled = await conn.fetchval("SELECT enabled FROM auth_registration_policy WHERE singleton=TRUE")
            if not get_settings().security.auth_enabled or not get_settings().security.registration_enabled or not enabled:
                raise HTTPException(403, "registration_closed")
            row = await conn.fetchrow(
                """INSERT INTO auth_principals(username,password_hash,role)
                VALUES($1,$2,'user') RETURNING id,username,session_version""",
                normalized,
                encoded,
            )
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "username_unavailable") from None
    return Principal(
        id=str(row["id"]),
        username=row["username"],
        auth_type="session",
        role="user",
        session_version=int(row["session_version"]),
    )


async def create_session(principal: Principal) -> tuple[str, datetime]:
    token = new_secret("ds")
    expires_at = (datetime.now(UTC) + timedelta(seconds=get_settings().security.session_ttl_seconds)).replace(tzinfo=None)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        version = await conn.fetchval("SELECT session_version FROM auth_principals WHERE id = $1::uuid", principal.id)
        await conn.execute(
            """INSERT INTO auth_sessions (principal_id, token_hash, session_version, expires_at)
               VALUES ($1::uuid, $2, $3, $4)""",
            principal.id,
            token_hash(token),
            version,
            expires_at,
        )
    return token, expires_at


async def authenticate_password(username: str, password: str) -> Principal | None:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, password_hash, role, session_version FROM auth_principals WHERE username = $1 AND is_active = TRUE",
            username.strip().lower(),
        )
    target_hash = row["password_hash"] if row else _DUMMY_BCRYPT_HASH
    valid = await verify_password_async(password, target_hash)
    if not row or not valid:
        return None
    return Principal(
        id=str(row["id"]),
        username=row["username"],
        auth_type="session",
        role=row["role"],
        session_version=int(row["session_version"]),
    )


def _extract_label_scopes(label: str | None) -> tuple[str, ...]:
    """Read optional structured scopes encoded in token label (`[scopes:a,b]`) until DB adds dedicated column."""
    if not label:
        return ()
    match = re.search(r"\[scopes:([a-z0-9:_,]+)\]", label)
    if not match:
        return ()
    parts = [item.strip() for item in match.group(1).split(",") if item.strip() in VALID_TOKEN_SCOPES]
    return tuple(dict.fromkeys(parts))


async def _principal_from_token(raw_token: str, kind: str) -> Principal | None:
    table = "auth_api_tokens" if kind == "api_token" else "auth_sessions"
    digest = token_hash(raw_token)
    select_extra = ", t.label" if kind == "api_token" else ""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""SELECT p.id, p.username, p.role, p.session_version{select_extra}
                 FROM {table} t JOIN auth_principals p ON p.id = t.principal_id
                 WHERE t.token_hash = $1 AND t.revoked_at IS NULL AND p.is_active = TRUE
                   AND t.session_version = p.session_version
                   AND (t.expires_at IS NULL OR t.expires_at > NOW())""",
            digest,
        )
        if row and _should_touch_last_used(f"{table}:{digest}"):
            await conn.execute(f"UPDATE {table} SET last_used_at = NOW() WHERE token_hash = $1", digest)
    if not row:
        return None
    scopes = _extract_label_scopes(row["label"]) if kind == "api_token" else ()
    return Principal(
        id=str(row["id"]),
        username=row["username"],
        auth_type=kind,
        credential_hash=digest,
        role=row["role"],
        session_version=int(row["session_version"]),
        scopes=scopes,
    )


async def stream_principal_valid(principal: Principal, session_id: str, *, execution_id=None, enforce_execution=False) -> bool:
    """Revalidate the original credential and ownership at the event boundary."""
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        if principal.auth_type == "disabled":
            if get_settings().security.auth_enabled:
                return False
            return bool(
                await conn.fetchval(
                    """SELECT EXISTS(SELECT 1 FROM research_sessions WHERE id=$1::uuid AND owner_id=$2::uuid
                        AND ($3::boolean=FALSE OR execution_id IS NOT DISTINCT FROM $4::uuid))""",
                    session_id,
                    principal.id,
                    enforce_execution,
                    execution_id,
                )
            )
        if principal.auth_type not in {"session", "api_token"} or not principal.credential_hash:
            return False
        table = "auth_api_tokens" if principal.auth_type == "api_token" else "auth_sessions"
        return bool(
            await conn.fetchval(
                f"""SELECT EXISTS(
                    SELECT 1 FROM {table} t
                    JOIN auth_principals p ON p.id = t.principal_id
                    JOIN research_sessions s ON s.owner_id = p.id
                    WHERE t.token_hash = $1 AND p.id = $2::uuid AND s.id = $3::uuid
                      AND t.revoked_at IS NULL AND p.is_active = TRUE
                      AND t.session_version = p.session_version
                      AND (t.expires_at IS NULL OR t.expires_at > NOW())
                      AND ($4::boolean=FALSE OR s.execution_id IS NOT DISTINCT FROM $5::uuid)
                )""",
                principal.credential_hash,
                principal.id,
                session_id,
                enforce_execution,
                execution_id,
            )
        )


async def get_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = credentials_dependency,
) -> Principal:
    if not get_settings().security.auth_enabled:
        principal = Principal(id="00000000-0000-0000-0000-000000000000", username="local", auth_type="disabled", role="admin")
        from app.model_scope import set_model_identity

        set_model_identity(principal.id, principal.role)
        request.state.principal = principal
        return principal
    raw = credentials.credentials if credentials else request.cookies.get(get_settings().security.cookie_name)
    principal = await _principal_from_token(raw, "api_token" if credentials else "session") if raw else None
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication_required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.state.principal = principal
    from app.model_scope import set_model_identity

    set_model_identity(principal.id, principal.role)
    return principal


principal_dependency = Depends(get_principal)


async def require_principal(principal: Principal = principal_dependency) -> Principal:
    return principal


async def require_admin(principal: Principal = principal_dependency) -> Principal:
    if principal.role != "admin" or not has_scope(principal, "admin"):
        raise HTTPException(403, "administrator_required")
    return principal


async def revoke_all_sessions(principal_id: str, *, new_password: str | None = None) -> None:
    new_hash = await hash_password_async(new_password) if new_password else None
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        if new_hash:
            await conn.execute(
                "UPDATE auth_principals SET password_hash = $1, session_version = session_version + 1, updated_at = NOW() WHERE id = $2::uuid",
                new_hash,
                principal_id,
            )
        else:
            await conn.execute(
                "UPDATE auth_principals SET session_version = session_version + 1, updated_at = NOW() WHERE id = $1::uuid",
                principal_id,
            )
        await conn.execute("UPDATE auth_sessions SET revoked_at = NOW() WHERE principal_id = $1::uuid AND revoked_at IS NULL", principal_id)
        await conn.execute("UPDATE auth_api_tokens SET revoked_at = NOW() WHERE principal_id = $1::uuid AND revoked_at IS NULL", principal_id)
        await publish_auth_revocation(
            conn,
            principal_id=principal_id,
            reason="password_changed" if new_password else "revoke_all_sessions",
        )
