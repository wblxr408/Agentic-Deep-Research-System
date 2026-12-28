"""Completion and diversity for the last few pages of a broad public search."""
import asyncio

import httpx

from app.agents.search import SearchAgent
from app.crawl_cache import CrawlCache
from app.wide_web_crawler import _make_lead, stream_wide_web_wave
from test_source_diversity import _article


def lead(host, seq=1):
    return _make_lead(raw_url=f"https://{host}/article/{seq}", title="RDMA", snippet="",
                      engine="fixture", query="RDMA", wave=1, facet="general")


def collect(items, fetch, *, remaining=2, known=92, previous=None, allowance=None, wave=2):
    async def provider(*args):
        return items

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(
                ["RDMA"], "RDMA datacenter congestion", wave=wave, max_waves=6,
                target_discovered=200, target_fetched_pages=remaining, engines=["fixture"],
                already_fetched_domains={f"lab{i}.org": 2 for i in range(known)},
                max_per_domain=16, fetch_concurrency=16, prior_leads=previous,
                engine_overrides={"fixture": provider}, client=client, max_total_requests=allowance,
                cache=CrawlCache(enable_disk=False))

    return asyncio.run(run())


def test_existing_sites_can_fill_failed_slots_in_this_wave_once_diversity_is_met():
    async def fetch(request):
        await asyncio.sleep(0.02)
        if request.url.host in {"lab0.org", "lab1.org"}:
            return httpx.Response(404)
        return _article(request.url.host)

    result = collect([lead(f"lab{i}.org") for i in range(4)], fetch)
    assert {p.lead.domain for p in result.pages} == {"lab2.org", "lab3.org"}


def test_final_two_slots_do_not_serialize_independent_failed_attempts():
    active = high = 0

    async def fetch(request):
        nonlocal high, active
        active += 1
        high = max(high, active)
        await asyncio.sleep(0.025)
        active -= 1
        return httpx.Response(404) if int(request.url.host[3:-4]) < 5 else _article(request.url.host)

    result = collect([lead(f"new{i}.org") for i in range(10)], fetch)
    assert 2 < high <= 16
    assert len(result.pages) == 2
    assert result.telemetry.requests_dispatched <= 11


def test_previous_standbys_can_fill_a_shortfall_without_an_additional_search_round():
    held = lead("lab0.org")
    held.status = "skipped"
    held.metadata["standby"] = True
    result = collect([lead("new.org")], lambda req: _article(req.url.host), previous=[held])
    assert {p.lead.domain for p in result.pages} == {"lab0.org", "new.org"}
    assert result.telemetry.discovered_total == 2


def test_known_sites_do_not_take_the_last_reserved_places_or_bypass_request_limits():
    visits = []

    async def fetch(request):
        visits.append(request.url.host)
        if request.url.host.startswith("new"):
            await asyncio.sleep(0.01)
        return _article(request.url.host)

    result = collect([lead(f"lab{i}.org") for i in range(8)] + [lead("new1.org"), lead("new2.org")],
                     fetch, known=79)
    assert any(p.lead.domain.startswith("new") for p in result.pages)
    visits.clear()
    result = collect([lead(f"lab{i}.org") for i in range(12)], fetch, allowance=3)
    assert len(visits) <= 2 and result.telemetry.requests_dispatched <= 3


def test_large_sweep_includes_short_implementation_queries_before_replanning():
    from app.query_scale import build_scope_contract
    from app.wide_web_crawler import WideWebCrawler

    question = "比较数据中心网络中 RDMA 和 TCP 的拥塞控制、交换机缓冲和遥测传输，检索上千网页"
    scope = build_scope_contract(question, explicit_tier="deep_web", explicit_source_cap=240)
    crawler = WideWebCrawler(engines=[], cache=CrawlCache(enable_disk=False))
    dispatched = []

    async def run_wave(**kwargs):
        dispatched.append(kwargs["queries"])

    crawler.run_wave = run_wave
    asyncio.run(SearchAgent.__new__(SearchAgent).execute_wide_web_research_async(
        question, scope_contract=scope, crawler=crawler))
    implementation = [row["query"] for batch in dispatched[:4] for row in batch
                      if row["facet"] in {"community_critiques", "official_docs"}]
    assert any("RDMA" in q and "congestion" in q for q in implementation)
    assert all(len(batch) <= 16 for batch in dispatched)
    terms = [q["query"].casefold() for batch in dispatched for q in batch]
    assert len(terms) == len(set(terms))


