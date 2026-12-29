"""Incremental discovery must spend scarce slots on new evidence."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest

from app import wide_web_crawler as web
from app.agents import search
from app.crawl_cache import CrawlCache
from app.data_governance import read_identity


QUESTION = "比较数据中心网络中 RDMA 与 TCP 的拥塞控制、缓冲共享和遥测。"


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["full", "rate_limited"])
async def test_saturated_indexes_leave_room_for_an_eligible_publisher(monkeypatch, blocked):
    monkeypatch.setattr(web, "refresh_kill_switches", AsyncMock())
    names = ["openaire", "doaj", "openalex", "semantic_scholar", "usenix",
             "arxiv", "hn_references", "msresearch", "crossref"]
    crawler = web.WideWebCrawler(engines=names, max_per_domain=4, max_total_requests=12,
                                 cache=CrawlCache(enable_disk=False))
    crawler.retain_reads(set(), {**{f"lab{i}.org": 2 for i in range(106)},
                                 "usenix.org": 4 if blocked == "full" else 1})
    if blocked == "rate_limited":
        crawler.budget.throttled.add("openalex")
    used = []

    def index(name):
        async def find(client, query, facet, wave, timeout):
            used.append(name)
            if name != "msresearch":
                return []
            return [web._make_lead(raw_url="https://fresh.org/paper", title="RDMA datacenter congestion",
                                   snippet="", engine=name, query=query, wave=wave, facet=facet)]
        return find

    for name in names:
        monkeypatch.setitem(web._ENGINE_REGISTRY, name, index(name))
    async def fetch(request):
        return httpx.Response(200, html="<article>" + " ".join(
            f"Experiment {i} on RDMA datacenter congestion control and TCP buffers." for i in range(45))
            + "</article>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
        await crawler.run_wave(wave=2, query="RDMA datacenter congestion",
                               queries=[{"query": "RDMA", "facet": "academic"}],
                               target_discovered=8, target_fetched_pages=1, client=client)
    assert [page.lead.domain for page in crawler.all_pages] == ["fresh.org"]
    assert ("usenix" if blocked == "full" else "openalex") not in used
    assert len(used) <= 7 and "crossref" not in used


@pytest.mark.parametrize("old_result,requests,waves,expected", [
    (404, 8, 6, ["fresh.org"]),
    (200, 8, 6, ["old.org"]),
    (404, 2, 6, []),
    (404, 8, 1, []),
])
def test_prior_discovery_does_not_spend_final_fresh_slot(monkeypatch, old_result, requests, waves, expected):
    monkeypatch.setattr(web, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(search, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(search.SearchAgent, "_check_wide_web_control", staticmethod(lambda **kw: None))
    scope = NS(target_fetched_pages=240, target_discovered_urls=2400, fetch_concurrency=1,
               crawl_waves=waves, queries_per_wave=1, max_per_domain=4)
    crawler = web.WideWebCrawler(engines=["fixture"], max_waves=waves, max_per_domain=4,
                                 max_total_requests=requests, fetch_concurrency=1,
                                 cache=CrawlCache(enable_disk=False))
    crawler.retain_reads(set(), {f"host{i}.org": 2 for i in range(100)})
    crawler.prior_discovery_ids = {read_identity("https://old.org/article")}
    visited = []

    async def discover(*args):
        hosts = ["old.org"] if crawler.last_wave == 1 else ["fresh.org", "excess.org"]
        return [web._make_lead(raw_url=f"https://{host}/article", title="RDMA", snippet="",
                               engine="fixture", query="RDMA", wave=crawler.last_wave, facet="general")
                for host in hosts]

    async def fetch(request):
        host = request.url.host
        visited.append(host)
        return httpx.Response(old_result if host == "old.org" else 200, html="<article>" + " ".join(
            f"Observation {i} on RDMA datacenter congestion control and TCP buffers."
            for i in range(30)) + "</article>")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            original = crawler.run_wave

            async def collect(**kwargs):
                return await original(**kwargs, client=client, engine_overrides={"fixture": discover})

            crawler.run_wave = collect
            return await search.SearchAgent().execute_wide_web_research_async(
                "RDMA datacenter congestion", scope_contract=scope, crawler=crawler,
                target_fetched_pages=1, target_discovered_urls=1,
                seed_queries=["RDMA results", "RDMA followup"])

    result = asyncio.run(run())
    assert [p.lead.domain for p in result["crawl_result"].pages] == expected
    assert result["discovered_urls_count"] == int(expected == ["fresh.org"])
    assert result["telemetry"]["candidate_records"] == len(visited)
    assert result["requests_dispatched"] <= requests
    assert result["waves_completed"] <= waves
    assert "excess.org" not in visited


def test_large_followup_uses_independent_short_pairs_before_long_templates():
    terms = "DCTCP ICTCP MPTCP DCQCN ECMP PFC "
    pages = [NS(lead=NS(domain=host, title="Datacenter congestion control"),
                content=terms * 4 + (" XYZ XYZ upload secret https://private.org" if "lab.org" in host else ""))
             for host in ("one.lab.org", "two.lab.org", "other.org")]
    sent = set()
    paired = set()
    for _ in range(12):
        batch = search.SearchAgent._generate_followup_wave_queries(
            QUESTION, wave=3, all_pages=pages, telemetry={}, already_dispatched=sent,
            scope_contract={"target_fetched_pages": 240}, max_queries=12)
        assert len(batch) <= 12
        for row in batch:
            text = row["query"]
            assert text.casefold() not in sent
            assert "XYZ" not in text and "private.org" not in text
            if row["facet"] == "academic" and len(text.split()) == 2:
                term, anchor = text.split()
                if anchor in {"RDMA", "datacenter"}:
                    paired.add(term)
            sent.add(text.casefold())
        if "PFC" in paired or any(len(q["query"]) > 50 for q in batch):
            break
    assert "PFC" in paired
