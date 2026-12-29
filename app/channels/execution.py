"""Bounded processes and HTTPS reads. External content is data, not executable policy."""
from __future__ import annotations

import gzip
import http.client
import ipaddress
import json
import os
import queue
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
import zlib
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from app.channels.models import ChannelError
from app.execution_control import check_execution, current_control
from app.security.egress import (
    EgressSecurityError,
    is_public_ip,
    public_research_dns_enabled,
    validate_egress_url,
    validate_github_api_path,
)
from app.security.sandbox import build_sanitized_env, kill_process_tree, popen_isolation_kwargs

# Shared TLS context avoids reloading the OS CA trust store on every outbound read (PRF-06).
_SHARED_SSL_CONTEXT = ssl.create_default_context()

# Default to the fixed search providers and public repositories. Additional
# public research domains require explicit operator opt-in. Never send a URL,
# search string or credentials to the alternate resolver.
_RESEARCH_DNS_HOSTS = frozenset({
    "www.microsoft.com", "www.usenix.org", "usenix.org",
    "learn.microsoft.com", "forums.developer.nvidia.com", "api.stackexchange.com",
    "dblp.org", "dblp.uni-trier.de", "arxiv.org",
    "html.duckduckgo.com", "api.duckduckgo.com", "www.bing.com",
    "lite.duckduckgo.com", "api.openalex.org", "api.semanticscholar.org",
    "news.google.com", "export.arxiv.org", "api.crossref.org", "api.github.com",
    "hn.algolia.com", "en.wikipedia.org", "zh.wikipedia.org", "eutils.ncbi.nlm.nih.gov",
})


def public_url(
    url: str, *, resolve: bool = False, deadline: float | None = None, recover_temporary_dns: bool = False,
) -> tuple[str, list[str]]:
    try:
        return validate_egress_url(
            url, resolve=resolve, require_https=True, allowed_ports=(443,),
            synthetic_dns_fallback=None if deadline is None else lambda host: _research_dns(host, deadline),
            recover_temporary_dns=recover_temporary_dns,
        )
    except EgressSecurityError as exc:
        kind = exc.code.removeprefix("egress_")
        if kind in {"dns_resolution_failed", "dns_transport_failed"}:
            raise ChannelError("network", diagnostics={"stage": "dns", "kind": kind}) from None
        raise ChannelError("domain_blocked", diagnostics={"stage": "validation", "kind": "non_public_or_invalid_target"}) from None
    except socket.gaierror:
        raise ChannelError("network", diagnostics={"stage": "dns", "kind": "dns_resolution_failed"}) from None
    except ValueError:
        raise ChannelError("domain_blocked", diagnostics={"stage": "validation", "kind": "non_public_or_invalid_target"}) from None
    except OSError:
        raise ChannelError("network", diagnostics={"stage": "dns", "kind": "dns_transport_failed"}) from None


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, timeout=timeout, context=_SHARED_SSL_CONTEXT)
        self.address = address

    def connect(self):
        check_execution()
        sock = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
            self.sock.do_handshake()
        except BaseException:
            self.close()
            sock.close()
            raise
        check_execution()


_DNS_LOCK = threading.Lock()
_DNS_CACHE: dict[str, tuple[float, tuple[str, ...]]] = {}
_DNS_PENDING: dict[str, Future] = {}
_DNS_CACHE_LIMIT = 256
_DNS_MAX_TTL = 60


