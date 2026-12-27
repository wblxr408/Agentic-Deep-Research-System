"""Unified outbound SSRF protection, DNS-pinned HTTP transports, and URL validation (A2AB-07/09/15)."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
import ssl
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

ALLOWED_SCHEMES = frozenset({"http", "https"})
LOCAL_LLM_ENV_VAR = "SECURITY_ALLOWED_LOCAL_LLM_HOSTS"
_SYNTHETIC_DNS_RANGE = ipaddress.ip_network("198.18.0.0/15")
_GITHUB_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_GITHUB_API_PATH_RE = re.compile(
    r"^/repos/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})(?:/readme)?$"
)


class EgressSecurityError(ValueError):
    """Deterministic outbound SSRF, DNS-rebinding, or path-traversal violation."""

    def __init__(self, code: str, detail: str | None = None):
        self.code = code
        self.detail = detail or code
        super().__init__(self.detail)


def allowed_local_llm_hosts() -> frozenset[str]:
    """Return explicitly operator-allowlisted local LLM hosts from env."""
    raw = os.getenv(LOCAL_LLM_ENV_VAR, "")
    hosts = {item.strip().lower() for item in raw.split(",") if item.strip()}
    return frozenset(hosts)


def is_public_ip(raw_ip: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Strictly verify an IP is globally routable unicast (blocks multicast, private, loopback, CGNAT, mapped)."""
    try:
        ip = raw_ip if isinstance(raw_ip, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else ipaddress.ip_address(str(raw_ip))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return is_public_ip(ip.ipv4_mapped)
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return bool(ip.is_global)


def origin_key(url: str | None) -> tuple[str, str, int] | None:
    """Canonical (scheme, lowercase host, explicit port) origin tuple for strict equality comparison."""
    text = (url or "").strip()
    if not text:
        return None
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if scheme not in ALLOWED_SCHEMES or not host:
        return None
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return (scheme, host, port)


def _resolve_host_ips(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise EgressSecurityError("egress_dns_resolution_failed", f"cannot resolve host: {host}") from exc
    ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        addr = info[4][0]
        if addr not in seen:
            seen.add(addr)
            ips.append(addr)
    if not ips:
        raise EgressSecurityError("egress_dns_resolution_failed", f"no addresses resolved for host: {host}")
    return ips


def validate_egress_url(
    url: str,
    *,
    resolve: bool = True,
    require_https: bool = False,
    allow_local_hosts: frozenset[str] | set[str] | None = None,
    allowed_ports: frozenset[int] | None = None,
    synthetic_dns_fallback: Callable[[str], list[str]] | None = None,
) -> tuple[str, list[str]]:
    """Validate an outbound URL against SSRF, credential-in-URL, multicast, and private network rules.

    Returns ``(normalized_hostname, resolved_public_ips)``. When ``resolve=False``, returns ``(host, [])``.
    """
    text = (url or "").strip()
    if not text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise EgressSecurityError("invalid_egress_url")
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise EgressSecurityError("egress_scheme_not_allowed")
    if require_https and scheme != "https":
        raise EgressSecurityError("egress_https_required")
    if parsed.username or parsed.password:
        raise EgressSecurityError("egress_embedded_credentials_forbidden")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise EgressSecurityError("egress_missing_host")
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise EgressSecurityError("egress_invalid_port") from exc
    if allowed_ports is not None and port not in allowed_ports:
        raise EgressSecurityError("egress_port_not_allowed")

    local_allow = {item.lower() for item in (allow_local_hosts or ())}
    is_explicit_local = host in local_allow or f"{host}:{port}" in local_allow

    if not is_explicit_local:
        if host in {"localhost", "localhost.localdomain", "metadata.google.internal"} or host.endswith(".local") or host.endswith(".internal"):
            raise EgressSecurityError("egress_local_host_blocked")
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            literal_ip = None
        if literal_ip is not None:
            if not is_public_ip(literal_ip):
                raise EgressSecurityError("egress_non_public_ip_blocked")
            return host, [str(literal_ip)]

    if not resolve:
        return host, []

    ips = _resolve_host_ips(host, port)
    if not is_explicit_local:
        # Some local DNS proxies return only benchmark-range placeholders.
        # Never dial these, or replace mixed public/private answers.
        if synthetic_dns_fallback is not None and all(
            ipaddress.ip_address(addr) in _SYNTHETIC_DNS_RANGE for addr in ips
        ):
            ips = synthetic_dns_fallback(host)
            if not ips:
                raise EgressSecurityError("egress_non_public_ip_blocked")
        for addr in ips:
            if not is_public_ip(addr):
                raise EgressSecurityError("egress_non_public_ip_blocked")
    return host, ips


async def validate_egress_url_async(
    url: str,
    *,
    resolve: bool = True,
    require_https: bool = False,
    allow_local_hosts: frozenset[str] | set[str] | None = None,
    allowed_ports: frozenset[int] | None = None,
) -> tuple[str, list[str]]:
    return await asyncio.to_thread(
        validate_egress_url, url, resolve=resolve, require_https=require_https,
        allow_local_hosts=allow_local_hosts, allowed_ports=allowed_ports,
    )


def validate_llm_endpoint_url(
    url: str,
    *,
    resolve: bool = True,
    allow_local_override: bool = False,
) -> tuple[str, list[str]]:
    """Validate an LLM provider api_base URL (HTTPS public by default; local only via operator allowlist)."""
    local_hosts = allowed_local_llm_hosts()
    if allow_local_override:
        local_hosts = local_hosts | {"localhost", "127.0.0.1", "::1", "host.docker.internal"}
    parsed = urlsplit((url or "").strip())
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise EgressSecurityError("egress_invalid_port") from exc
    is_local_allowed = host in local_hosts or f"{host}:{port}" in local_hosts
    return validate_egress_url(
        url,
        resolve=resolve,
        require_https=not is_local_allowed,
        allow_local_hosts=local_hosts,
    )


def validate_github_api_path(path: str) -> tuple[str, str, bool]:
    """Strictly validate a GitHub repository API path to block path traversal (/repos/../user)."""
    if not isinstance(path, str) or not path:
        raise EgressSecurityError("github_invalid_path")
    if any(token in path for token in ("\\", "?", "#", "\r", "\n", "\x00")):
        raise EgressSecurityError("github_path_traversal_blocked")
    decoded = unquote(path)
    if ".." in path or ".." in decoded or "/./" in decoded or decoded.endswith("/."):
        raise EgressSecurityError("github_path_traversal_blocked")
    match = _GITHUB_API_PATH_RE.fullmatch(decoded)
    if not match:
        raise EgressSecurityError("github_path_not_allowed")
    owner, repo = match.group(1), match.group(2)
    if owner in {".", ".."} or repo in {".", ".."}:
        raise EgressSecurityError("github_path_traversal_blocked")
    if not (_GITHUB_SEGMENT_RE.fullmatch(owner) and _GITHUB_SEGMENT_RE.fullmatch(repo)):
        raise EgressSecurityError("github_path_not_allowed")
    return owner, repo, decoded.endswith("/readme")


def _pin_request_url(
    request: httpx.Request, *, require_https: bool, allow_local_hosts: frozenset[str],
    synthetic_dns_fallback: Callable[[str], list[str]] | None = None,
) -> tuple[httpx.Request, str]:
    raw_url = str(request.url)
    host, ips = validate_egress_url(
        raw_url,
        resolve=True,
        require_https=require_https,
        allow_local_hosts=allow_local_hosts,
        synthetic_dns_fallback=synthetic_dns_fallback if request.url.scheme == "https"
        and request.url.port in (None, 443) else None,
    )
    pinned_ip = ips[0]
    host_header = request.headers.get("host") or (
        f"{host}:{request.url.port}" if request.url.port is not None else host
    )
    ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    pinned_url = request.url.copy_with(host=ip_host)
    headers = httpx.Headers(request.headers)
    headers["Host"] = host_header
    extensions = dict(request.extensions or {})
    extensions["sni_hostname"] = host
    pinned_request = httpx.Request(
        method=request.method,
        url=pinned_url,
        headers=headers,
        stream=request.stream,
        extensions=extensions,
    )
    return pinned_request, host


class PinnedAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """Async httpx transport that resolves, validates, and pins the target IP per request (anti-DNS-rebinding)."""

    def __init__(
        self,
        *,
        require_https: bool = False,
        allow_local_hosts: frozenset[str] | set[str] | None = None,
        synthetic_dns_fallback: Callable[[str], list[str]] | None = None,
        **kwargs: Any,
    ):
        self._synthetic_dns_fallback = synthetic_dns_fallback
        self._require_https = require_https
        self._allow_local_hosts = frozenset(h.lower() for h in (allow_local_hosts or ()))
        kwargs.setdefault("verify", ssl.create_default_context())
        super().__init__(**kwargs)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        pinned_request, _ = await asyncio.to_thread(
            _pin_request_url,
            request,
            require_https=self._require_https,
            allow_local_hosts=self._allow_local_hosts,
            synthetic_dns_fallback=self._synthetic_dns_fallback,
        )
        return await super().handle_async_request(pinned_request)


class PinnedHTTPTransport(httpx.HTTPTransport):
    """Sync httpx transport that resolves, validates, and pins the target IP per request (anti-DNS-rebinding)."""

    def __init__(
        self,
        *,
        require_https: bool = False,
        allow_local_hosts: frozenset[str] | set[str] | None = None,
        **kwargs: Any,
    ):
        self._require_https = require_https
        self._allow_local_hosts = frozenset(h.lower() for h in (allow_local_hosts or ()))
        kwargs.setdefault("verify", ssl.create_default_context())
        super().__init__(**kwargs)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        pinned_request, _ = _pin_request_url(
            request,
            require_https=self._require_https,
            allow_local_hosts=self._allow_local_hosts,
        )
        return super().handle_request(pinned_request)


def create_pinned_async_client(
    *,
    timeout: float | httpx.Timeout = 15.0,
    require_https: bool = False,
    allow_local_hosts: frozenset[str] | set[str] | None = None,
    follow_redirects: bool = False,
    synthetic_dns_fallback: Callable[[str], list[str]] | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient backed by PinnedAsyncHTTPTransport (redirects disabled by default)."""
    transport = PinnedAsyncHTTPTransport(
        require_https=require_https,
        allow_local_hosts=allow_local_hosts,
        synthetic_dns_fallback=synthetic_dns_fallback,
        **({"limits": kwargs["limits"]} if "limits" in kwargs else {}),
    )
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout,
        follow_redirects=follow_redirects,
        trust_env=False,
        **kwargs,
    )


def create_pinned_sync_client(
    *,
    timeout: float | httpx.Timeout = 15.0,
    require_https: bool = False,
    allow_local_hosts: frozenset[str] | set[str] | None = None,
    follow_redirects: bool = False,
    **kwargs: Any,
) -> httpx.Client:
    """Create an httpx.Client backed by PinnedHTTPTransport (redirects disabled by default)."""
    transport = PinnedHTTPTransport(
        require_https=require_https,
        allow_local_hosts=allow_local_hosts,
    )
    return httpx.Client(
        transport=transport,
        timeout=timeout,
        follow_redirects=follow_redirects,
        trust_env=False,
        **kwargs,
    )
