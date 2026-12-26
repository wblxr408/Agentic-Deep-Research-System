"""Account authentication, non-blocking bcrypt, debounced writes, and active revocation signaling (A2AB-04/08/09)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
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
    "skills:read",
    "skills:write",
    "mcp:read",
    "mcp:write",
    "admin",
})
# NULL marks legacy labels. An empty explicit set is never a wildcard.
API_TOKEN_SCHEMA_SQL = "ALTER TABLE IF EXISTS auth_api_tokens ADD COLUMN IF NOT EXISTS scopes TEXT[];"
DEFAULT_USER_TOKEN_SCOPES: tuple[str, ...] = ("research:read", "research:write")

# Pre-computed dummy bcrypt hash for constant-time login comparison (SEC-10).
_DUMMY_BCRYPT_HASH = bcrypt.hashpw(b"adrs-constant-time-dummy-secret", bcrypt.gensalt(rounds=12)).decode("utf-8")

# Bounded 60s debounce table to avoid DB write-on-every-read (PRF-09).
_LAST_USED_DEBOUNCE_SECONDS = 60.0
_LAST_USED_MAX_KEYS = 10_000
_last_used_cache: OrderedDict[str, float] = OrderedDict()

AUTH_REVOKED_CHANNEL = "adrs_auth_revoked"
LOCAL_OWNER_ID = "00000000-0000-0000-0000-000000000000"

# Resolve the development-only alias once, before the API builds its presence
# middleware. Every auth consumer reads the same cached security settings.
if (os.getenv("ADRS_AUTH_DISABLED", "").strip().lower() in {"1", "true", "yes", "on"}
        and get_settings().security.environment == "development"):
    get_settings().security.auth_enabled = False


async def ensure_local_owner(conn, owner_id: str) -> None:
    if str(owner_id) != LOCAL_OWNER_ID:
        return
    if get_settings().security.auth_enabled:
        raise HTTPException(403, "local_owner_disabled")
    # Neither the reserved name nor this non-bcrypt password can be used to log in.
    await conn.execute(
        """INSERT INTO auth_principals(id, username, password_hash, role)
           VALUES ($1::uuid, 'local@adrs', '!', 'admin') ON CONFLICT (id) DO NOTHING""",
        LOCAL_OWNER_ID,
    )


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
) -> bool:
    """Report successful submission to both notification paths, without claiming delivery."""
    published = False
    notified = False
    # Broadcast immediate revocation via PostgreSQL NOTIFY + local SSE manager (A2AB-04 & PRF-09).
    token_prefix = token_digest[:16] if token_digest else None
    payload = json.dumps(
        {
            "principal_id": str(principal_id),
            "reason": reason,
            "token_hash_prefix": token_prefix,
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
        published = True
    except Exception as exc:
        logger.warning("Failed to publish %s notification: %s", AUTH_REVOKED_CHANNEL, type(exc).__name__)
    try:
        from app.observability.sse_manager import get_sse_manager

        manager = get_sse_manager()
        notifier = getattr(manager, "notify_revocation", None)
        if callable(notifier):
            maybe = notifier(principal_id=str(principal_id), token_id=token_prefix, reason=reason)
            if asyncio.iscoroutine(maybe):
                await maybe
            notified = True
    except Exception:
        logger.warning("Local SSE revocation notification failed")
    return published and notified


def has_scope(principal: Principal, required_scope: str) -> bool:
    if required_scope not in VALID_TOKEN_SCOPES or (required_scope == "admin" and principal.role != "admin"):
        return False
    if principal.auth_type != "api_token":
        return True
    return required_scope in principal.scopes or (principal.role == "admin" and "admin" in principal.scopes)


def _enforce_scopes(principal: Principal, *scopes: str) -> None:
    for scope in scopes:
        if not has_scope(principal, scope):
            raise HTTPException(403, f"insufficient_token_scope:{scope}")


def require_scopes(*needed_scopes: str):
    """Use Depends(require_scopes(...)) for all-of authorization."""
    async def check(principal: Principal = principal_dependency) -> Principal:
        _enforce_scopes(principal, *needed_scopes)
        return principal

    return check


def require_scope(required_scope: str):
    return Depends(require_scopes(required_scope))


def _authorize_token_request(request: Request, principal: Principal) -> None:
    # Cover existing routers which depend directly on get_principal, including research-product.
    if principal.auth_type != "api_token":
        return
    path = getattr(request.scope.get("route"), "path", request.url.path).rstrip("/")
    route = path.removeprefix("/api/v1/")
    if route == "auth/me" or (route == "auth/tokens" and request.method == "POST"):
        return  # Issuance independently checks every delegated scope and the parent credential.
    resource = route.split("/", 1)[0]
    if resource in {"research", "documents", "skills", "mcp"}:
        operation = "read" if request.method in {"GET", "HEAD"} else "write"
        _enforce_scopes(principal, f"{resource}:{operation}")
    else:
        _enforce_scopes(principal, "admin")


async def is_initialized() -> bool:
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        return bool(await conn.fetchval("SELECT EXISTS(SELECT 1 FROM auth_principals WHERE id<>$1::uuid)", LOCAL_OWNER_ID))


async def bootstrap_admin(username: str, password: str) -> Principal:
    normalized = normalize_username(username)
    encoded = await hash_password_async(password)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(73120401)")
        if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM auth_principals WHERE id<>$1::uuid)", LOCAL_OWNER_ID):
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
            if not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM auth_principals WHERE id<>$1::uuid)", LOCAL_OWNER_ID):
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
    async with pool.acquire() as conn, conn.transaction():
        version = await conn.fetchval(
            "SELECT session_version FROM auth_principals WHERE id=$1::uuid AND is_active FOR SHARE", principal.id,
        )
        if version != principal.session_version:
            raise HTTPException(401, "credential_changed")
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


def token_scopes(scopes, label: str | None) -> tuple[str, ...]:
    if scopes is None:
        # Only the historical trailing suffix was generated by the issuer. Reject ambiguous labels.
        label = label or ""
        if "[scopes:" not in label:
            return DEFAULT_USER_TOKEN_SCOPES
        match = re.search(r"\[scopes:([a-z0-9:_,]+)\]\Z", label)
        if not match or label.count("[scopes:") != 1:
            return ()
        scopes = match.group(1).split(",")
    if not isinstance(scopes, (list, tuple)) or any(
        not isinstance(s, str) or s not in VALID_TOKEN_SCOPES for s in scopes
    ):
        return ()
    return tuple(dict.fromkeys(scopes))


def _extract_label_scopes(label: str | None) -> tuple[str, ...]:
    return token_scopes(None, label)


async def _principal_from_token(raw_token: str, kind: str) -> Principal | None:
    table = "auth_api_tokens" if kind == "api_token" else "auth_sessions"
    digest = token_hash(raw_token)
    select_extra = ", t.label, t.scopes" if kind == "api_token" else ""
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
    scopes = token_scopes(row["scopes"], row["label"]) if kind == "api_token" else ()
    if kind == "api_token" and (not scopes or ("admin" in scopes and row["role"] != "admin")):
        return None
    return Principal(
        id=str(row["id"]),
        username=row["username"],
        auth_type=kind,
        credential_hash=digest,
        role=row["role"] if kind != "api_token" or "admin" in scopes else "user",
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
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            await ensure_local_owner(conn, LOCAL_OWNER_ID)
        principal = Principal(id=LOCAL_OWNER_ID, username="local", auth_type="disabled", role="admin")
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
    _authorize_token_request(request, principal)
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


async def invalidate_credentials(conn, principal_ids: list[str], *, new_hash: str | None = None):
    """Run inside the caller's transaction. Lock principal rows before closing credentials."""
    rows = await conn.fetch(
        """UPDATE auth_principals SET session_version=session_version+1,
           password_hash=COALESCE($2,password_hash), updated_at=NOW()
           WHERE id=ANY($1::uuid[]) RETURNING id, session_version""",
        principal_ids, new_hash,
    )
    owners = [str(row["id"]) for row in rows]
    counts = {}
    for table in ("auth_sessions", "auth_api_tokens"):
        counts[table] = await conn.fetchval(
            f"""WITH revoked AS (
                UPDATE {table} SET revoked_at=NOW()
                WHERE principal_id=ANY($1::uuid[]) AND revoked_at IS NULL RETURNING 1
            ) SELECT count(*) FROM revoked""", owners,
        )
    return owners, counts


async def revoke_all_sessions(principal_id: str, *, new_password: str | None = None) -> None:
    new_hash = await hash_password_async(new_password) if new_password else None
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            owners, _ = await invalidate_credentials(conn, [principal_id], new_hash=new_hash)
        if owners:
            await publish_auth_revocation(
                conn, principal_id=principal_id, reason="password_changed" if new_password else "revoke_all_sessions",
            )
