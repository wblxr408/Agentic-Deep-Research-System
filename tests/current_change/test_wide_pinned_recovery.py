"""Offline request boundaries for recovery in the public research reader."""
import asyncio
import socket
import ssl
import time

import httpx
import pytest

from app.channels import execution
from app.security import egress
from app.wide_web_crawler import _build_crawler_client, _pinned_get_bounded


HOST = "journal.example.org"
URL = f"https://{HOST}/research?year=2025"
V4 = "93.184.216.34"
V6 = "2606:4700:4700::1111"


@pytest.fixture
def network(monkeypatch):
    monkeypatch.setenv("ADRS_PUBLIC_RESEARCH_DNS", "google")
    monkeypatch.setattr(execution, "_DNS_CACHE", {})
    state = {"system": [V6, "2606:4700:4700::1001", V4], "public": [V4],
             "lookups": [], "queries": [], "attempts": [], "outcomes": []}

    def system(host, port, **kwargs):
        state["lookups"].append(host)
        if isinstance(state["system"], int):
            raise socket.gaierror(state["system"], "resolver unavailable")
        return [(None, None, None, None, (ip, port)) for ip in state["system"]]

    def public(host, deadline):
        state["queries"].append(host)
        return time.monotonic() + 30, tuple(state["public"])

    async def send(_, request):
        state["attempts"].append(request)
        result = state["outcomes"].pop(0) if state["outcomes"] else 200
        if isinstance(result, Exception):
            raise result
        if isinstance(result, str):
            return httpx.Response(302, headers={"location": result}, request=request)
        return httpx.Response(result, content=b"research content", request=request)

    monkeypatch.setattr(socket, "getaddrinfo", system)
    monkeypatch.setattr(execution, "_lookup_research_dns", public)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return state


async def read(**kwargs):
    async with _build_crawler_client() as client:
        return await _pinned_get_bounded(client, URL, **kwargs)


def test_resolver_unavailable_uses_only_the_public_hostname(network):
    network["system"] = socket.EAI_AGAIN
    try:
        outcome = asyncio.run(read())
    except egress.EgressSecurityError as exc:
        outcome = (exc.code,)
    assert outcome[:1] == (200,)
    assert network["queries"] == [HOST]
    assert [r.url.host for r in network["attempts"]] == [V4]


@pytest.mark.parametrize("failure", [httpx.ConnectTimeout, httpx.ConnectError])
def test_connect_failure_switches_family_without_new_resolution(network, failure):
    network["outcomes"] = [failure("cannot connect")]
    try:
        outcome = asyncio.run(read(timeout=5))
    except httpx.TransportError as exc:
        outcome = (type(exc).__name__,)
    assert outcome[:4] == (200, URL, "", b"research content")
    assert network["lookups"] == [HOST]
    first, second = network["attempts"]
    assert [first.url.host, second.url.host] == [V6, V4]
    for attempt in (first, second):
        assert attempt.headers["host"] == attempt.extensions["sni_hostname"] == HOST
        assert attempt.url.raw_path == b"/research?year=2025"
    assert 0 < first.extensions["timeout"]["connect"] <= 2.5
    assert 0 < second.extensions["timeout"]["connect"] <= 5


def test_retry_once_and_preserve_final_failure(network):
    network["system"] = [V4, "1.1.1.1", "1.0.0.1"]
    network["outcomes"] = [httpx.ConnectError("failed"), httpx.ConnectTimeout("failed")]
    with pytest.raises(httpx.ConnectTimeout):
        asyncio.run(read())
    assert [r.url.host for r in network["attempts"]] == [V4, "1.1.1.1"]


def test_mixed_answers_block_every_address_and_redirect(network):
    network["system"] = socket.EAI_AGAIN
    network["public"].append("::ffff:127.0.0.1")
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(read())
    assert network["attempts"] == []
    network["system"] = [V4, "10.0.0.1"]
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(read())
    assert network["attempts"] == []
    network["system"] = [V4, V6]
    network["outcomes"] = [httpx.ConnectError("cannot connect"), "https://127.0.0.1/"]
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(read())
    assert [r.url.host for r in network["attempts"]] == [V4, V6]


