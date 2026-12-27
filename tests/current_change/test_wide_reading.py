"""Observed failures in the deep web discovery and reading path."""
import asyncio
import httpx

from app.agents.search import SearchAgent
from app.crawl_cache import CrawlCache
from app.wide_web_crawler import _make_lead, stream_wide_web_wave

QUESTION = ("比较数据中心网络 RDMA 和 TCP 的拥塞控制及交换机缓冲共享，核实 Reverie、InvisiFlow 发表归属。"
            "提供有原文依据的部署建议和数值对照，覆盖机构、会议资料和真实测试。" * 3)


def test_query_plan_separates_paper_names_from_instructions():
    items = SearchAgent._build_initial_wide_web_queries(
        QUESTION, seed_queries=[QUESTION, "Reverie RDMA TCP datacenter congestion control paper 2024 affiliation",
                                "InvisiFlow in-band network telemetry 2025 affiliation authors conference"],
        queries_per_wave=14)
    assert all(len(i["query"]) <= 100 for i in items)
    for name in ("Reverie", "InvisiFlow"):
        assert any(name in i["query"] and len(i["query"].split()) <= 5 for i in items)


def test_deep_read_excludes_waiting_pages_title_collisions_and_snippets():
    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url=f"https://origin{i}.org/article", title=title,
                           snippet="The authors discuss RDMA congestion control and switch buffers." * 3,
                           engine="fixture", query=query, wave=wave, facet=facet)
                for i, title in enumerate(["Reverie Adjustable Beds", "RDMA congestion control",
                                           "RDMA switch buffers", "RDMA network measurements"])]
    def fetch(request):
        i = int(request.url.host[6])
        text = ["Reverie manufactures adjustable beds and premium custom mattresses. " * 12,
                "RDMA networks are processing the request. " * 20, "",
                "We measure RDMA congestion control for datacenter networks with TCP cross traffic. " * 15][i]
        return httpx.Response(202 if i == 1 else 200, text=text)

    async def crawl():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(
                ["RDMA congestion control"], QUESTION, wave=1, max_waves=2,
                target_discovered=16, target_fetched_pages=4, engines=["fixture"],
                engine_overrides={"fixture": search}, client=client, cache=CrawlCache(enable_disk=False))
    result = asyncio.run(crawl())
    assert [p.lead.domain for p in result.pages] == ["origin3.org"]
    assert result.telemetry.fetched_total == 1
    assert result.telemetry.unique_domains == 1
    assert result.telemetry.failed_total >= 2

def test_named_paper_does_not_pull_in_an_unrelated_research_field():
    from app.web_focus import content_matches

    assert not content_matches(QUESTION, "Reverie", "Reverie navigation embodied visual language reasoning " * 120)
    assert not content_matches(QUESTION, "TCP", "Biocompatibility of TCP in hydroxyapatite scaffolds " * 140)
    assert content_matches(QUESTION, "TCP", "TCP congestion control and datacenter traffic management " * 40)
    assert content_matches(QUESTION, "InvisiFlow", "InvisiFlow enables silent transmission of network telemetry " * 80)

def test_paper_search_prefer_open_full_text_within_requested_years():
    from app.wide_web_crawler import _search_openalex
    calls = []
    def serve(request):
        calls.append(request.url.params)
        return httpx.Response(200, json={"results": []})
    async def search():
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            await _search_openalex(client, "switch buffer 2024-2025", "academic", 1, 5)
    asyncio.run(search())
    assert calls[0]["search"] == "switch buffer"
    assert {"has_pdf_url:true", "from_publication_date:2024-01-01",
            "to_publication_date:2025-12-31"}.issubset(calls[0]["filter"].split(","))


