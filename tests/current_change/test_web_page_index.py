"""Task-to-task discovery and body admission for wide-web research."""

import json
from types import SimpleNamespace

import pytest

from app import crawl_cache
from app.crawl_cache import CrawlCache, get_crawl_cache
from app.wide_web_crawler import DiscoveredWebLead, FetchedWebPage


pytestmark = pytest.mark.asyncio
SCOPE = {"owner_scope": "owner-A", "policy_version": "policy-1"}
URL = "https://papers.example.com/a"


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(crawl_cache, "time", SimpleNamespace(
        time=lambda: now[0], monotonic=lambda: now[0],
    ))
    return now


async def test_many_large_pages_spill_to_disk_without_losing_admitted_reads(tmp_path):
    cache = CrawlCache(tmp_path / "cache.db")
    for i in range(300):
        await cache.set_url(URL + str(i), {"content": "字" * 24000}, **SCOPE)
    assert cache.stats()["l1"]["size"] <= 256
    assert (await cache.get_url(URL + "0", **SCOPE))["content"] == "字" * 24000
    cache.close()


async def test_default_research_cache_recovers_public_body_across_tasks(tmp_path, monkeypatch):
    monkeypatch.setenv("ADRS_CRAWL_CACHE_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setattr(crawl_cache, "_DEFAULT_CACHE", None)
    writer = crawl_cache.get_research_cache(None)
    await save(writer, page())
    assert await writer.index_page(page(), **SCOPE)
    reader = crawl_cache.get_research_cache({})
    assert (await reader.search_pages("congestion", **SCOPE))[0]["url"] == URL
    assert (await reader.get_url(URL, **SCOPE))["content"] == page().content
    crawl_cache.close_crawl_cache()


def page(url=URL, *, engine="bing", topic="congestion"):
    lead = DiscoveredWebLead.from_dict({
        "url": url, "engine": engine, "title": "Transport design",
        "query": "previous task", "snippet": "previous snippet", "metadata": {"private": "secret"},
    })
    lead.status = "fetched"
    content = f"Evaluating {topic} in distributed systems with 交换机遥测. " * 10
    return FetchedWebPage(lead, content, len(content), 200, "text/html", 4)


async def save(cache, item, **opts):
    await cache.set_url(item.lead.canonical_url, {
        "status_code": 200, "content": item.content, "coverage": "full_text",
        "final_url": item.lead.url, "extractor": "http_fast", "title": item.lead.title,
    }, **SCOPE, **opts)


async def test_promoting_body_does_not_extend_original_expiry(tmp_path, clock):
    path = tmp_path / "cache.db"
    cache = CrawlCache(path)
    await save(cache, page(), ttl_seconds=10)
    cache.close()
    cache = CrawlCache(path)
    clock[0] += 9.9
    assert await cache.get_url(URL, **SCOPE)
    clock[0] += 0.2
    assert await cache.get_url(URL, **SCOPE) is None
    cache.close()


async def test_new_task_discovers_scoped_leads_then_reads_original(tmp_path, clock):
    path = tmp_path / "cache.db"
    writer = CrawlCache(path)
    items = [page(), page("https://docs.example.org/b", engine="google"),
             page("https://docs.example.com/c")]
    for item in items:
        clock[0] += 1
        await save(writer, item)
        assert await writer.index_page(item, **SCOPE)
    writer.close()
    reader = CrawlCache(path)
    hits = await reader.search_pages("congestion experiments", limit=2, **SCOPE)
    assert [lead["url"] for lead in hits] == [items[2].lead.url, items[1].lead.url]
    assert len(await reader.search_pages("交换机遥测", **SCOPE)) == 3
    assert not await reader.search_pages("photosynthesis", **SCOPE)
    assert not await reader.search_pages("congestion", **dict(SCOPE, owner_scope="owner-B"))
    assert not await reader.search_pages("congestion", **dict(SCOPE, policy_version="policy-2"))
    assert not await reader.search_pages("congestion", engines=[], **SCOPE)
    assert not await reader.search_pages("congestion")
    hits = await reader.search_pages("congestion", engines=["bing"], **SCOPE)
    assert len(hits) == 2 and all(hit["engine"] == "bing" for hit in hits)
    for marker in ["previous", "secret", "content", "owner-A", "policy-1"]:
        assert marker not in json.dumps(hits)
    lead = DiscoveredWebLead.from_dict(hits[0], wave=1)
    assert lead.status == "discovered" and lead.metadata["integrity"] == "untrusted_external"
    body, source = await reader.get_or_fetch_url(lead.canonical_url, pytest.fail, **SCOPE)
    assert source == "cache" and body["content"] == items[2].content
    reader.close()


async def test_current_reader_age_and_zero_hour_policy(tmp_path, clock, monkeypatch):
    path = tmp_path / "cache.db"
    writer = CrawlCache(path)
    item = page()
    await save(writer, item)
    assert await writer.index_page(item, **SCOPE)
    monkeypatch.setenv("ADRS_CRAWL_CACHE_PATH", str(path))
    reader = get_crawl_cache(cache_hours=1)
    assert await reader.search_pages("congestion", **SCOPE)
    assert await reader.get_url(URL, **SCOPE)
    clock[0] += 3601
    assert not await reader.search_pages("congestion", **SCOPE)
    assert not await reader.get_url(URL, **SCOPE)
    assert await writer.search_pages("congestion", **SCOPE)
    reader.close()
    disabled = get_crawl_cache(cache_hours=0)
    await save(disabled, item)
    assert not await disabled.index_page(item, **SCOPE)
    assert not await disabled.search_pages("congestion", **SCOPE)
    assert not await disabled.get_url(URL, **SCOPE)
    await disabled.set_search("bing", "q", [{"url": URL}], **SCOPE)
    assert not await disabled.get_search("bing", "q", **SCOPE)
    writer.close()


async def test_index_requires_public_admitted_matching_body_and_invalidates_on_replace(tmp_path):
    cache = CrawlCache(tmp_path / "cache.db")
    item = page()
    assert not await cache.index_page(item, **SCOPE)
    await save(cache, item)
    item.lead.status = "skipped"
    assert not await cache.index_page(item, **SCOPE)
    item.lead.status = "fetched"
    assert not await cache.index_page(item)
    assert not await cache.index_page(page(topic="unrelated"), **SCOPE)
    assert await cache.index_page(item, **SCOPE)
    await save(cache, page(topic="unrelated"))
    assert not await cache.search_pages("congestion", **SCOPE)
    for rejected in (page("https://127.0.0.1/internal"), page(topic="\ninternal use only\n")):
        await save(cache, rejected)
        assert not await cache.index_page(rejected, **SCOPE)
    assert not await cache.search_pages("transport", **SCOPE)
    cache.close()


async def test_count_and_byte_limits(tmp_path, clock):
    cache = CrawlCache(tmp_path / "cache.db", max_index_rows=2, max_index_bytes=10000)
    for n in range(3):
        item = page(f"https://example.org/{n}")
        await save(cache, item)
        assert await cache.index_page(item, **SCOPE)
        clock[0] += 1
    oversized = page(topic="oversized " * 200)
    await save(cache, oversized)
    assert not await cache.index_page(oversized, **SCOPE)
    hits = await cache.search_pages("congestion", **SCOPE)
    assert [hit["url"] for hit in hits] == ["https://example.org/2", "https://example.org/1"]
    cache.close()


async def test_origin_prohibits_reuse_or_shortens_ttl(tmp_path, clock):
    cache = CrawlCache(tmp_path / "cache.db")
    for control in ["no-store", "no-cache", "private", "max-age=0"]:
        await cache.set_url(URL, {"content": "source", "source_cache_control": control}, **SCOPE)
        assert not await cache.get_url(URL, **SCOPE)
    await cache.set_url(URL, {"content": "source", "source_cache_control": "public, max-age=2"}, **SCOPE)
    assert await cache.get_url(URL, **SCOPE)
    clock[0] += 3
    assert not await cache.get_url(URL, **SCOPE)
    cache.close()


async def test_another_worker_replaces_then_revokes_cached_body(tmp_path):
    path = tmp_path / "cache.db"
    writer, reader = CrawlCache(path), CrawlCache(path)
    first = page()
    await save(writer, first)
    assert await writer.index_page(first, **SCOPE)
    assert (await reader.get_url(URL, **SCOPE))["content"] == first.content
    second = page(topic="multiqueue")
    await save(writer, second)
    assert await writer.index_page(second, **SCOPE)
    hits = await reader.search_pages("multiqueue", **SCOPE)
    assert (await reader.get_url(hits[0]["url"], **SCOPE))["content"] == second.content
    await writer.set_url(URL, {"content": "restricted", "source_cache_control": "no-store"}, **SCOPE)
    assert not await reader.search_pages("multiqueue", **SCOPE)
    assert not await reader.get_url(URL, **SCOPE)
    assert not await writer.get_url(URL, **SCOPE)
    reader.close()
    writer.close()


async def test_strict_age_measured_from_acquisition_and_not_sql_insert_time(tmp_path, clock):
    path = tmp_path / "cache.db"
    writer = CrawlCache(path)
    item = page()
    clock[0] += 4000
    await writer.set_url(URL, {
        "status_code": 200, "content": item.content, "coverage": "full_text", "final_url": URL,
        "source_fetched_at": "1970-01-01T00:01:40+00:00",
    }, **SCOPE)
    assert await writer.index_page(item, **SCOPE)
    reader = CrawlCache(path, cache_hours=1)
    assert not await reader.search_pages("congestion", **SCOPE)
    assert not await reader.get_url(URL, **SCOPE)
    reader.close()
    writer.close()


@pytest.mark.parametrize("override", [
    {"content": "Internal use only\nA restricted document."},
    {"content": "Confidential\nRestricted benchmark results."},
    {"data_class": "internal"},
    {"data_governance": {"data_class": "confidential"}},
    {"source_cache_control": "private"},
    {"source_cache_control": "no-store"},
    {"source_cache_control": "max-age=0"},
    {"title": "Internal use only"},
    {"final_url": "https://example.com/a?access_token=test"},
    {"final_url": "https://127.0.0.1/local"},
    {"final_url": "https://not-approved.example.com/paper.pdf"},
    {"extractor": "private_connector"},
])
async def test_exact_url_cannot_bypass_public_body_checks(tmp_path, override):
    cache = CrawlCache(tmp_path / "cache.db")
    payload = {"content": page().content, "coverage": "full_text", "status_code": 200,
               "final_url": URL, "extractor": "http_fast", **override}

    async def fetch():
        return payload

    # Fresh acquisition is returned for the caller's own classification. A
    # later task cannot reuse it even by spelling out the exact original URL.
    assert (await cache.get_or_fetch_url(URL, fetch, **SCOPE))[1] == "live"
    assert not await cache.get_url(URL, **SCOPE)
    # A row written by a previous cache implementation must also fail closed.
    await cache.set("url", cache.url_cache_key(URL, **SCOPE), payload, ttl_seconds=3600)
    cache.close()
    reader = CrawlCache(tmp_path / "cache.db")
    assert not await reader.get_url(URL, **SCOPE)
    reader.close()


@pytest.mark.parametrize("extractor", ["http_fast", "browser_fallback", "pdf_stream"])
async def test_public_extractors_keep_exact_body_and_searchability(tmp_path, extractor):
    cache = CrawlCache(tmp_path / "cache.db")
    item = page("https://www.usenix.org/conference/nsdi24/presentation/paper")
    item.extractor = extractor
    await cache.set_url(item.lead.url, {
        "status_code": 200, "title": "Datacenter network benchmarking", "content": item.content,
        "coverage": "full_text", "final_url": item.lead.url, "extractor": extractor,
        "source_cache_control": "public, max-age=3600",
    }, **SCOPE)
    assert await cache.index_page(item, **SCOPE)
    assert (await cache.search_pages("congestion", **SCOPE))[0]["url"] == item.lead.url
    assert (await cache.get_url(item.lead.url, **SCOPE))["content"] == item.content
    cache.close()


async def test_research_cache_applies_realtime_limit_even_when_internal_documents_disabled(
    tmp_path, clock, monkeypatch
):
    from app.external_evidence import VERSION

    monkeypatch.setenv("ADRS_CRAWL_CACHE_PATH", str(tmp_path / "cache.db"))
    understanding = {
        "external_evidence": {"version": VERSION, "task_cache_hours": 24},
        "temporal": {"mode": "realtime", "max_age_hours": 1},
        "use_internal_documents": False,
    }
    writer = CrawlCache()
    await save(writer, page())
    cache = crawl_cache.get_research_cache(understanding)
    assert await cache.get_url(URL, **SCOPE)
    clock[0] += 3601
    assert not await cache.get_url(URL, **SCOPE)
    cache.close()
    for age, hours, version in [(None, 24, VERSION), (1, 0, VERSION), (1, 24, "future")]:
        understanding["temporal"]["max_age_hours"] = age
        understanding["external_evidence"].update(task_cache_hours=hours, version=version)
        disabled = crawl_cache.get_research_cache(understanding)
        await save(disabled, page())
        assert not await disabled.get_url(URL, **SCOPE)
    writer.close()
