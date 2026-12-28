"""Publications found via a later index must respect real reads and site ceilings."""

import asyncio

import httpx

from app.crawl_cache import CrawlCache
from app.wide_web_crawler import WideWebCrawler, _make_lead, stream_wide_web_wave


QUESTION = "RDMA datacenter congestion"
PDF = "https://texts.university.ac.uk/results.pdf"


def _pdf():
    import pymupdf

    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_textbox((55, 55, 545, 740),
                            "We measured changes in RDMA datacenter congestion after deployment. " * 20)
        return httpx.Response(200, content=pdf.tobytes(), headers={"Content-Type": "application/pdf"})


def _landing(url):
    return httpx.Response(200, html=f'<meta name="citation_pdf_url" content="{url}"><h2>Abstract</h2>')


def test_failed_discovery_does_not_hide_a_later_original_or_allow_two_reads():
    visits = []

    def get(request):
        visits.append(str(request.url))
        if str(request.url) == PDF:
            if visits.count(PDF) == 1:
                return httpx.Response(200, content=b"%PDF-incomplete", headers={"Content-Type": "application/pdf"})
            return _pdf()
        return _landing(PDF)

    async def search(client, query, facet, wave, timeout):
        url = PDF if wave == 1 else f"https://publisher.org/article/{wave}"
        return [_make_lead(raw_url=url, title=f"RDMA {wave}", snippet="", engine="fixture",
                           query=query, wave=wave, facet=facet)]

    async def run():
        crawler = WideWebCrawler(engines=["fixture"], max_waves=3, max_per_domain=3,
                                 cache=CrawlCache(enable_disk=False))
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as client:
            for wave in (1, 2, 3):
                result = await crawler.run_wave(
                    query=QUESTION, queries=[f"RDMA measurements {wave}"], wave=wave,
                    target_discovered=10, target_fetched_pages=3, client=client,
                    engine_overrides={"fixture": search})
                if wave == 1:
                    assert not result.pages and result.failed_urls[PDF] == "pdf_incomplete_or_invalid"
            return result

    result = asyncio.run(run())
    assert [page.lead.canonical_url for page in result.pages] == [PDF]
    assert result.pages[0].lead.metadata["landing_url"] == "https://publisher.org/article/2"
    assert visits == [PDF, "https://publisher.org/article/2", PDF, "https://publisher.org/article/3"]
    assert PDF not in result.failed_urls and result.telemetry.failed_total == 0
    assert result.wave_summaries[0]["failed_total"] == 1


def test_saturated_pdf_site_is_checked_before_spending_another_download():
    visits = []

    def get(request):
        visits.append(str(request.url))
        if request.url.host == "publisher.org":
            return _landing(PDF)
        if request.url.host == "archive.org":
            return _landing("https://127.0.0.1/paper.pdf")
        return _pdf()

    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url=f"https://{host}/record", title="RDMA", snippet="",
                           engine="fixture", query=query, wave=wave, facet=facet)
                for host in ("publisher.org", "archive.org")]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as client:
            return await stream_wide_web_wave(
                ["RDMA"], QUESTION, max_per_domain=1, already_fetched_domains={"lab.university.ac.uk": 1},
                engines=["fixture"], engine_overrides={"fixture": search}, client=client,
                cache=CrawlCache(enable_disk=False), max_total_requests=5)

    result = asyncio.run(run())
    assert not result.pages
    assert sorted(visits) == ["https://archive.org/record", "https://publisher.org/record"]
    assert result.telemetry.requests_dispatched == 3


def test_saturated_single_site_searches_leave_the_shared_budget_for_open_repositories():
    visits = []

    def get(request):
        visits.append(request.url.host)
        if request.url.host == "api.openaire.eu":
            return httpx.Response(200, json={"results": [{
                "mainTitle": "RDMA datacenter congestion",
                "instances": [{"accessRight": {"label": "OPEN"}, "urls": [PDF]}],
            }]})
        if str(request.url) == PDF:
            return _pdf()
        return httpx.Response(200, html="No more results")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as client:
            return await stream_wide_web_wave(
                [{"query": "RDMA 2024-2025", "facet": "network_programs"},
                 {"query": "RDMA congestion", "facet": "academic"}],
                QUESTION, wave=2, max_waves=2, max_per_domain=1,
                already_fetched_domains={"files.usenix.org": 1, "arxiv.org": 1, "conferences.sigcomm.org": 1},
                engines=["nsdi", "apnet", "usenix", "arxiv", "openaire"], client=client,
                cache=CrawlCache(enable_disk=False), max_total_requests=2)

    result = asyncio.run(run())
    assert visits == ["api.openaire.eu", "texts.university.ac.uk"]
    assert [p.lead.canonical_url for p in result.pages] == [PDF]


