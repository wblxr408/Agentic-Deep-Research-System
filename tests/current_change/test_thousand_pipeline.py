"""End-to-end boundaries for the thousand-candidate tier."""
import asyncio

import httpx

from app.agents import analyst
from app.agents.search import SearchAgent
from app.crawl_cache import CrawlCache
from app.query_scale import build_scope_contract
from app.wide_web_crawler import WideWebCrawler, _make_lead, stream_wide_web_wave
from test_source_diversity import _article
from app.llm_budget import ModelTokenBudget
from app.long_report import write_long_report
from test_wide_report_recovery import QUESTION, Reader, articles, payload, reply

SCOPE = {"tier": "deep_web", "target_fetched_pages": 240, "max_per_domain": 10}


def test_every_selected_page_is_actually_sent_to_the_reading_model():
    reader = Reader()
    write_long_report(question=QUESTION, analysis="", evidence=articles(240), system="Analyze sources",
                      client=reader, model="sample", budget=ModelTokenBudget(None),
                      located_spans={}, retained={}, on_section=reader.checkpoint,
                      manifest=reader.manifest, editor_context={}, scope_contract=SCOPE)
    assert sorted(i for batch in reader.reads for i in batch) == list(range(1, 241))


def test_analyst_can_read_the_last_batch_of_a_240_page_task(monkeypatch):
    seen = []

    def respond(*args, **kwargs):
        material = payload(kwargs["messages"])
        if "sources" in material:
            ids = [s["citation_id"] for s in material["sources"]]
            seen.extend(ids)
            return reply({"findings": [{"claim": "Link latency", "citation_ids": ids}]}), "sample", False
        return reply({"analysis_text": "Link latency [citation:1]"}), "sample", False

    monkeypatch.setattr(analyst, "call_chat_with_fallback", respond)
    agent = analyst.AnalystAgent()
    agent._client = object()
    agent.routed_fallback = None
    agent.analyze(QUESTION, articles(240), scope_contract=SCOPE)
    assert sorted(seen) == list(range(1, 241))


def test_requested_page_count_survives_search_dispatch():
    scope = build_scope_contract(QUESTION, explicit_tier="deep_web", explicit_source_cap=240)
    crawler = WideWebCrawler(engines=[], cache=CrawlCache(enable_disk=False))
    calls = []

    async def run_wave(**kwargs):
        calls.append(kwargs["target_fetched_pages"])

    crawler.run_wave = run_wave
    agent = SearchAgent.__new__(SearchAgent)
    asyncio.run(agent.execute_wide_web_research_async(QUESTION, scope_contract=scope, crawler=crawler))
    assert calls[0] == 240
    assert 20 < scope.fetch_concurrency <= 32
    assert scope.reading_budget_bytes >= 240 * 1800


def test_live_and_recalled_pages_share_screening_and_release_rejected_bodies():
    indexed = []
    cache = CrawlCache(enable_disk=False)
    bodies = {}

    def lead(host):
        return _make_lead(raw_url=f"https://{host}.org/text", title="RDMA", snippet="",
                          engine="fixture", query="RDMA", wave=1, facet="general")

    async def lookup(query, *, owner_scope, policy_version, engines, limit):
        assert (owner_scope, policy_version, engines) == ("user", "public-v1", ["fixture"])
        return [dict(lead("archive").to_dict(), metadata={"indexed": True})]

    async def save(page, **kwargs):
        indexed.append(page.lead.domain)

    async def search(*args):
        return [lead("fresh"), lead("unrelated")]

    def fetch(request):
        if request.url.host == "unrelated.org":
            return httpx.Response(200, html="<article>" + "saffron pasta with basil. " * 40 + "</article>")
        return _article(request.url.host.split(".")[0])

    async def crawl():
        cache.search_pages = lookup
        cache.index_page = save
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(["RDMA"], "RDMA datacenter congestion", wave=1,
                target_discovered=100, target_fetched_pages=240, engines=["fixture"], max_waves=1,
                engine_overrides={"fixture": search}, owner_scope="user", policy_version="public-v1",
                cache=cache, url_cache=bodies, client=client)

    result = asyncio.run(crawl())
    assert {p.lead.domain for p in result.pages} == {"archive.org", "fresh.org"}
    assert "fresh.org" in indexed and "unrelated.org" not in indexed
    assert all(p.lead.domain != "unrelated.org" for p in bodies.values())
    assert all(p.lead.metadata.get("reading_focus") for p in result.pages)