def test_one_slow_site_does_not_starve_other_origins():
    first_read = asyncio.Event()
    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url=url, title="", snippet="", engine="fixture",
                           query=query, wave=wave, facet=facet)
                for url in ("https://slow.org/a", "https://slow.org/b", "https://fast.org/c")]
    async def fetch(request):
        if request.url.host == "fast.org":
            first_read.set()
        if request.url.path == "/a":
            await asyncio.wait_for(first_read.wait(), timeout=0.3)
        return httpx.Response(200, text=("Related substantive evidence " + request.url.path * 6) * 30)
    async def crawl():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(
                ["test"], "test", wave=1, max_waves=1, target_discovered=10,
                target_fetched_pages=3, fetch_concurrency=2, per_domain_concurrency=1,
                engines=["fixture"], engine_overrides={"fixture": search},
                client=client, cache=CrawlCache(enable_disk=False))
    assert "https://slow.org/a" not in asyncio.run(crawl()).failed_urls


def test_publisher_landing_page_reads_the_original_and_records_its_location():
    import pymupdf as fitz
    doc = fitz.open()
    page = doc.new_page()
    page.insert_textbox(fitz.Rect(20, 20, 550, 790),
                        "Actual PDF measures RDMA congestion control for datacenter networks. " * 14)
    data = doc.tobytes()
    doc.close()
    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url="https://publisher.org/article", title="Network study", snippet="",
                           engine="usenix", query=query, wave=wave, facet=facet)]
    def fetch(request):
        if request.url.host == "author.org":
            return httpx.Response(200, content=data, headers={"content-type": "application/pdf"})
        return httpx.Response(200, html='<meta name="citation_pdf_url" content="https://author.org/paper.pdf">'
                              + '<article>' + "Publisher abstract RDMA congestion control. " * 20 + "</article>")
    async def crawl():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(
                ["Reverie"], QUESTION, wave=1, max_waves=1, target_discovered=10,
                target_fetched_pages=3, engines=["fixture"], engine_overrides={"fixture": search},
                client=client, cache=CrawlCache(enable_disk=False))
    result = asyncio.run(crawl())
    assert len(result.pages) == 1
    assert "Actual PDF" in result.pages[0].content
    assert result.pages[0].lead.canonical_url == "https://author.org/paper.pdf"
    assert result.telemetry.requests_dispatched == 3

def test_large_reading_target_allows_replacing_dead_links_and_reaching_shared_archives():
    from app.query_scale import build_scope_contract

    scope = build_scope_contract(QUESTION, explicit_tier="deep_web", explicit_source_cap=120)
    assert scope.target_fetched_pages == 120
    assert scope.target_discovered_urls >= 5 * scope.target_fetched_pages
    assert scope.max_per_domain >= 10
    assert scope.fetch_concurrency <= 20

def test_multi_topic_screen_requires_the_requested_domain_in_an_ambiguous_text():
    from app.web_focus import content_matches

    assert not content_matches(QUESTION, "Reverie", "REVERIE challenge. Vision-and-language navigation via neural network. " * 50)
    assert not content_matches(QUESTION, "TCP", "Calcium TCP in bone transport sample with coating. " * 50)
    assert not content_matches(QUESTION, "TCP", "Delay and TCP congestion on low orbit satellite network. " * 50)
    assert content_matches(QUESTION, "flow", "Data center TCP stack for datacenter congestion and buffer monitoring. " * 50)
    assert content_matches(QUESTION, "buffers", "RDMA and TCP traffic compete for shared switch buffer memory. " * 50)

def test_repeated_technical_terms_from_independent_documents_drive_broader_followups():
    from types import SimpleNamespace
    from app.web_focus import focused_queries
    from app.wide_web_crawler import extract_primary_outbound_links

    pages = [SimpleNamespace(lead=SimpleNamespace(title="Switch buffer sharing and congestion",
                             domain=f"conf{i}.org"),
                             content=("We evaluate RDMA switch buffers using DCQCN and RoCE. " * 12)
                             + ("RandomToken" if not i else "")) for i in range(3)]
    followup = focused_queries(QUESTION, [], 10, wave=2, pages=pages)
    assert any("DCQCN" in q["query"] for q in followup)
    assert any("RoCE" in q["query"] for q in followup)
    assert not any("RandomToken" in q["query"] for q in followup)
    links = extract_primary_outbound_links(
        '<a href="https://github.com/org/docs/blob/main/net.md">Edit</a>'
        '<a href="https://github.com/org/simulator">RDMA simulator</a>',
        "https://learn.microsoft.com/en-us/net")
    assert [label for _, label in links] == ["RDMA simulator"]