def test_single_site_optimization_does_not_apply_to_overridden_search_engines():
    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url=PDF, title=QUESTION, snippet="", engine="usenix",
                           query=query, wave=wave, facet=facet)]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: _pdf())) as client:
            return await stream_wide_web_wave(
                [{"query": "RDMA", "facet": "academic"}], QUESTION, max_per_domain=1,
                already_fetched_domains={"usenix.org": 1}, engines=["usenix"],
                engine_overrides={"usenix": search}, client=client, cache=CrawlCache(enable_disk=False))

    assert [p.lead.canonical_url for p in asyncio.run(run()).pages] == [PDF]


def test_single_site_engines_still_search_when_partly_filled():
    visits = []

    def get(request):
        visits.append(request.url.host)
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, text="""
                <feed xmlns="http://www.w3.org/2005/Atom"><entry>
                  <id>https://arxiv.org/abs/2401.12345</id>
                  <title>RDMA datacenter congestion</title>
                </entry></feed>""")
        if request.url.host == "arxiv.org":
            return _pdf()
        return httpx.Response(200, html="<article>No matching articles.</article>")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as client:
            return await stream_wide_web_wave(
                [{"query": "RDMA 2024-2024", "facet": "network_programs"},
                 {"query": "RDMA congestion", "facet": "academic"}],
                QUESTION, wave=2, max_waves=2, max_per_domain=2,
                already_fetched_domains={"files.usenix.org": 1, "arxiv.org": 1, "conferences.sigcomm.org": 1},
                engines=["nsdi", "apnet", "usenix", "arxiv"], client=client, cache=CrawlCache(enable_disk=False))

    result = asyncio.run(run())
    assert sorted(visits) == ["arxiv.org", "conferences.sigcomm.org", "export.arxiv.org",
                              "www.usenix.org", "www.usenix.org"]
    assert [p.lead.canonical_url for p in result.pages] == ["https://arxiv.org/pdf/2401.12345"]


def test_late_index_fallback_depends_on_missing_pages_and_fresh_links_not_only_site_count():
    old = "https://archive0.org/previous.pdf"
    terms = []

    async def run(*, strict=False, wave=3, cap=3, remaining=50, fresh=False, previous=120):
        terms.clear()

        def get(request):
            if request.url.host != "api.openaire.eu":
                return _pdf()
            params = request.url.params
            dated = "fromPublicationYear:2024" in params["filter"]
            terms.append((params["search"], dated))
            url = PDF if fresh or not dated else old
            return httpx.Response(200, json={"results": [
                {"mainTitle": QUESTION, "instances": [{"accessRight": {"label": "OPEN"}, "urls": [url]}]}
            ]})

        question = ("仅检索 " if strict else "") + "2024-2025 年数据中心网络 RDMA 的拥塞控制"
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as client:
            return await stream_wide_web_wave(
                [{"query": "RDMA", "facet": "academic"}], question, wave=wave, max_waves=6,
                target_discovered=600, target_fetched_pages=remaining, max_per_domain=10,
                existing_canonical_urls={old}, already_fetched_domains={f"archive{i}.org": 1 for i in range(previous)},
                engines=["openaire"], client=client, cache=CrawlCache(enable_disk=False), max_total_requests=cap)

    result = asyncio.run(run())
    assert [p.lead.canonical_url for p in result.pages] == [PDF]
    assert terms == [("RDMA", True), ("RDMA", False)]
    for kwargs in ({"strict": True}, {"wave": 2}, {"cap": 2}, {"previous": 90, "remaining": 30}):
        assert not asyncio.run(run(**kwargs)).pages
        assert terms == [("RDMA", True)]
    assert len(asyncio.run(run(remaining=1, fresh=True)).pages) == 1
    assert terms == [("RDMA", True)]
