"""Exercise refill routing and resolution pressure through actual search and HTTP boundaries."""
import asyncio
from collections import Counter
from unittest.mock import AsyncMock

import httpx
import pytest

from app import wide_web_crawler as web
from app.adaptive_concurrency import AdaptiveConcurrencyRegistry
from app.crawl_cache import CrawlCache


QUESTION = "cluster latency protocol"


def crawler(monkeypatch, names, limit):
    monkeypatch.setattr(web, "refresh_kill_switches", AsyncMock())
    task = web.WideWebCrawler(engines=names, max_per_domain=16, max_waves=3,
                               fetch_concurrency=12, search_concurrency=12,
                               cache=CrawlCache(enable_disk=False), max_total_requests=limit,
                               registry=AdaptiveConcurrencyRegistry())
    task.retain_reads(set(), Counter(f"lab{i % 90}.org" for i in range(174)))
    return task


def lead(name, host, wave, i=0):
    return web._make_lead(raw_url=f"https://{host}/paper/{i}", title=host, snippet=QUESTION,
                          engine=name, query=QUESTION, facet="academic", wave=wave)


def paper(host):
    sample = host.split(".")[0]
    return httpx.Response(200, html=f"<article>Cluster latency protocol measurements by {host}. " +
                          " ".join(f"{sample}flow{i} {sample}sample{i}." for i in range(30)) + "</article>")


@pytest.mark.asyncio
async def test_open_index_yields_a_slot_to_an_independent_publisher(monkeypatch):
    names = ["openaire", "doaj", "openalex", "semantic_scholar", "usenix",
             "arxiv", "hn_references", "msresearch", "crossref"]
    task = crawler(monkeypatch, names, 8)
    for _ in range(3):
        task.registry.record_engine_failure("openaire")
    dispatched = []

    def index(name):
        async def find(*args):
            dispatched.append(name)
            return [lead(name, "research.org", 1)] if name == "msresearch" else []
        return find

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: paper(req.url.host))) as client:
        result = await task.run_wave(
            wave=1, query=QUESTION, queries=[{"query": QUESTION, "facet": "academic"}],
            client=client, engine_overrides={name: index(name) for name in names},
            target_fetched_pages=66, target_discovered=120)
    assert [p.lead.domain for p in result.pages] == ["research.org"]
    assert len(dispatched) == 7 and "openaire" not in dispatched and "crossref" not in dispatched
    assert result.telemetry.requests_dispatched == 8


def temporary_dns():
    raise web.EgressSecurityError("egress_dns_resolution_failed") from TimeoutError()


@pytest.mark.asyncio
async def test_index_pressure_does_not_burn_the_next_wave_or_extra_requests(monkeypatch):
    names = ["msresearch", "doaj", "openalex", "semantic_scholar", "usenix", "arxiv", "hn_references"]
    task = crawler(monkeypatch, names, 21)
    inflight = 0

    def index(name):
        async def find(client, query, facet, wave, timeout):
            nonlocal inflight
            inflight += 1
            try:
                overloaded = inflight > 6
                await asyncio.sleep(0.02)
                if wave == 1 or overloaded:
                    temporary_dns()
                return [lead(name, f"result{names.index(name)}.org", wave)]
            finally:
                inflight -= 1
        return find

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: paper(req.url.host))) as client:
        for wave in (1, 2):
            await task.run_wave(
                wave=wave, query=QUESTION, queries=[{"query": QUESTION + str(wave), "facet": "academic"}],
                client=client, engine_overrides={name: index(name) for name in names},
                target_fetched_pages=66, target_discovered=120)
    assert len({p.lead.domain for p in task.all_pages}) == 7
    assert task.budget.provider_calls == 14 and task.budget.used == 21


@pytest.mark.asyncio
@pytest.mark.parametrize("outage", ["independent", "one_site", "blocked"])
async def test_dns_burst_preserves_new_domains_without_extra_requests(monkeypatch, outage):
    task = crawler(monkeypatch, ["fixture"], 39)
    inflight = 0
    peak = Counter()
    visited = []

    async def discover(client, query, facet, wave, timeout):
        return [lead("fixture", "one.org" if wave == 1 and outage == "one_site"
                     else f"paper{wave}lab{i}.org", wave, i) for i in range(12)]

    async def fetch(request):
        nonlocal inflight
        wave = task.last_wave
        visited.append(str(request.url))
        inflight += 1
        peak[wave] = max(peak[wave], inflight)
        try:
            overloaded = inflight > 8
            await asyncio.sleep(0.02)
            if wave == 1:
                if outage == "blocked":
                    raise web.EgressSecurityError("egress_non_public_ip_blocked")
                temporary_dns()
            if outage == "independent" and wave == 2 and overloaded:
                temporary_dns()
            return paper(request.url.host)
        finally:
            inflight -= 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
        async def run(wave):
            return await task.run_wave(
                wave=wave, query=QUESTION, queries=[QUESTION + f" batch{wave}"],
                target_fetched_pages=66, target_discovered=120, client=client,
                engine_overrides={"fixture": discover})

        first = await run(1)
        second = await run(2)
        third = await run(3)
    assert not first.pages
    assert len({p.lead.domain for p in second.pages}) == 12
    assert peak[2] <= 8 if outage == "independent" else peak[2] == 12
    assert peak[3] > peak[2] if outage == "independent" else peak[3] == 12
    assert len(visited) == len(set(visited)) == 36
    assert third.telemetry.requests_dispatched == 39


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup", [False, True])
async def test_early_repeated_results_cannot_fill_index_before_independent_sites(monkeypatch, lookup):
    task = crawler(monkeypatch, ["fixture"], 14)

    async def discover(client, query, facet, wave, timeout):
        if query.endswith("first"):
            results = [lead("fixture", "catalog.org", wave, i) for i in range(40)]
            if lookup:
                for entry in results:
                    entry.facet = "publication_lookup"
            return results
        await asyncio.sleep(0.02)
        return [lead("fixture", f"paper2lab{i}.org", wave) for i in range(10)]

    def fetch(request):
        if request.url.host == "catalog.org":
            return httpx.Response(404)
        return paper(request.url.host)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
        result = await task.run_wave(
            wave=1, query=QUESTION, queries=[QUESTION + " first", QUESTION + " last"],
            target_fetched_pages=66, target_discovered=12, client=client,
            engine_overrides={"fixture": discover})
    assert len({p.lead.domain for p in result.pages}) == (0 if lookup else 10)
    assert len(result.leads) == 12
    assert result.telemetry.requests_dispatched == 14
