from collections import Counter
from types import SimpleNamespace

import pytest

from app import wide_web_crawler as web


QUERY = "cluster latency protocol 2024-2025"
COLD = "papers.example.org"
FRESH = ("labs.example.com", "studies.example.net")


def _refill(monkeypatch, batches, readable, *, retained=238, sites=88, dates=None):
    attempts = []

    async def local_only():
        pass

    async def discover(engine, query, facet, *, wave, **kwargs):
        leads = []
        for n, host in enumerate(batches[wave], 1):
            url = f"https://{host}/article/{n}"
            leads.append(web.DiscoveredWebLead(
                url, url, host, host, QUERY, engine, query, wave, facet=facet,
                published_at=(dates or {}).get(host),
            ))
        return leads, False

    async def read(lead, **kwargs):
        attempts.append(lead.domain)
        n = int(lead.url.rsplit("/", 1)[-1])
        if n not in readable:
            return None, "fetch_failed", [], False
        body = (QUERY + " " + readable[n] + ". ") * 12
        return web.FetchedWebPage(lead, body, len(body), 200, "text/html", 5), None, [], False

    monkeypatch.setattr(web, "refresh_kill_switches", local_only)
    monkeypatch.setattr(web, "_search_engine_batch", discover)
    monkeypatch.setattr(web, "_fetch_and_extract_single_lead", read)
    crawler = web.WideWebCrawler(
        max_waves=len(batches), max_per_domain=16, fetch_concurrency=1,
        engines=["github"], cache=object(),
        registry=SimpleNamespace(engine_breaker=SimpleNamespace(snapshot=lambda: {})),
    )
    crawler.retain_reads(set(), Counter(f"lab{i % sites}.org" for i in range(retained)))
    # The previous plan discovered these URLs on other subdomains, but
    # retained no full text there. All URLs returned by discover() are new.
    crawler.prior_discovered_domains = Counter({"a.example.org": 24, "b.example.org": 24})
    return crawler, attempts


async def _wave(crawler, n=1, *, discoveries=20, pages=2, drain=False):
    return await crawler.run_wave(
        wave=n, query=QUERY, queries=[{"query": QUERY, "facet": "engineering_cases"}],
        target_discovered=discoveries, target_fetched_pages=pages,
        drain_on_discovery_cap=drain, client=object(),
    )


@pytest.mark.asyncio
async def test_new_publishers_survive_an_oversized_low_yield_index_batch(monkeypatch):
    crawler, attempts = _refill(monkeypatch, {1: [COLD] * 48 + list(FRESH)}, {
        49: "tail response times across independent switches",
        50: "packet measurements from production storage workloads",
    })
    result = await _wave(crawler)
    assert {p.lead.domain for p in result.pages} == set(FRESH)
    assert 1 <= attempts.count(COLD) <= 2
    assert len(result.leads) == 20


@pytest.mark.asyncio
async def test_newer_retrospectives_do_not_crowd_out_the_requested_period(monkeypatch):
    crawler, _ = _refill(
        monkeypatch, {1: [COLD] * 6 + [FRESH[0]] * 6},
        {n: "independent switch measurements" for n in range(2, 7)},
        dates={COLD: "2025-05-01", FRESH[0]: "2026-05-01"},
    )
    result = await _wave(crawler, discoveries=6, pages=1)
    assert [p.lead.domain for p in result.pages] == [COLD]


@pytest.mark.asyncio
async def test_unproductive_site_waits_for_last_wave_but_can_still_fill_gap(monkeypatch):
    crawler, attempts = _refill(monkeypatch, {1: [COLD] * 12, 2: []}, {
        10: "switch firmware field observations",
    }, retained=239, sites=90)
    first = await _wave(crawler, pages=1)
    assert 1 <= len(attempts) <= 2
    assert not first.pages
    assert len(first.leads) == 12
    last = await _wave(crawler, 2, pages=1)
    assert [p.lead.url for p in last.pages] == [f"https://{COLD}/article/10"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retained,sites,drain", [(238, 90, False), (10, 5, False), (238, 90, True)])
async def test_recovery_small_runs_and_discovery_exhaustion_do_not_strand_reads(
    monkeypatch, retained, sites, drain,
):
    crawler, _ = _refill(monkeypatch, {1: [COLD] * 10, 2: []}, {
        6 if drain or retained == 10 else 1: "switch firmware field observations",
        10: "queue behavior during congestion recovery",
    }, retained=retained, sites=sites)
    result = await _wave(crawler, discoveries=10, drain=drain)
    assert len(result.pages) == 2


def test_failure_summary_preserves_known_reasons_without_private_details():
    from app.graph.compiler import _public_fetch_failures

    reasons = ["not_substantive_or_irrelevant", "publication_navigation_only",
               "publication_contents_only", "fetch_failed"]
    result = SimpleNamespace(failed_urls=dict(enumerate([*reasons, "fetch_failed: private detail"])))
    assert _public_fetch_failures(result) == {**dict.fromkeys(reasons, 1), "other": 1}
