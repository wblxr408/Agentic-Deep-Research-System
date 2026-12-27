"""The wide-web reader must retain TLS identity and reject unsafe DNS results."""
import asyncio
import json
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest

from app.channels import execution
from app.security import egress
from app.wide_web_crawler import _build_crawler_client, _pinned_get_bounded


def test_search_with_synthetic_dns_preserves_domain_and_checks_all_answers(monkeypatch):
    target = "api.openalex.org"
    url = f"https://{target}/works"
    sent = []
    answers = ["93.184.216.34"]

    async def send(_, request):
        sent.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(200, content=b'{"results": []}', request=request)

    monkeypatch.setattr(egress, "_resolve_host_ips", lambda *_: ["198.18.0.2"])
    monkeypatch.setattr(execution, "_research_dns", lambda host, deadline: list(answers))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)

    async def read():
        async with _build_crawler_client() as client:
            return await _pinned_get_bounded(client, url)

    try:
        result = asyncio.run(read())
    except egress.EgressSecurityError as exc:
        result = (exc.code,)
    assert result[0] == 200
    assert sent == [(answers[0], target, target)]
    answers.append("127.0.0.1")
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(read())
    assert len(sent) == 1
    monkeypatch.setattr(egress, "_resolve_host_ips", lambda *_: ["198.18.0.2", "192.168.1.2"])
    answers.pop()
    with pytest.raises(egress.EgressSecurityError):
        asyncio.run(read())
    assert len(sent) == 1


def _dns_reader(monkeypatch, host):
    state = SimpleNamespace(system=["198.19.0.11"], checks=[], queries=[], delay=0, error=None,
                            records=[{"type": 1, "TTL": 30, "name": host+".", "data": "93.184.216.34"}])

    def local(name, port):
        state.checks.append(name)
        return list(state.system)

    class Resolver:
        def __init__(self, domain, address, timeout):
            assert (domain, address) == ("dns.google", "8.8.8.8")

        def request(self, method, path, headers):
            state.queries.append(path)
            if state.delay:
                time.sleep(state.delay)
            if state.error:
                raise state.error

        def getresponse(self):
            data = {"Status": 0, "Question": [{"name": host+".", "type": 1}], "Answer": state.records}
            return SimpleNamespace(status=200, read=lambda n: json.dumps(data).encode())

        def close(self):
            pass

    monkeypatch.setenv("ADRS_PUBLIC_RESEARCH_DNS", "google")
    monkeypatch.setattr(egress, "_resolve_host_ips", local)
    monkeypatch.setattr(execution, "_PinnedHTTPS", Resolver)
    state.read = lambda: execution.public_url("https://"+host+"/research", resolve=True,
                                              deadline=execution.time.monotonic()+4)[1]
    return state


def test_simultaneous_pages_share_one_lookup_but_recheck_local_addresses(monkeypatch):
    dns = _dns_reader(monkeypatch, "parallel.example.org")
    dns.delay = 0.05
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: dns.read(), range(16)))
    assert results == [["93.184.216.34"]] * 16
    assert len(dns.queries) == 1 and len(dns.checks) == 16
    results[0].append("127.0.0.1")
    assert dns.read() == ["93.184.216.34"]
    dns.system.append("192.168.1.15")
    with pytest.raises(execution.ChannelError):
        dns.read()
    dns.system.pop()
    monkeypatch.delenv("ADRS_PUBLIC_RESEARCH_DNS")
    with pytest.raises(execution.ChannelError):
        dns.read()
    assert len(dns.queries) == 1


def test_public_address_follows_the_shortest_cname_ttl(monkeypatch):
    dns = _dns_reader(monkeypatch, "expiry.example.org")
    now = [10.0]
    monkeypatch.setattr(execution, "time", SimpleNamespace(monotonic=lambda: now[0]))
    dns.records[0]["name"] = "edge.example.org."
    dns.records.append({"type": 5, "TTL": 2, "name": "expiry.example.org.", "data": "edge.example.org."})
    assert dns.read() == ["93.184.216.34"]
    dns.records[0]["data"] = "1.1.1.1"
    now[0] += 1
    assert dns.read() == ["93.184.216.34"]
    now[0] += 1
    assert dns.read() == ["1.1.1.1"]


def test_unrelated_answers_and_tls_failures_never_seed_public_dns(monkeypatch):
    dns = _dns_reader(monkeypatch, "poison.example.org")
    dns.records.append({"type": 1, "TTL": 10, "name": "unrelated.example.org.", "data": "1.1.1.1"})
    with pytest.raises(execution.ChannelError):
        dns.read()
    dns.records[-1].update(name="poison.example.org.", data="10.1.2.3")
    with pytest.raises(execution.ChannelError):
        dns.read()
    dns.records.pop()
    dns.error = ssl.SSLCertVerificationError("bad certificate")
    with pytest.raises(execution.ChannelError):
        dns.read()
    dns.error = None
    assert dns.read() == ["93.184.216.34"]
    assert len(dns.queries) == 4


def test_cname_cycles_do_not_authorize_the_root_address(monkeypatch):
    dns = _dns_reader(monkeypatch, "cycle.example.org")
    dns.records.extend([
        {"type": 5, "TTL": 5, "name": "cycle.example.org.", "data": "edge.example.org."},
        {"type": 5, "TTL": 5, "name": "edge.example.org.", "data": "cycle.example.org."},
    ])
    with pytest.raises(execution.ChannelError):
        dns.read()

def test_project_config_works_without_the_test_driver_and_env_override_disables_it(monkeypatch, tmp_path):
    from app import config

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("ADRS_PUBLIC_RESEARCH_DNS=google\n", encoding="utf8")
    monkeypatch.delenv("ADRS_PUBLIC_RESEARCH_DNS", raising=False)
    monkeypatch.setattr(execution, "_lookup_research_dns", lambda host, deadline: (
        time.monotonic() + 30, ("93.184.216.34",)))
    monkeypatch.setattr(config, "get_settings", config.Settings)
    assert execution._research_dns("journal.university.edu", time.monotonic()+3) == ["93.184.216.34"]
    monkeypatch.setenv("ADRS_PUBLIC_RESEARCH_DNS", "")
    assert execution._research_dns("journal.university.edu", time.monotonic()+3) == []