def test_supplementary_search_reuses_accepted_reads_without_counting_them_twice():
    from app.wide_web_crawler import WideWebCrawler

    crawler = WideWebCrawler(max_per_domain=1, engines=["fixture"], cache=CrawlCache(enable_disk=False))
    fetched = []
    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url=url, title="Paper", snippet="", engine="fixture",
                           query=query, wave=wave, facet=facet)
                for url in ["https://first.org/a", "https://first.org/b", "https://second.org/c"]]
    def read(request):
        fetched.append(str(request.url))
        return httpx.Response(200, text="We compare independent observations against peer-reviewed evidence. " * 9)

    async def crawl():
        crawler.retain_reads({"https://first.org/a"}, {"first.org": 1})
        async with httpx.AsyncClient(transport=httpx.MockTransport(read)) as client:
            return await crawler.run_wave(query="observations", wave=1, queries=["observations"],
                target_discovered=5, target_fetched_pages=3, client=client, engine_overrides={"fixture": search})
    result = asyncio.run(crawl())
    assert fetched == ["https://second.org/c"]
    assert len(result.pages) == 1

def test_first_wave_keeps_the_short_subtopics_from_the_plan():
    q = SearchAgent._build_initial_wide_web_queries(
        QUESTION, seed_queries=["switch buffer sharing and in-band network telemetry"],
        queries_per_wave=14)
    assert any(i["query"] == "network telemetry" for i in q)
    assert any(i["query"] == "switch buffer" for i in q)

def test_reader_follows_public_original_sources_in_references_across_publishers():
    from app.wide_web_crawler import extract_primary_outbound_links

    html = """
        <main><p>Research synthesis</p>
        <ol class="references"><li><cite><a class="external text" href="https://research.university.edu/published/article">
          Evaluating data center networks</a></cite></li>
        <li><cite><a href="https://web.archive.org/web/example">Mirror</a></cite></li>
        <li><cite><a href="https://internal.example.org/article?access_token=abc">Private</a></cite></li>
        <li><cite><a href="https://127.0.0.1/data">Local</a></cite></li></ol></main>"""
    links = extract_primary_outbound_links(html, "https://encyclopedia.org/concept")
    assert [url for url, _ in links] == ["https://research.university.edu/published/article"]

def test_domain_edition_names_and_uppercase_benchmark_names_are_not_topic_evidence():
    from app.web_focus import content_matches
    assert not content_matches(QUESTION, "Reverie",
        "Test-Time Memory Decay for Vision-Language Navigation. REVERIE experiments on network transport. " * 8)
    assert not content_matches(QUESTION, "switch datacenter",
        "Convert Windows Server editions and licenses. Switch from Standard to Datacenter edition. " * 8)
    assert content_matches(QUESTION, "switch datacenter",
        "The datacenter switches implement shared buffer management using congestion signals. " * 8)


def test_ambiguous_terms_in_unrelated_discussion_do_not_count_as_topic_coverage():
    from app.web_focus import content_matches
    for title, text in [
        ("Moving to consulting", "I need a buffer before I switch jobs. My network helped."),
        ("Working with video", "We switch buffers on a graphics processor."),
        ("Old console emulators", "The switch between buffers occurs in an emulator."),
    ]:
        for discovery in (False, True):
            assert not content_matches(QUESTION, "switch buffer", text * 12, title=title, discovery=discovery)
    assert content_matches(QUESTION, "switch buffer", "Switch buffer admission under packet bursts. " * 12,
                           title="Managing switch buffers")
    assert content_matches(QUESTION, "switch buffer", "RDMA packets in datacenter network. " * 12,
                           title="Unexpected latency")
    assert content_matches(QUESTION, "congestion control",
                           "The switch buffer and congestion thresholds control packet marking. " * 12,
                           title="Unexpected markings")