def test_concurrency_grows_after_a_fast_batch_and_stays_within_plan():
    observed = []
    active = 0
    first_wave = []
    completed = []

    async def search(*args):
        return [_make_lead(raw_url=f"https://lab{i}.org/text", title="RDMA", snippet="",
                           engine="fixture", query="RDMA", wave=1, facet="general")
                for i in range(55)]

    async def fetch(request):
        nonlocal active
        active += 1
        observed.append(active)
        if not completed:
            first_wave.append(active)
        try:
            await asyncio.sleep(0.08)
            return _article(request.url.host)
        finally:
            completed.append(request.url.host)
            active -= 1

    async def crawl():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(["RDMA"], "RDMA datacenter congestion", max_waves=1,
                target_discovered=120, target_fetched_pages=240, engines=["fixture"], fetch_concurrency=28,
                engine_overrides={"fixture": search}, cache=CrawlCache(enable_disk=False), client=client)

    asyncio.run(crawl())
    assert 10 <= max(first_wave) <= 16
    assert max(observed) > max(first_wave)
    assert max(observed) <= 28


def test_recalled_original_keeps_the_original_time_and_obeys_fresh_request(tmp_path):
    from datetime import datetime

    db = tmp_path / "research.sqlite"
    visits = []

    async def search(client, query, *args):
        if query == "RDMA report":
            return [_make_lead(raw_url="https://archive.org/article", title="RDMA buffers", snippet="",
                               engine="fixture", query=query, wave=1, facet="general")]
        return []

    def fetch(request):
        visits.append(request.url.path)
        response = _article("archive")
        response.headers["Cache-Control"] = "public, max-age=300"
        return response

    async def crawl(term, *, age=24, owner="reader"):
        cache = CrawlCache(db_path=db, cache_hours=age)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
                result = await stream_wide_web_wave([term], "RDMA datacenter congestion",
                    target_discovered=100, target_fetched_pages=240, engines=["fixture"], max_waves=1,
                    engine_overrides={"fixture": search}, owner_scope=owner, policy_version="policy-v1",
                    cache=cache, client=client)
            return SearchAgent.pages_to_evidence(result.pages)
        finally:
            cache.close()

    first, = asyncio.run(crawl("RDMA report"))
    second, = asyncio.run(crawl("RDMA follow-up"))
    assert second.acquisition["indexed"] and second.acquisition["extractor"] == "cache_hit"
    assert first.content == second.content and len(visits) == 1
    captured = first.acquisition["source_fetched_at"]
    assert datetime.fromisoformat(captured).tzinfo is not None
    assert second.acquisition["source_fetched_at"] == captured
    assert second.acquisition["source_cache_control"] == "public, max-age=300"
    assert not asyncio.run(crawl("RDMA other", owner="another"))
    assert not asyncio.run(crawl("RDMA again", age=0))
    fresh, = asyncio.run(crawl("RDMA report", age=0))
    assert len(visits) == 2 and not fresh.acquisition["indexed"]


def test_a_slow_archive_does_not_block_new_sites_and_deferred_reads_are_not_lost():
    visited = []

    async def search(client, query, facet, wave, timeout):
        urls = ([f"https://lab{i}.org/primary" for i in range(14)]
                + [f"https://slow.org/{i}" for i in range(18)] if wave == 1
                else ["https://new-lab.org/primary"])
        return [_make_lead(raw_url=url, title="RDMA", snippet="", engine="fixture", query=query,
                           wave=wave, facet=facet) for url in urls]

    async def fetch(request):
        visited.append(str(request.url))
        if request.url.host == "slow.org":
            await asyncio.sleep(0.08)
            return httpx.Response(404)
        return _article(request.url.host)

    async def run():
        crawler = WideWebCrawler(engines=["fixture"], max_waves=2, max_per_domain=10,
            fetch_concurrency=10, fetch_timeout=0.24, tail_grace_seconds=0.02,
            cache=CrawlCache(enable_disk=False))
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            for wave in (1, 2):
                await crawler.run_wave(wave=wave, query="RDMA datacenter congestion",
                    queries=[f"RDMA {wave}"], target_discovered=90,
                    target_fetched_pages=240-len(crawler.all_pages), client=client,
                    engine_overrides={"fixture": search})
        return crawler

    crawler = asyncio.run(run())
    newer = visited.index("https://new-lab.org/primary")
    assert newer < len(visited) - 1
    assert len(visited) == len(set(visited)) == 33
    assert "new-lab.org" in {p.lead.domain for p in crawler.all_pages}