def _research_dns(host: str, deadline: float) -> list[str]:
    """Only for purely synthetic DNS, or an opted-in temporary resolver outage."""
    enabled = public_research_dns_enabled()
    if host not in _RESEARCH_DNS_HOSTS:
        if (not enabled
                or len(host) > 253
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
                or host.rsplit(".", 1)[1] in {
                    "lan", "home", "test", "local", "localhost", "invalid", "internal", "corp",
                    "example", "onion", "arpa", "private", "intranet", "localdomain",
                }):
            return []
    if not enabled:
        return list(_lookup_research_dns(host, deadline)[1])
    check_execution()
    with _DNS_LOCK:
        now = time.monotonic()
        if deadline <= now:
            raise ChannelError("timeout", diagnostics={"stage": "dns", "kind": "read_deadline"})
        cached = _DNS_CACHE.get(host)
        if cached and cached[0] > now:
            return list(cached[1])
        _DNS_CACHE.pop(host, None)
        pending = _DNS_PENDING.get(host)
        leader = pending is None
        if leader:
            pending = _DNS_PENDING[host] = Future()
    if not leader:
        try:
            _, addresses = pending.result(timeout=max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            raise ChannelError("timeout", diagnostics={"stage": "dns", "kind": "read_deadline"}) from None
        check_execution()
        return list(addresses)
    try:
        expires, addresses = _lookup_research_dns(host, deadline)
        with _DNS_LOCK:
            if expires > time.monotonic():
                if len(_DNS_CACHE) >= _DNS_CACHE_LIMIT:
                    _DNS_CACHE.pop(next(iter(_DNS_CACHE)))
                _DNS_CACHE[host] = (expires, addresses)
        pending.set_result((expires, addresses))
        return list(addresses)
    except BaseException:
        # Do not propagate another task's cancellation signal to waiters.
        pending.set_exception(ChannelError("network", diagnostics={"stage": "dns", "kind": "public_dns_failed"}))
        raise
    finally:
        with _DNS_LOCK:
            _DNS_PENDING.pop(host, None)


def _lookup_research_dns(host: str, deadline: float) -> tuple[float, tuple[str, ...]]:
    """Accept only public A records at the end of the requested host's CNAME chain."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ChannelError("timeout", diagnostics={"stage": "dns", "kind": "read_deadline"})
    conn = _PinnedHTTPS("dns.google", "8.8.8.8", min(5.0, remaining))
    try:
        conn.request("GET", f"/resolve?name={host}&type=A&edns_client_subnet=0.0.0.0/0",
                     headers={"Accept": "application/dns-json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("dns_http_status")
        raw = response.read(32769)
        if len(raw) > 32768:
            raise ValueError("dns_response_limit")
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("Status") != 0 or data.get("TC")
                or data.get("Question") != [{"name": host + ".", "type": 1}]):
            raise ValueError("dns_invalid_response")
        answers = data.get("Answer", [])
        if not isinstance(answers, list) or not all(isinstance(a, dict) for a in answers):
            raise ValueError("dns_invalid_answers")
        aliases = {}
        records = []
        ttl = _DNS_MAX_TTL
        for answer in answers:
            name, value = answer.get("name"), answer.get("data")
            if not isinstance(name, str) or not isinstance(value, str):
                raise ValueError("dns_invalid_record")
            name = name.lower().removesuffix(".")
            lifetime = answer.get("TTL", 0)
            ttl = min(ttl, lifetime if type(lifetime) is int and lifetime > 0 else 0)
            if answer.get("type") == 5 and name not in aliases:
                aliases[name] = value.lower().removesuffix(".")
            elif answer.get("type") == 1 and is_public_ip(ipaddress.IPv4Address(value)):
                records.append((name, value))
            else:
                raise ValueError("dns_invalid_record")
        owner = host
        visited = set()
        while owner in aliases:
            visited.add(owner)
            owner = aliases.pop(owner)
            if owner in visited:
                raise ValueError("dns_alias_cycle")
        if aliases or not records or any(name != owner for name, _ in records):
            raise ValueError("dns_unrelated_answer")
        now = time.monotonic()
        if now >= deadline:
            raise ChannelError("timeout", diagnostics={"stage": "dns", "kind": "read_deadline"})
        return now + ttl, tuple(dict.fromkeys(ip for _, ip in records))
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ChannelError("network", diagnostics={"stage": "dns", "kind": "public_dns_failed"}) from exc
    finally:
        conn.close()


@dataclass(frozen=True)
class PublicResponse:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes


def response_error(response):
    """Preserve status and retry timing, never provider text or response headers."""
    from datetime import UTC, datetime
    from email.utils import parsedate_to_datetime

    status = response.status
    category = {
        401: "auth_required",
        403: "access_denied",
        404: "not_found",
        408: "timeout",
        410: "not_found",
        412: "account_risk",
        429: "rate_limited",
    }.get(status, "upstream_error")
    if status == 403 and response.headers.get("x-ratelimit-remaining") == "0":
        category = "rate_limited"
    detail = {"stage": "http", "http_status": status, "kind": "http_response_error"}
    raw = response.headers.get("retry-after")
    if isinstance(raw, str) and len(raw) <= 128:
        try:
            delay = float(raw)
        except ValueError:
            try:
                delay = (parsedate_to_datetime(raw) - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = None
        if delay is not None and 0 <= delay <= 86400:
            detail["retry_after_seconds"] = delay
    return ChannelError(category, diagnostics=detail)


def decode_public_text(response):
    """Honor declared public text encodings without running a charset plugin."""
    hint = response.headers.get("content-type", "")[:512]
    declared = re.search(r'charset\s*=\s*["\x27]?([A-Za-z0-9_-]{1,32})', hint, re.I)
    if declared is None:
        head = response.body[:4096].decode("ascii", errors="ignore")
        declared = re.search(r'<meta\b[^>]{0,512}?charset\s*=\s*["\x27]?([A-Za-z0-9_-]{1,32})', head, re.I)
    choices = {
        "utf-8": "utf-8-sig",
        "utf8": "utf-8-sig",
        "gb2312": "gb18030",
        "gbk": "gb18030",
        "gb18030": "gb18030",
        "big5": "big5",
        "iso-8859-1": "iso-8859-1",
        "windows-1252": "cp1252",
        "utf-16": "utf-16",
        "utf-16le": "utf-16-le",
        "utf-16be": "utf-16-be",
    }
    encoding = choices.get(declared[1].lower(), "utf-8-sig") if declared else "utf-8-sig"
    return response.body.decode(encoding, errors="replace"), encoding


def _decompress_bounded(raw: bytes, encoding: str, max_bytes: int) -> bytes:
    """Safely decompress gzip/deflate bodies with strict zip-bomb byte bound."""
    enc = (encoding or "").strip().lower()
    if not enc or enc == "identity":
        return raw
    if enc in {"gzip", "x-gzip"}:
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif enc == "deflate":
        decomp = zlib.decompressobj()
    else:
        return raw
    try:
        out = decomp.decompress(raw, max_bytes + 1)
        if len(out) > max_bytes or decomp.unconsumed_tail:
            raise ChannelError("output_limit", diagnostics={"stage": "body", "kind": "response_byte_limit"})
        tail = decomp.flush(max_bytes - len(out) + 1)
        out += tail
        if len(out) > max_bytes:
            raise ChannelError("output_limit", diagnostics={"stage": "body", "kind": "response_byte_limit"})
        return out
    except zlib.error:
        if enc in {"gzip", "x-gzip"}:
            try:
                out = gzip.decompress(raw)
                if len(out) > max_bytes:
                    raise ChannelError("output_limit", diagnostics={"stage": "body", "kind": "response_byte_limit"})
                return out
            except OSError:
                pass
        raise ChannelError("network", diagnostics={"stage": "body", "kind": "connection_or_http_transport_failed"}) from None


class HttpReader:
    def __init__(self, *, url_validator=None):
        self.url_validator = url_validator
        self._pool_lock = threading.Lock()
        self._pool: dict[tuple[str, str], tuple[_PinnedHTTPS, float]] = {}

    def close(self) -> None:
        with self._pool_lock:
            entries = list(self._pool.values())
            self._pool.clear()
        for conn, _ in entries:
            try:
                conn.close()
            except Exception:
                pass

    def _borrow_conn(self, host: str, address: str, timeout: float) -> tuple[_PinnedHTTPS, bool]:
        key = (host, address)
        now = time.monotonic()
        with self._pool_lock:
            entry = self._pool.pop(key, None)
        if entry is not None:
            conn, expires = entry
            if expires > now and conn.sock is not None:
                try:
                    conn.sock.settimeout(timeout)
                    return conn, True
                except OSError:
                    conn.close()
            else:
                conn.close()
        return _PinnedHTTPS(host, address, timeout), False

    def _return_conn(self, host: str, address: str, conn: _PinnedHTTPS) -> None:
        if conn.sock is None:
            return
        key = (host, address)
        with self._pool_lock:
            if len(self._pool) >= 8:
                oldest_key = min(self._pool, key=lambda k: self._pool[k][1])
                old_conn, _ = self._pool.pop(oldest_key)
                try:
                    old_conn.close()
                except Exception:
                    pass
            self._pool[key] = (conn, time.monotonic() + 30.0)

    def get(self, url: str, *, timeout: float = 20, max_bytes: int = 1024 * 1024, on_request=None) -> str:
        response = self.read(url, timeout=timeout, max_bytes=max_bytes, on_request=on_request)
        if response.status >= 400:
            raise response_error(response)
        return decode_public_text(response)[0]

    def get_github(
        self,
        url: str,
        *,
        credential=None,
        timeout: float = 20,
        max_bytes: int = 1024 * 1024,
        on_request=None,
    ) -> str:
        response = self.read(
            url,
            timeout=timeout,
            max_bytes=max_bytes,
            on_request=on_request,
            _github_api=True,
            _github_credential=credential,
        )
        if response.status >= 400:
            raise response_error(response)
        return decode_public_text(response)[0]

    def read(
        self,
        url: str,
        *,
        method: str = "GET",
        timeout: float = 20,
        max_bytes: int = 1024 * 1024,
        on_request=None,
        _github_api: bool = False,
        _github_credential=None,
        conditional: dict | None = None,
    ) -> PublicResponse:
        if method not in {"GET", "HEAD"}:
            raise ChannelError("read_only")
        deadline = time.monotonic() + timeout
        for _ in range(4):
            check_execution()
            if self.url_validator is not None:
                self.url_validator(url)
            try:
                parsed = urlsplit(url)
            except ValueError:
                raise ChannelError("domain_blocked") from None
            from app.data_governance import sensitive_url

            if _github_api:
                try:
                    normalized_path, _, _ = validate_github_api_path(parsed.path)
                except EgressSecurityError:
                    raise ChannelError("personal_connection_redirect_blocked") from None
                if (
                    parsed.scheme != "https"
                    or parsed.hostname != "api.github.com"
                    or method != "GET"
                    or sensitive_url(url)
                ):
                    raise ChannelError("personal_connection_redirect_blocked")
                request_path = normalized_path
            else:
                request_path = parsed.path or "/"
            host, addresses = public_url(
                url, resolve=True, deadline=deadline,
                recover_temporary_dns=(method == "GET" and not _github_api and _github_credential is None
                                       and not sensitive_url(url)),
            )
            other = next((value for value in addresses if (":" in value) != (":" in addresses[0])), None)
            ordered = list(dict.fromkeys([addresses[0], *([other] if other else []), *addresses]))[:3]
            redirected = False
            for index, address in enumerate(ordered):
                check_execution()
                remaining = deadline - time.monotonic()
                if on_request is not None:
                    remaining = min(remaining, on_request())
                if remaining <= 0:
                    raise ChannelError("timeout", diagnostics={"stage": "admission", "kind": "read_deadline"})
                conn_timeout = min(10.0, max(0.1, remaining / (len(ordered) - index)))
                connection, reused = self._borrow_conn(host, address, conn_timeout)
                control = current_control()
                close_key = "http:" + str(id(connection))
                stage = "connect"
                keep_alive = False

                def abort(connection=connection):
                    if connection.sock:
                        try:
                            connection.sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                    connection.close()

                if control:
                    control.add_closer(close_key, abort)
                try:
                    req_headers = {
                        "User-Agent": "DeepIntel/1.0",
                        "Accept": "application/json,text/plain,text/html,*/*",
                        "Accept-Encoding": "gzip, deflate",
                        "Connection": "keep-alive",
                    }
                    for key, header in (("etag", "If-None-Match"), ("last_modified", "If-Modified-Since")):
                        value = (conditional or {}).get(key)
                        if isinstance(value, str) and 0 < len(value) <= 512 and all(32 <= ord(ch) <= 126 for ch in value):
                            req_headers[header] = value
                    if _github_api:
                        req_headers.update({
                            "Accept": "application/vnd.github+json",
                            "X-GitHub-Api-Version": "2026-03-10",
                        })
                    if _github_credential is not None:
                        credential = _github_credential()
                        if not isinstance(credential, str) or not 20 <= len(credential) <= 512 or not re.fullmatch(r"[A-Za-z0-9_.-]+", credential):
                            raise ChannelError("personal_connection_unavailable")
                        req_headers["Authorization"] = "Bearer " + credential
                    if not reused:
                        connection.connect()
                    stage = "request"
                    if time.monotonic() >= deadline:
                        raise ChannelError("timeout", diagnostics={"stage": stage, "kind": "read_deadline"})
                    if connection.sock:
                        connection.sock.settimeout(max(0.001, deadline - time.monotonic()))
                    target = quote(request_path, safe="/%:@-._~!$&'()*+,;=")
                    if parsed.query:
                        target += "?" + quote(parsed.query, safe="/%?:@-._~!$&'()*+,;=")
                    connection.request(method, target, headers=req_headers)
                    stage = "headers"
                    response = connection.getresponse()
                    if response.status in (301, 302, 303, 307, 308):
                        if _github_api:
                            raise ChannelError("github_redirect_blocked")
                        url = urljoin(url, response.getheader("Location", ""))
                        redirected = True
                        break
                    content_encoding = response.getheader("Content-Encoding", "")
                    conn_hdr = (response.getheader("Connection") or "").lower()
                    allowed_headers = {
                        "content-type",
                        "content-language",
                        "cache-control",
                        "etag",
                        "last-modified",
                        "date",
                        "expires",
                        "content-security-policy",
                        "x-frame-options",
                        "access-control-allow-origin",
                        "access-control-allow-methods",
                        "access-control-allow-headers",
                        "x-ratelimit-remaining",
                        "retry-after",
                    }
                    resp_headers = {
                        key.lower(): value for key, value in response.getheaders() if key.lower() in allowed_headers
                    }
                    if response.status >= 400:
                        return PublicResponse(url, response.status, resp_headers, b"")
                    stage = "body"
                    data = bytearray()
                    while method != "HEAD":
                        check_execution()
                        if time.monotonic() >= deadline:
                            raise ChannelError("timeout", diagnostics={"stage": stage, "kind": "read_deadline"})
                        if connection.sock:
                            connection.sock.settimeout(max(0.001, deadline - time.monotonic()))
                        chunk = response.read(min(65536, max_bytes - len(data) + 1))
                        if not chunk:
                            break
                        data.extend(chunk)
                        if len(data) > max_bytes:
                            raise ChannelError("output_limit", diagnostics={"stage": stage, "kind": "response_byte_limit"})
                    keep_alive = not response.will_close and conn_hdr != "close" and not _github_api
                    body_bytes = _decompress_bounded(bytes(data), content_encoding, max_bytes) if method != "HEAD" else b""
                    return PublicResponse(url, response.status, resp_headers, body_bytes)
                except ssl.SSLCertVerificationError:
                    raise ChannelError(
                        "tls_validation_failed",
                        diagnostics={"stage": "tls", "kind": "certificate_verification_failed"},
                    ) from None
                except (OSError, http.client.HTTPException) as error:
                    if reused and stage in {"request", "headers"}:
                        # Stale keep-alive socket: retry fresh connection once on same IP.
                        connection.close()
                        reused = False
                        try:
                            fresh = _PinnedHTTPS(host, address, conn_timeout)
                            fresh.connect()
                            if fresh.sock:
                                fresh.sock.settimeout(max(0.001, deadline - time.monotonic()))
                            fresh.request(method, target, headers=req_headers)
                            response = fresh.getresponse()
                            if response.status in (301, 302, 303, 307, 308):
                                if _github_api:
                                    raise ChannelError("github_redirect_blocked")
                                url = urljoin(url, response.getheader("Location", ""))
                                redirected = True
                                fresh.close()
                                break
                            content_encoding = response.getheader("Content-Encoding", "")
                            resp_headers = {
                                k.lower(): v
                                for k, v in response.getheaders()
                                if k.lower()
                                in {
                                    "content-type",
                                    "content-language",
                                    "cache-control",
                                    "etag",
                                    "last-modified",
                                    "date",
                                    "expires",
                                    "content-security-policy",
                                    "x-frame-options",
                                    "access-control-allow-origin",
                                    "access-control-allow-methods",
                                    "access-control-allow-headers",
                                    "x-ratelimit-remaining",
                                    "retry-after",
                                }
                            }
                            if response.status >= 400:
                                fresh.close()
                                return PublicResponse(url, response.status, resp_headers, b"")
                            data = bytearray()
                            while method != "HEAD":
                                check_execution()
                                if time.monotonic() >= deadline:
                                    fresh.close()
                                    raise ChannelError("timeout", diagnostics={"stage": "body", "kind": "read_deadline"})
                                chunk = response.read(min(65536, max_bytes - len(data) + 1))
                                if not chunk:
                                    break
                                data.extend(chunk)
                                if len(data) > max_bytes:
                                    fresh.close()
                                    raise ChannelError("output_limit", diagnostics={"stage": "body", "kind": "response_byte_limit"})
                            fresh.close()
                            body_bytes = _decompress_bounded(bytes(data), content_encoding, max_bytes) if method != "HEAD" else b""
                            return PublicResponse(url, response.status, resp_headers, body_bytes)
                        except (OSError, http.client.HTTPException):
                            pass
                    category = "timeout" if isinstance(error, (TimeoutError, socket.timeout)) else "network"
                    kind = (
                        "socket_timeout"
                        if category == "timeout"
                        else "tls_handshake_failed"
                        if isinstance(error, ssl.SSLError)
                        else "connection_or_http_transport_failed"
                    )
                    failure = ChannelError(category, diagnostics={"stage": stage, "kind": kind, "address_attempt": index + 1})
                    if index + 1 == len(ordered) or time.monotonic() >= deadline:
                        raise failure from None
                finally:
                    if control:
                        control.remove_closer(close_key)
                    if keep_alive:
                        self._return_conn(host, address, connection)
                    else:
                        connection.close()
            if not redirected:
                raise ChannelError("network", diagnostics={"stage": "connect", "kind": "all_public_addresses_failed"})
        raise ChannelError("redirect_limit")


class CommandRunner:
    """Call fixed upstream tools; a configured prefix is trusted operator configuration."""

    def run(self, argv: list[str], *, timeout: float = 20, max_bytes: int = 1024 * 1024, secrets: tuple[str, ...] = ()) -> str:
        check_execution()
        extra_env = {key: os.environ[key] for key in secrets if key in os.environ}
        extra_env["PYTHONIOENCODING"] = "utf-8"
        extra_env["NO_COLOR"] = "1"
        env = build_sanitized_env("channel", extra=extra_env)
        try:
            raw = os.environ.get("CHANNELS_TOOL_PREFIXES")
            if raw is None:
                path = Path(
                    os.environ.get(
                        "CHANNELS_TOOL_PREFIXES_FILE",
                        str(Path(__file__).resolve().parents[2] / "config/channel-tools.local.json"),
                    )
                )
                try:
                    raw = path.read_text(encoding="utf-8-sig")
                except FileNotFoundError:
                    raw = "{}"
            prefixes = json.loads(raw)
            prefix = prefixes.get(argv[0], [argv[0]])
            if not isinstance(prefix, list) or not prefix or not all(isinstance(v, str) and v for v in prefix):
                raise ValueError
            argv = [*prefix, *argv[1:]]
        except (ValueError, AttributeError, TypeError, OSError):
            raise ChannelError("configuration_error") from None
        if not argv or not all(isinstance(v, str) for v in argv):
            raise ChannelError("configuration_error")
        executable = shutil.which(argv[0]) or argv[0]
        if executable.lower().endswith((".cmd", ".bat")):
            raise ChannelError("native_launcher_required")
        argv = [executable, *argv[1:]]
        flags = popen_isolation_kwargs()
        try:
            check_execution()
            process = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                shell=False,
                env=env,
                **flags,
            )
        except FileNotFoundError:
            raise ChannelError("dependency_missing") from None
        except OSError:
            raise ChannelError("dependency_unavailable") from None
        job = None
        if os.name == "nt" and hasattr(process, "_handle"):
            try:
                job = _WindowsJob(process)
            except OSError:
                kill_process_tree(process.pid)
                process.wait(timeout=3)
                process.stdout.close()
                raise ChannelError("resource_control_unavailable") from None
        chunks: queue.Queue[bytes] = queue.Queue()
        overflow = threading.Event()
        done = threading.Event()

        def read():
            size = 0
            try:
                while True:
                    chunk = process.stdout.read(16384)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        overflow.set()
                        break
                    chunks.put(chunk)
            finally:
                done.set()

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        try:
            while not done.wait(0.1) or process.poll() is None:
                check_execution()
                if overflow.is_set():
                    raise ChannelError("output_limit")
                if time.monotonic() >= deadline:
                    raise ChannelError("timeout")
            if overflow.is_set():
                raise ChannelError("output_limit")
            output = b"".join(chunks.get_nowait() for _ in range(chunks.qsize())).decode("utf-8", errors="replace")
            if process.wait():
                raise ChannelError(classify_failure(output) or "upstream_error")
            return output
        finally:
            if job:
                job.close()
            elif process.poll() is None:
                kill_process_tree(process.pid)
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
            reader.join(timeout=1)
            process.stdout.close()


class _WindowsJob:
    """The OS retains descendants after the root exits and kills them on close."""

    def __init__(self, process):
        import ctypes
        from ctypes import wintypes

        size = ctypes.c_size_t

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_longlong),
                ("job_time", ctypes.c_longlong),
                ("flags", wintypes.DWORD),
                ("min_working_set", size),
                ("max_working_set", size),
                ("active_limit", wintypes.DWORD),
                ("affinity", size),
                ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class IOCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimits),
                ("io", IOCounters),
                ("process_memory", size),
                ("job_memory", size),
                ("peak_process", size),
                ("peak_job", size),
            ]

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
        api.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.api, self.handle = api, api.CreateJobObjectW(None, None)
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if not api.SetInformationJobObject(
            self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ) or not api.AssignProcessToJobObject(self.handle, int(process._handle)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


def classify_failure(output: str) -> str | None:
    text = output.lower()
    if "browser_session_not_found" in text:
        return "auth_required"
    if any(
        s in text
        for s in (
            "auth_expired",
            "auth_required",
            "not_authenticated",
            "authrequired",
            "authentication required",
            "login required",
            "need login",
            "requires login",
            "not logged in",
            "请登录",
            '"logged_in": false',
        )
    ):
        return "auth_required"
    if any(
        s in text
        for s in ("environment_risk", "account_risk", "security_block", "captcha required", "验证码", "风控")
    ):
        return "account_risk"
    if any(s in text for s in ("rate_limit", "free mcp rate limit", "too many requests", "http 429", "频率限制")):
        return "rate_limited"
    if "browser_connect" in text or "unknown mcp server" in text:
        return "configuration_required"
    if "failed to fetch" in text or "econnrefused" in text:
        return "network"
    return None


class ExecutionBudget:
    def __init__(self, deadline: float, max_calls: int):
        self.deadline, self.max_calls, self.used = deadline, max_calls, 0
        self.attempt_deadline = None
        self.attempt_max_calls = None

    def remaining(self):
        check_execution()
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ChannelError("budget_exceeded")
        if self.attempt_deadline is not None:
            remaining = min(remaining, self.attempt_deadline - time.monotonic())
            if remaining <= 0:
                raise ChannelError("timeout")
        return remaining

    def take(self):
        remaining = self.remaining()
        if self.used >= self.max_calls:
            raise ChannelError("budget_exceeded")
        if self.attempt_max_calls is not None and self.used >= self.attempt_max_calls:
            raise ChannelError("backend_share_exhausted")
        self.used += 1
        return remaining