def test_different_index_spellings_for_network_subject_reach_the_first_search_plan():
    from app.query_scale import build_scope_contract
    from app.wide_web_crawler import WideWebCrawler

    question = "比较数据中心网络中 RDMA 和 TCP 的拥塞控制、交换机缓冲和遥测传输，检索上千网页"
    scope = build_scope_contract(question, explicit_tier="deep_web", explicit_source_cap=240)
    crawler = WideWebCrawler(engines=[], cache=CrawlCache(enable_disk=False))
    dispatched = []

    async def run_wave(**kwargs):
        dispatched.extend(row["query"].casefold() for row in kwargs["queries"] if row["facet"] == "academic")

    crawler.run_wave = run_wave
    asyncio.run(SearchAgent.__new__(SearchAgent).execute_wide_web_research_async(
        question, scope_contract=scope, crawler=crawler))
    assert {"datacenter networks", "data center networks", "rdma networks"} <= set(dispatched)


def test_replanning_gives_fresh_urls_priority_but_can_recover_a_prior_failure():
    from app.wide_web_crawler import WideWebCrawler
    from app.data_governance import read_identity

    async def provider(*args):
        return [lead("old.org"), lead("fresh.org")]

    async def run(budget):
        crawler = WideWebCrawler(engines=["fixture"], max_per_domain=16, max_waves=6,
                                 cache=CrawlCache(enable_disk=False), max_total_requests=budget,
                                 fetch_concurrency=1)
        crawler.retain_reads(set(), {f"host{i}.org": 2 for i in range(100)})
        crawler.prior_discovery_ids = {read_identity("https://old.org/article/1")}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: _article(req.url.host))) as client:
            result = await crawler.run_wave(wave=1, query="RDMA datacenter congestion", queries=["RDMA"],
                                            target_fetched_pages=2, target_discovered=48,
                                            client=client, engine_overrides={"fixture": provider})
        return {p.lead.domain for p in result.pages}

    assert asyncio.run(run(2)) == {"fresh.org"}
    assert asyncio.run(run(3)) == {"fresh.org", "old.org"}


def test_standbys_use_only_unreserved_slots_before_diversity_is_met():
    held = [lead(f"lab{i}.org") for i in range(4)]
    for item in held:
        item.status = "skipped"
        item.metadata["standby"] = True
    # 79 existing sites, one of the four places still reserved for site 80.
    result = collect([], lambda req: _article(req.url.host), known=79, remaining=4, previous=held)
    assert len(result.pages) == 3


def test_dated_supplement_does_not_count_old_urls_as_new_options():
    from app.wide_web_crawler import WideWebCrawler
    from app.data_governance import read_identity

    async def run(question):
        async def provider(client, query, *args, **kwargs):
            return ([lead("old.org"), lead("more.org")] if "2024" in query else [lead("fresh.org")])

        crawler = WideWebCrawler(engines=["openaire"], max_per_domain=16, max_waves=6,
                                 cache=CrawlCache(enable_disk=False), max_total_requests=3,
                                 fetch_concurrency=1)
        crawler.retain_reads(set(), {f"host{i}.org": 2 for i in range(100)})
        crawler.prior_discovery_ids = {read_identity(lead(domain).canonical_url) for domain in ("old.org", "more.org")}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: _article(req.url.host))) as client:
            return await crawler.run_wave(wave=3, query=question, queries=[{"query": "RDMA", "facet": "academic"}],
                                          target_fetched_pages=2, target_discovered=48,
                                          client=client, engine_overrides={"openaire": provider})

    query = "RDMA datacenter congestion 2024-2025"
    result = asyncio.run(run(query))
    assert [page.lead.domain for page in result.pages] == ["fresh.org"]
    strict = asyncio.run(run("Only search " + query))
    assert {p.lead.domain for p in strict.pages} == {"old.org", "more.org"}