def test_named_technical_libraries_receive_the_mechanisms_in_the_question():
    q = "比较数据中心网络 RDMA 与 TCP 拥塞控制、交换机缓冲共享和遥测，覆盖 Google、Meta 和 NVIDIA"
    agent = SearchAgent.__new__(SearchAgent)
    searches = agent._build_initial_wide_web_queries(q, seed_queries=[], queries_per_wave=14, scope_contract=SCOPE)
    seen = {item["query"].casefold() for item in searches}
    for wave in range(2, 5):
        extra = agent._generate_followup_wave_queries(q, wave=wave, all_pages=[], telemetry={},
            already_dispatched=seen, max_queries=14, scope_contract=SCOPE)
        seen.update(item["query"].casefold() for item in extra)
        searches += extra
    terms = [set(item["query"].casefold().split()) for item in searches if item["facet"] == "engineering_cases"]
    assert any({"google", "rdma", "tcp", "congestion", "datacenter", "telemetry"} <= row for row in terms)
    assert any({"nvidia", "rdma", "telemetry"} <= row for row in terms)
    assert {"meta", "rdma"} in terms


def test_preprint_site_does_not_take_the_expanded_publisher_allowance():
    visits = []

    async def search(client, query, facet, wave, timeout):
        return [_make_lead(raw_url=url, title="RDMA", snippet="",
                            engine="fixture", query=query, wave=wave, facet="general")
                for url in ("https://arxiv.org/paper", "https://lab.org/paper")]

    def fetch(request):
        visits.append(request.url.host)
        return _article(request.url.host)

    async def crawl():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(["RDMA"], "RDMA datacenter congestion", wave=6, max_waves=6,
                target_discovered=100, target_fetched_pages=220, engines=["fixture"], max_per_domain=16,
                already_fetched_domains={"arxiv.org": 10, "lab.org": 10},
                engine_overrides={"fixture": search}, cache=CrawlCache(enable_disk=False), client=client)

    result = asyncio.run(crawl())
    assert visits == ["lab.org"]
    assert [p.lead.domain for p in result.pages] == ["lab.org"]


def test_large_run_executes_open_plan_terms_within_the_original_wave_limits():
    question = "调研 RDMA TCP 数据中心网络交换机拥塞、缓冲共享和遥测"
    seeds = [{"query": f"switch buffer performance on team {i}", "facet": "plan_seed"} for i in range(14)]
    crawler = WideWebCrawler(engines=[], cache=CrawlCache(enable_disk=False))
    calls = []

    async def run_wave(**kwargs):
        calls.append([q["query"] for q in kwargs["queries"]])

    crawler.run_wave = run_wave
    agent = SearchAgent.__new__(SearchAgent)
    scope = build_scope_contract(question, explicit_tier="deep_web", explicit_source_cap=240)
    asyncio.run(agent.execute_wide_web_research_async(
        question, seed_queries=seeds, scope_contract=scope, crawler=crawler))
    assert len(calls) <= 6 and all(len(batch) <= 16 for batch in calls)
    assert all(sum(batch.count(seed["query"]) for batch in calls) == 1 for seed in seeds)


