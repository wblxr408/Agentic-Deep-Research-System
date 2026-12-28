"""A small remainder of a large request must still dispatch its approved searches."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from app.agents import search
from app.agents.search import SearchAgent


def test_refilling_twelve_pages_still_finds_the_last_planned_repository(monkeypatch):
    monkeypatch.setattr(search, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", staticmethod(lambda **kw: None))
    plans = [{"query": f'network study {i}', "facet": "plan_seed"} for i in range(17)]
    groups = []
    telemetry = NS(to_dict=lambda: {"discovered_total": len(groups)})
    archive = NS(all_leads=[], all_pages=[], cumulative_telemetry=lambda **kw: telemetry)
    archive.to_result = lambda: NS(telemetry=telemetry, leads=archive.all_leads,
                                  pages=archive.all_pages, wave_summaries=[])

    async def collect(**kw):
        queries = [q['query'] for q in kw['queries']]
        groups.append(queries)
        if plans[-1]['query'] in queries:
            archive.all_leads.append(NS(canonical_url='https://example.org/paper'))

    archive.run_wave = collect
    context = NS(target_fetched_pages=240, crawl_waves=6, target_discovered_urls=2400,
                 queries_per_wave=16, max_per_domain=16, fetch_concurrency=28)
    output = asyncio.run(SearchAgent().execute_wide_web_research_async(
        "Compare RDMA and TCP congestion control in datacenter networks",
        scope_contract=context, target_fetched_pages=12, crawler=archive,
        previous_queries={"network study 0"}, seed_queries=plans,
    ))
    assert [lead.canonical_url for lead in output["crawl_result"].leads] == ["https://example.org/paper"]
    sent = [q for g in groups for q in g]
    assert plans[0]["query"] not in sent
    assert all(sent.count(item['query']) == 1 for item in plans[1:])
    assert all(len(batch) <= 16 for batch in groups)
    assert len(groups) <= 6