@pytest.mark.parametrize("kind", ["disabled", "ordinary", "post", "body", "headers", "cookie",
                                  "signed", "plain", "custom_port", "custom_host"])
def test_only_explicit_unsigned_public_research_get_recovers(network, monkeypatch, kind):
    if kind == "disabled":
        monkeypatch.setenv("ADRS_PUBLIC_RESEARCH_DNS", "")
    options = {"headers": {"headers": {"X-API-KEY": "private"}},
               "cookie": {"headers": {"Cookie": "private"}},
               "custom_host": {"headers": {"Host": "other.example.org"}},
               "body": {"content": b"request body"}}.get(kind, {})
    url = {"plain": f"http://{HOST}/", "custom_port": f"https://{HOST}:444/",
           "signed": URL + "&access_token=private"}.get(kind, URL)

    async def fetch():
        client = egress.create_pinned_async_client() if kind == "ordinary" else _build_crawler_client()
        async with client:
            return await client.request("POST" if kind == "post" else "GET", url, **options)

    network["system"] = socket.EAI_AGAIN
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(fetch())
    assert network["queries"] == []
    network["system"] = [V4, V6]
    network["outcomes"] = [httpx.ConnectError("no connection")]
    with pytest.raises(httpx.ConnectError):
        asyncio.run(fetch())
    assert len(network["attempts"]) == 1


def test_no_retry_on_http_tls_or_post_connect_errors(network):
    bad_cert = httpx.ConnectError("TLS handshake")
    bad_cert.__cause__ = ssl.SSLCertVerificationError("mismatch")
    network["outcomes"] = [429, bad_cert, httpx.ReadTimeout("read")]
    assert asyncio.run(read())[0] == 429
    with pytest.raises(httpx.ConnectError):
        asyncio.run(read())
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(read())
    assert len(network["attempts"]) == 3


def test_negative_dns_answer_never_disclosed(network):
    network["system"] = socket.EAI_NONAME
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(read())
    assert network["queries"] == network["attempts"] == []


def test_anonymous_channel_honors_dns_opt_in_and_reserves_one_request(network, monkeypatch):
    network["system"] = socket.EAI_AGAIN
    admissions = []

    class Stopped(Exception):
        pass

    def stop_before_connect():
        admissions.append(HOST)
        raise Stopped

    reader = execution.HttpReader()
    with pytest.raises(execution.ChannelError) as denied:
        reader.get_github("https://api.github.com/repos/user/repo", on_request=stop_before_connect)
    assert network["queries"] == admissions == []
    assert denied.value.category == "network"
    with pytest.raises(Stopped):
        reader.get(URL, on_request=stop_before_connect)
    assert network["queries"] == admissions == [HOST]
    monkeypatch.setenv("ADRS_PUBLIC_RESEARCH_DNS", "")
    with pytest.raises(execution.ChannelError):
        reader.get(URL, on_request=stop_before_connect)
    assert network["queries"] == admissions == [HOST]


def test_shared_edge_never_reuses_another_sites_tls(monkeypatch):
    from httpcore._backends.auto import AutoBackend

    handshakes = []

    class Stream:
        def get_extra_info(self, name):
            return None

        async def start_tls(self, ssl_context, server_hostname, timeout):
            assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
            self.identity = server_hostname.encode()
            handshakes.append(server_hostname)
            return self

        async def read(self, max_bytes, timeout):
            return b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(self.identity), self.identity)

        async def write(self, buffer, timeout):
            pass

        async def aclose(self):
            pass

    async def connect(_, host, port, **kwargs):
        assert (host, port) == (V4, 443)
        return Stream()

    async def fetch():
        async with _build_crawler_client() as client:
            return [(await client.get("https://" + host + "/article")).text
                    for host in [HOST, HOST, "other.example.org", HOST]]

    monkeypatch.setenv("ADRS_PUBLIC_RESEARCH_DNS", "google")
    monkeypatch.setattr(egress, "_resolve_host_ips", lambda host, port: [V4])
    monkeypatch.setattr(AutoBackend, "connect_tcp", connect)
    assert asyncio.run(fetch()) == [HOST, HOST, "other.example.org", HOST]
    assert handshakes == [HOST, "other.example.org"]
