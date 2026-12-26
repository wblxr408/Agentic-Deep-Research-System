"""Pure ASGI HTTP boundary protections: bounded rate limiting, CSRF origin guard, auth gate, and security headers."""
from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict, deque
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlsplit

from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse

from app.config import get_settings

MAX_RATE_LIMITER_KEYS = 10_000
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_SOURCE_HOOK_RE = re.compile(r"/api/v1/source-sync/hooks/[0-9a-fA-F-]{36}")

PUBLIC_PATHS = {
    "/",
    "/api/v1/health",
    "/api/v1/ready",
    "/api/v1/auth/status",
    "/api/v1/auth/initialize",
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/password/forgot",
    "/api/v1/auth/password/reset",
}


class InMemoryRateLimiter:
    """Bounded LRU local sliding-window limiter; prevents unbounded memory growth."""

    def __init__(self, *, max_keys: int = MAX_RATE_LIMITER_KEYS) -> None:
        self._max_keys = max(128, int(max_keys))
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()

    def allowed(self, key: str, limit: int, period: int = 60) -> bool:
        now = time.monotonic()
        bucket = self._hits.get(key)
        if bucket is None:
            if len(self._hits) >= self._max_keys:
                self._evict(now, period)
            bucket = deque()
            self._hits[key] = bucket
        else:
            self._hits.move_to_end(key)
        while bucket and now - bucket[0] >= period:
            bucket.popleft()
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True

    def _evict(self, now: float, period: int) -> None:
        # Remove stale buckets first, then oldest LRU keys to stay strictly bounded.
        stale = [k for k, dq in self._hits.items() if not dq or now - dq[-1] >= period]
        for k in stale[: max(1, len(self._hits) // 4)]:
            self._hits.pop(k, None)
        while len(self._hits) >= self._max_keys:
            self._hits.popitem(last=False)


rate_limiter = InMemoryRateLimiter()


def _header_map(scope: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_k, raw_v in scope.get("headers") or ():
        key = raw_k.decode("latin-1").lower()
        val = raw_v.decode("latin-1")
        if key in result:
            result[key] = f"{result[key]}, {val}"
        else:
            result[key] = val
    return result


def _parse_cookie(cookie_header: str | None, name: str) -> str | None:
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(name)
    return morsel.value if morsel else None


def _origin_from_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _is_csrf_origin_allowed(headers: dict[str, str], scope: dict[str, Any], cors_origins: list[str]) -> bool:
    sec_fetch_site = (headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in {"same-origin", "none"}:
        # Cross-site or same-site subdomain cookie mutations require explicit Origin allowlist match.
        origin = _origin_from_url(headers.get("origin"))
        allowed = {o.rstrip("/").lower() for o in cors_origins if o}
        return bool(origin and origin in allowed)

    origin = _origin_from_url(headers.get("origin")) or _origin_from_url(headers.get("referer"))
    if not origin:
        # Non-browser or same-origin callers omitting Origin when Sec-Fetch-Site is absent/same-origin.
        return sec_fetch_site in {"", "same-origin", "none"}

    allowed = {o.rstrip("/").lower() for o in cors_origins if o}
    host = (headers.get("host") or "").strip().lower()
    if host:
        scheme = (headers.get("x-forwarded-proto") or scope.get("scheme") or "http").split(",")[0].strip().lower()
        allowed.add(f"{scheme}://{host}")
        allowed.add(f"http://{host}")
        allowed.add(f"https://{host}")
    return origin in allowed


class LayoutUploadLimitMiddleware:
    """Bound multipart intake before Starlette can spool an unbounded upload."""

    def __init__(self, app):
        self.app = app
        self._slots = asyncio.Semaphore(8)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") != "http" or scope.get("method") != "POST" or path not in {
            "/api/v1/research/layout-samples",
            "/api/v1/research/layout-samples/operations",
        }:
            await self.app(scope, receive, send)
            return
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=2)
        except TimeoutError:
            await JSONResponse({"detail": "layout_upload_busy"}, status_code=429)(scope, receive, send)
            return
        try:
            await self._accept(scope, receive, send)
        finally:
            self._slots.release()

    async def _accept(self, scope, receive, send):
        from app.report_layout import MAX_PDF_SAMPLE_BYTES

        maximum = MAX_PDF_SAMPLE_BYTES + 32768
        chunks = []
        size = 0
        try:
            async with asyncio.timeout(45):
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    if message["type"] != "http.request":
                        continue
                    body = message.get("body", b"")
                    size += len(body)
                    if size > maximum:
                        await JSONResponse({"detail": "layout_sample_size_limit"}, status_code=413)(scope, receive, send)
                        return
                    chunks.append(body)
                    if not message.get("more_body", False):
                        break
        except TimeoutError:
            await JSONResponse({"detail": "layout_upload_timeout"}, status_code=408)(scope, receive, send)
            return
        complete = b"".join(chunks)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": complete, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class StreamingGZipMiddleware(GZipMiddleware):
    """Keep event boundaries flushable on the installed Starlette runtime."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (
            path.startswith("/api/v1/research/stream/")
            or (path.startswith("/api/v1/research/layout-samples/operations/") and path.endswith("/events"))
        ):
            await self.app(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)


class SecurityHeadersMiddleware:
    """Pure ASGI security boundary (zero BaseHTTPMiddleware SSE buffering overhead; SEC-02 & PRF-10)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        path = scope.get("path", "")
        method = (scope.get("method") or "GET").upper()
        headers = _header_map(scope)
        client_tuple = scope.get("client")
        client = client_tuple[0] if client_tuple else "unknown"
        source_hook = method == "POST" and bool(_SOURCE_HOOK_RE.fullmatch(path))

        # Classified bounded rate limits (SEC-02, SEC-22).
        if source_hook and not rate_limiter.allowed(f"source-hook:{client}", 60):
            await JSONResponse({"detail": "rate_limited"}, status_code=429)(scope, receive, send)
            return
        if path == "/api/v1/auth/login" and method == "POST" and not rate_limiter.allowed(
            f"login:{client}", settings.security.login_rate_limit
        ):
            await JSONResponse({"detail": "rate_limited"}, status_code=429)(scope, receive, send)
            return
        if path in {"/api/v1/auth/register", "/api/v1/auth/initialize", "/api/v1/auth/password/forgot", "/api/v1/auth/password/reset"} and method == "POST" and not rate_limiter.allowed(
            f"register:{client}", settings.security.registration_rate_limit
        ):
            await JSONResponse({"detail": "rate_limited"}, status_code=429)(scope, receive, send)
            return
        if path in {"/api/v1/documents/upload", "/api/v1/documents/upload/batch", "/api/v1/backup/import"} and method == "POST" and not rate_limiter.allowed(
            f"upload:{client}", settings.security.upload_rate_limit
        ):
            await JSONResponse({"detail": "rate_limited"}, status_code=429)(scope, receive, send)
            return
        if path == "/api/v1/research" and method == "POST" and not rate_limiter.allowed(f"research:{client}", 30):
            await JSONResponse({"detail": "rate_limited"}, status_code=429)(scope, receive, send)
            return
        if path == "/api/v1/auth/tokens" and method == "POST" and not rate_limiter.allowed(f"tokens:{client}", 20):
            await JSONResponse({"detail": "rate_limited"}, status_code=429)(scope, receive, send)
            return

        authorization = headers.get("authorization")
        cookie_val = _parse_cookie(headers.get("cookie"), settings.security.cookie_name)

        # Auth presence gate (CORS OPTIONS preflights never require credentials).
        if (
            method != "OPTIONS"
            and settings.security.auth_enabled
            and path.startswith("/api/")
            and path not in PUBLIC_PATHS
            and not source_hook
            and not (method == "GET" and re.fullmatch(r"/api/v1/research/shared/[A-Za-z0-9_-]{16,128}", path))
        ):
            if not authorization and not cookie_val:
                await JSONResponse({"detail": "authentication_required"}, status_code=401)(scope, receive, send)
                return

        # Deterministic CSRF Origin / Sec-Fetch-Site verification for Cookie-authenticated state mutations.
        if (
            method in _MUTATING_METHODS
            and path.startswith("/api/")
            and path not in PUBLIC_PATHS
            and not source_hook
            and cookie_val
            and not authorization
        ):
            if not _is_csrf_origin_allowed(headers, scope, settings.api.cors_origins):
                await JSONResponse({"detail": "csrf_origin_rejected"}, status_code=403)(scope, receive, send)
                return

        proto = (headers.get("x-forwarded-proto") or scope.get("scheme") or "http").split(",")[0].strip().lower()
        include_hsts = proto == "https" or bool(getattr(settings.security, "secure_cookies", False))

        async def send_with_security_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                existing = {k.lower() for k, _ in raw_headers}
                defaults: list[tuple[bytes, bytes]] = [
                    (
                        b"content-security-policy",
                        b"default-src 'self'; base-uri 'self'; frame-ancestors 'none'; object-src 'none'",
                    ),
                    (b"x-frame-options", b"DENY"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"geolocation=(), microphone=(), camera=()"),
                ]
                if include_hsts:
                    defaults.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                for name, val in defaults:
                    if name not in existing:
                        raw_headers.append((name, val))
                message = {**message, "headers": raw_headers}
            await send(message)

        await self.app(scope, receive, send_with_security_headers)