def test_exhausted_search_is_not_a_success_or_a_second_serial_crawl(monkeypatch):
    from types import SimpleNamespace
    from test_wide_sweep_coverage import state, page
    from app.graph import compiler
    from app.graph.state import deserialize_dag, StepStatus

    current = state()
    current["query_understanding"]["scope_contract"].update(
        target_fetched_pages=240, target_discovered_urls=2400, crawl_waves=6)

    async def sweep(self, query, **kwargs):
        crawler = kwargs["crawler"]
        crawler.budget.query_terms.add(kwargs["seed_queries"][0]["query"].casefold())
        rows = [page(f"https://host{n}.org/study") for n in range(182)]
        pages = [SimpleNamespace(lead=SimpleNamespace(
            canonical_url=ev.source_url, query="related work", engine="index")) for ev in rows]
        return dict(evidence=rows, crawl_result=SimpleNamespace(pages=pages),
                    fetched_pages_count=len(rows), discovered_urls_count=1373, waves_completed=6,
                    requests_dispatched=2300,
                    telemetry={"unique_domains": 80, "fetched_total": len(rows), "discovered_total": 1373})

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert not result["crawl_telemetry"]["target_reached"]
    attempted, gap, explicit = deserialize_dag(result["dag"]).nodes
    assert attempted.status == StepStatus.SKIPPED and not attempted.evidence_ids
    assert attempted.last_error_category == "wide_web_query_exhausted"
    assert gap.status == explicit.status == StepStatus.PENDING
    assert not any(row.get("node_id") == attempted.node_id for row in result["node_outcomes"])


def test_two_search_results_landing_on_one_paper_count_as_one_url():
    async def search(*args):
        return [_make_lead(raw_url=f"https://{site}.org/text", title="RDMA", snippet="",
                            engine="fixture", query="RDMA", wave=1, facet="general")
                for site in ("journal", "university")]

    def fetch(request):
        if request.url.host != "lab.org":
            return httpx.Response(302, headers={"location": "https://lab.org/article"})
        return _article("lab")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
            return await stream_wide_web_wave(["RDMA"], "RDMA datacenter congestion", max_waves=1,
                target_discovered=100, target_fetched_pages=240, engines=["fixture"], max_per_domain=10,
                engine_overrides={"fixture": search}, cache=CrawlCache(enable_disk=False), client=client)

    result = asyncio.run(run())
    assert result.to_dict()["discovered_total"] == 1
    assert result.telemetry.to_dict()["candidate_records"] == 2
    assert result.telemetry.discovered_total == result.telemetry.fetched_total == 1
    assert len(result.pages) == 1 and result.pages[0].lead.domain == "lab.org"


def test_replan_respects_discovery_allowance_and_never_reissues_exhausted_web_searches(monkeypatch):
    from test_wide_sweep_coverage import state, page
    from app.graph import compiler
    from app.graph.state import deserialize_dag, StepStatus
    from types import SimpleNamespace

    observed = []

    async def sweep(self, query, **kwargs):
        observed.append(kwargs.get("target_discovered_urls"))
        return dict(evidence=[], crawl_result=SimpleNamespace(pages=[], leads=[]),
                    fetched_pages_count=0, discovered_urls_count=0, waves_completed=1,
                    requests_dispatched=1, telemetry={})

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    current = state()
    current["query_understanding"]["scope_contract"].update(
        target_fetched_pages=240, target_discovered_urls=1000, crawl_waves=6)
    current["collected_evidence"] = [page("https://publisher.org/first").model_dump()]
    current["wide_discoveries"] = {str(i): "publisher.org" for i in range(990)}
    asyncio.run(compiler.wide_web_sweep_node(current))
    assert observed == [10]
    current["wide_discoveries"] = {str(i): "publisher.org" for i in range(1000)}
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert observed == [10]
    attempted, other, explicit = deserialize_dag(result["dag"]).nodes
    assert attempted.status == other.status == StepStatus.SKIPPED
    assert explicit.status == StepStatus.PENDING
    assert result["crawl_telemetry"]["discovered_total"] == 1000
    assert result["crawl_telemetry"]["discovery_limit_reached"]
    assert not result["crawl_telemetry"]["target_reached"]