def test_browsed_originals_use_discovery_slots_before_replanning(monkeypatch):
    from types import SimpleNamespace
    from test_wide_sweep_coverage import state, page
    from app.graph import compiler

    called = []

    async def sweep(self, query, **kwargs):
        called.append(kwargs.get("target_discovered_urls"))
        return dict(evidence=[], crawl_result=SimpleNamespace(pages=[], leads=[]),
                    fetched_pages_count=0, discovered_urls_count=0, waves_completed=1,
                    requests_dispatched=1, telemetry={})

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    current = state()
    current["query_understanding"]["scope_contract"].update(
        target_fetched_pages=240, target_discovered_urls=2400, crawl_waves=6)
    article = page("https://publisher.org/original").model_dump()
    article["source_backend"] = "pinned-http"
    article["acquisition"]["format"] = "html"
    current["collected_evidence"] = [article]
    current["wide_discoveries"] = {str(i): "other.org" for i in range(2399)}
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert not called
    assert result["crawl_telemetry"]["discovery_limit_reached"]
    assert len(result["wide_discoveries"]) == result["discovered_urls_count"] == 2400
    assert result["crawl_telemetry"]["discovered_domains"] == 2


def test_prior_results_cannot_crowd_out_new_work_at_the_discovery_ceiling():
    from app.data_governance import read_identity
    from app.wide_web_crawler import WideWebCrawler

    async def run():
        async def provider(*args):
            return [lead(h) for h in ("fresh.org", "old.org", "more.org", "another.org")]

        crawler = WideWebCrawler(engines=["fixture"], max_per_domain=16, max_waves=6,
                                 cache=CrawlCache(enable_disk=False), max_total_requests=3)
        crawler.retain_reads(set(), {f"host{i}.org": 2 for i in range(100)})
        crawler.prior_discovery_ids = {read_identity(lead(domain).canonical_url) for domain in ("old.org", "more.org")}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: _article(req.url.host))) as client:
            return await crawler.run_wave(wave=1, query="RDMA datacenter congestion", queries=["RDMA"],
                                          target_fetched_pages=2, target_discovered=2,
                                          client=client, engine_overrides={"fixture": provider})

    assert {item.lead.domain for item in asyncio.run(run()).pages} == {"fresh.org", "another.org"}


def test_independent_paper_downloads_progress_while_a_publisher_is_waiting():
    from test_thousand_landing import _landing, _pdf

    active = high = 0
    downloading = set()
    overlap = []

    async def get(request):
        nonlocal active, high
        site = request.url.host
        if not request.url.path.endswith(".pdf"):
            n = int(site[3:-4])
            return _landing(f"https://journal{n // 2}.org/{n}.pdf")
        if site in downloading:
            overlap.append(site)
        downloading.add(site)
        active += 1
        high = max(high, active)
        await asyncio.sleep(0.05)
        active -= 1
        downloading.discard(site)
        return _pdf()

    result = collect([lead(f"lab{i}.org") for i in range(6)], get, remaining=6)
    # All publication copies have identical text, so only one is accepted.
    assert len(result.pages) == 1 and result.pages[0].lead.domain.startswith("journal")
    assert not overlap and high == 2
    assert result.telemetry.requests_dispatched <= 13


def test_transient_retry_runs_alongside_the_next_wave_without_double_discovery():
    visits = []

    def fetch(request):
        visits.append(request.url.host)
        if len(visits) == 1:
            raise httpx.ReadTimeout("lag")
        return _article(request.url.host)

    first = collect([lead("slow.org")], fetch, known=79, remaining=4)
    assert visits == ["slow.org"]
    assert not first.pages and len(first.failed_urls) == 1
    second = collect([lead("novel.org")], fetch, known=79, remaining=4, wave=3, previous=first.leads)
    assert {page.lead.domain for page in second.pages} == {"slow.org", "novel.org"}
    assert visits.count("slow.org") == 2
    assert second.telemetry.discovered_total == 2
