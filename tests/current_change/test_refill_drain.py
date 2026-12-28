"""Use standby pages after new sites when discovery ends before the wave limit."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app import wide_web_crawler as web
from app.agents import search
from app.crawl_cache import CrawlCache
from test_source_diversity import _article


def refill(monkeypatch, hosts, cap, *, remaining=2, requests=12, transient=False):
    monkeypatch.setattr(search, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(web, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(search.SearchAgent, "_check_wide_web_control", staticmethod(lambda **kw: None))
    context = SimpleNamespace(target_fetched_pages=240, crawl_waves=6, target_discovered_urls=2400,
                              queries_per_wave=1, max_per_domain=4, fetch_concurrency=1)
    crawler = web.WideWebCrawler(engines=["fixture"], max_waves=6, max_per_domain=4,
                                 cache=CrawlCache(enable_disk=False), max_total_requests=requests,
                                 fetch_concurrency=1)
    known = {f"lab{i}.org": 3 for i in range(78)}
    known["saturated.org"] = 4
    crawler.retain_reads(set(), known)
    visits = []

    async def provider(*args):
        wave = crawler.last_wave
        return [web._make_lead(raw_url=f"https://{host}/article/{wave}/{i}", title="RDMA", snippet="",
                               engine="fixture", query="RDMA", wave=wave, facet="general")
                for i, host in enumerate(hosts.get(wave, []))]

    async def fetch(request):
        host = request.url.host
        visits.append((crawler.last_wave, host))
        if transient and host == "new.org" and visits.count((crawler.last_wave, host)) == 1:
            raise httpx.ReadTimeout("temporary")
        return _article(host)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            original = crawler.run_wave

            async def collect(**kwargs):
                return await original(**kwargs, client=client, engine_overrides={"fixture": provider})

            crawler.run_wave = collect
            return await search.SearchAgent().execute_wide_web_research_async(
                "RDMA datacenter congestion", scope_contract=context, target_fetched_pages=remaining,
                target_discovered_urls=cap, crawler=crawler,
                seed_queries=["RDMA site results", "RDMA followup findings"])

    output = asyncio.run(run())
    assert output["discovered_urls_count"] <= cap
    assert output["requests_dispatched"] <= requests
    return output, visits


@pytest.mark.parametrize("transient", [False, True])
def test_discovery_cap_reuses_standbys_after_unrepresented_site(monkeypatch, transient):
    out, visits = refill(monkeypatch, {1: ["saturated.org", "lab0.org", "new.org"]}, 2, transient=transient)
    assert out["waves_completed"] == 1
    assert out["fetched_pages_count"] == 2
    assert visits == [(1, "new.org")] * (2 if transient else 1) + [(1, "lab0.org")]


@pytest.mark.parametrize("count", [1, 40])
def test_standby_waits_while_global_discovery_remains(monkeypatch, count):
    hosts = {1: [f"lab{i}.org" for i in range(count)], 2: ["new.org"]}
    out, visits = refill(monkeypatch, hosts, max(2, count + 1), remaining=1)
    assert out["fetched_pages_count"] == 1
    assert visits == [(2, "new.org")]


def test_exhausted_network_allowance_does_not_authorize_a_standby(monkeypatch):
    out, visits = refill(monkeypatch, {1: ["lab0.org", "new.org"]}, 2, requests=2)
    assert out["fetched_pages_count"] == 1
    assert visits == [(1, "new.org")]


@pytest.mark.parametrize("failures,limit,early", [(100, 12, True), (0, 12, False), (100, 6, False)])
def test_last_two_reads_can_reach_healthy_sites_past_six_slow_hosts(monkeypatch, failures, limit, early):
    """Two useful origins should not sit behind six slow ones after repeated failed waves."""
    monkeypatch.setattr(web, "refresh_kill_switches", AsyncMock())
    visited = []
    blocked = asyncio.Event()
    healthy = asyncio.Event()
    release = asyncio.Event()

    async def provider(*args):
        return [web._make_lead(raw_url=f"https://site{n}.org/paper", title="RDMA", snippet="",
                               engine="fixture", query="RDMA", wave=4, facet="general")
                for n in range(12)]

    async def fetch(request):
        visited.append(request.url.host)
        if len(visited) <= 6:
            if len(visited) == 6:
                blocked.set()
            await release.wait()
            return httpx.Response(404)
        if len(visited) >= 8:
            healthy.set()
        return _article(request.url.host)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            batch = asyncio.create_task(web.stream_wide_web_wave(
                ["RDMA"], "RDMA datacenter congestion", wave=4, max_waves=6,
                target_fetched_pages=2, target_discovered=12, fetch_concurrency=limit,
                already_fetched_domains={f"lab{i}.org": 2 for i in range(119)},
                prior_failed_count=failures, client=client, max_total_requests=13, cache=CrawlCache(enable_disk=False),
                engine_overrides={"fixture": provider}, engines=["fixture"]))
            await asyncio.wait_for(blocked.wait(), timeout=3)
            try:
                await asyncio.wait_for(healthy.wait(), timeout=1)
            except TimeoutError:
                pass
            served = healthy.is_set()
            release.set()
            return await batch, served

    result, served = asyncio.run(exercise())
    assert len({p.lead.domain for p in result.pages}) == len(result.pages) == 2
    assert len(visited) <= 12
    assert served is early