def test_replanned_delivery_counts_all_sweeps_but_charges_only_new_calls(monkeypatch):
    from types import SimpleNamespace
    from test_wide_sweep_coverage import state, page
    from app.graph import compiler
    from app.evidence_selection import compute_crawl_coverage_summary

    async def sweep(self, query, **kwargs):
        return dict(evidence=[], crawl_result=SimpleNamespace(pages=[], leads=[]),
                    fetched_pages_count=0, discovered_urls_count=0, waves_completed=2,
                    requests_dispatched=40, telemetry=dict(
                        queries_dispatched=5, provider_calls=15, elapsed_ms=3000,
                        time_to_first_page_ms=None, failed_total=10, waves_completed=2, max_waves=6))

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    current = state()
    current["collected_evidence"] = [page("https://publisher.org/first").model_dump()]
    current["crawl_telemetry"] = dict(swept_plan_version="original", waves_completed=6, max_waves=6,
                                      queries_dispatched=20, requests_dispatched=100, provider_calls=35,
                                      elapsed_ms=17000, time_to_first_page_ms=700, failed_total=18)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    telemetry = result["crawl_telemetry"]
    delivery = compute_crawl_coverage_summary(current["collected_evidence"], telemetry)
    assert delivery["queries_dispatched"] == 25
    assert delivery["elapsed_ms"] == 20000
    assert delivery["task_totals"]["time_to_first_page_ms"] == 700
    assert delivery["task_totals"]["waves_completed"] == 8
    assert delivery["task_totals"]["requests_dispatched"] == 140
    assert delivery["task_totals"]["failed_total"] == 28
    assert delivery["task_totals"]["provider_calls"] == 50
    assert telemetry["waves_completed"] == 2 and telemetry["requests_dispatched"] == 40
    assert delivery["fetched_pages"] == 1


def test_whole_comparison_goes_to_review_with_the_original_inline_references(monkeypatch):
    from types import SimpleNamespace
    from app import publication_revision as revision
    from app.claim_verification import extract_claims

    original = "三组实验均无公开测量结果 [citation:1][citation:2][citation:3]。"
    rows = [{**row, "status": "unverifiable", "reason": "Conflicting scope"}
            for row in extract_claims(original)]
    target = [dict(rows[0], passages=[{"citation_id": n} for n in (1, 2, 3)])]
    first = "据行业媒体报道，协议设计的目标是减少对于传统无损网络的依赖 [citation:1]"
    second = "另一个团队测试了重新映射后稳态带宽随时间的变化 [citation:2]"
    third = "第三组报告了存在丢包时的通信吞吐率，测量条件有差异 [citation:3]。"
    def edit(text):
        def create(**kwargs):
            return reply({"repairs": [{"claim_id": rows[0]["claim_id"], "replacement": text}]})
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(revision, "budgeted_client", lambda *args, **kwargs: client)
        edits = revision._request_edits(target, is_zh=True, client=client, model="sample",
                                        budget=ModelTokenBudget(None), deadline=None)
        return revision._candidate(original, rows, edits)

    result = edit("；".join((first, second, third)))
    assert result is not None
    text, obligations = result
    assert extract_claims(text)[0]["citation_ids"] == [1, 2, 3]
    assert obligations[rows[0]["claim_id"]]["original_claim"] == original
    assert obligations[rows[0]["claim_id"]]["candidate_claim"] == text
    assert edit("。".join((first, second, third))) is None
    assert edit("；".join((first, second, third.replace("citation:3", "citation:4")))) is None
    assert edit("；".join((first, second.replace("[citation:2]", ""), third))) is None


def test_reading_checkpoints_reuse_all_paid_batches_without_copying_the_bibliography():
    import json
    from app.graph.state import Citation
    from app.agents.report import ReportAgent

    reader = Reader()
    pages = articles(240)
    agent = ReportAgent()
    agent.model = "sample"
    agent.last_citations = [Citation(source_url=p.source_url, extracted_evidence=p.content[:500]) for p in pages]
    def save(raw, section, context):
        agent.last_context_manifest = context
        agent.on_candidate = lambda record: reader.saved.update({section: {**record, "validated_root_input": True}})
        agent.retain_candidate(raw, stage="writing_section:" + section)

    def write():
        return write_long_report(question=QUESTION, analysis="", evidence=pages, system="Analyze sources",
                                 client=reader, model="sample", budget=ModelTokenBudget(None),
                                 located_spans={}, retained=reader.saved, on_section=save,
                                 manifest=reader.manifest, editor_context={}, scope_contract=SCOPE)

    first = write()
    charged = len(reader.reads)
    reader.reads.clear()
    assert charged >= 20 and write() == first and reader.reads == []
    assert len(json.dumps(reader.saved)) < 500_000
    complete = []
    agent.on_candidate = complete.append
    agent.retain_candidate(first)
    assert [c["source_url"] for c in complete[0]["citations"]] == [p.source_url for p in pages]
