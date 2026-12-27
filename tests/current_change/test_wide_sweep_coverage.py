"""Wide research incident: spent calls, retrieved pages and pending plan must agree."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agents.search import SearchAgent
from app.evidence_selection import compute_crawl_coverage_summary, select_diverse_wide_web_evidence
from app.data_governance import freeze_policy
from app.graph import compiler
from app.graph.state import DAGDefinition, Evidence, PlanNode, StepStatus, deserialize_dag, serialize_dag
from app.graph.state import merge_crawl_telemetry, merge_evidence_by_id


def page(url, *, coverage="full_text", truncated=False, body=None):
    return Evidence(
        collected_by="browser", source_url=url, source_title="Delay measurement",
        source_type="web", source_backend="wide_web:index:http_fast", source_channel="web",
        content=body if body is not None else "Switch buffer measurements and queue depth. " * 20,
        acquisition={"format": "wide_web_page", "coverage": coverage, "truncated": truncated},
    )


def test_visible_coverage_distinguishes_full_partial_and_discovery():
    blobs = [
        page("https://a.test/a", truncated=True),
        page("https://a.test/a#results"),
        page("https://b.test/draft", coverage="snippet_only"),
        page("https://a.test/b", truncated=True),
        page("https://meta.test/work", coverage="discovery_only"),
        page("https://other.test/login", body="Sign in"),
    ]
    telemetry = {"fetched_total": 6, "unique_domains": 41, "discovered_total": 100,
                 "top_domains": [{"domain": "b.test", "fetched": 5, "count": 5}]}
    summary = compute_crawl_coverage_summary(blobs, telemetry)
    assert summary["fetched_pages"] == 2
    assert summary["unique_domains"] == 1 and summary["discovered_domains"] == 41
    assert summary["truncated_pages"] == 1 and summary["complete_pages"] == 1
    assert summary["cited_sources"] == 0
    assert not any(row["fetched"] for row in summary["top_domains"] if row["domain"] == "b.test")
    cited = compute_crawl_coverage_summary(
        [p.model_dump() for p in blobs], telemetry, cited_ids={1, 2, 3, 4, 5, 6, 999},
    )
    assert cited["cited_sources"] == 2 and cited["fetched_pages"] == 2
    selected, _ = select_diverse_wide_web_evidence(blobs, "buffer measurements")
    assert {num for num, _ in selected} == {2, 4}


def test_new_plan_has_its_own_wave_counters():
    past = {"swept_plan_version": "old", "fetched_total": 45, "wave": 2, "wave_summaries": [{"wave": 2}]}
    new = {"swept_plan_version": "new", "fetched_total": 19, "wave": 1, "wave_summaries": [{"wave": 1}]}
    merged = merge_crawl_telemetry(past, new)
    assert merged["fetched_total"] == 19 and merged["wave_summaries"] == [{"wave": 1}]


def state():
    dag = DAGDefinition(dag_name="wide", nodes=[
        PlanNode(node_id="first", node_type="search", query="switch buffer measurements"),
        PlanNode(node_id="other", node_type="search", query="switch buffers and queue depth"),
        PlanNode(node_id="read", node_type="browser", query="https://explicit.test/paper"),
    ])
    return {
        "task_id": str(uuid4()), "session": {"owner_id": "owner", "execution_id": "execution"},
        "user_query": "Research switch buffers and queue depth", "dag": serialize_dag(dag),
        "guardrail_decision": compiler.build_guardrail_decision("Research switch buffers and queue depth").model_dump(),
        "planning_policy": {"max_parallel": 8}, "budget_state": {"unlimited": True},
        "query_understanding": {"data_governance": freeze_policy("Research switch buffers and queue depth",
                                {"input_class": "public"}, {"channels": ["web"]}, None, {}),
                                "scope_contract": {
            "tier": "deep_web", "target_discovered_urls": 360, "target_fetched_pages": 120,
            "crawl_waves": 4, "queries_per_wave": 14, "fetch_concurrency": 20,
        }, "external_evidence": {"task_cache_hours": 0}},
        "plan_manifest": {"plan_version": "p", "execution_id": "execution", "revision": 1},
    }


@pytest.fixture
def collected(monkeypatch):
    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kwargs: None)
    observations = {}

    async def sweep(_self, query, **kwargs):
        crawler = kwargs["crawler"]
        observations.update(calls=kwargs["max_total_requests"], cache=crawler.cache,
                            seeds=[s["query"] for s in kwargs["seed_queries"]],
                            seconds=kwargs["deadline_monotonic"] - time.monotonic())
        count = min(120, kwargs["max_total_requests"])
        all_pages = [page(f"https://host{n}.test/work", truncated=n != 0) for n in range(count)]
        pages = [SimpleNamespace(lead=SimpleNamespace(
            canonical_url=ev.source_url, query=kwargs["seed_queries"][min(idx, 1)]["query"], engine="index",
        )) for idx, ev in enumerate(all_pages)]
        return dict(evidence=all_pages, crawl_result=SimpleNamespace(pages=pages),
                    fetched_pages_count=count, discovered_urls_count=360, waves_completed=4,
                    requests_dispatched=min(kwargs["max_total_requests"], 310),
                    telemetry={"unique_domains": 250, "fetched_total": count, "discovered_total": 360})
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    return observations


def test_unlimited_sweep_can_follow_through_on_discovery(collected):
    current = state()
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert result["budget_state"]["used_tool_calls"] == 310
    assert collected["seconds"] > 90
    assert collected["cache"].enable_disk is False
    assert result["crawl_telemetry"]["unique_domains"] == 120
    assert result["crawl_telemetry"]["truncated_pages"] == 119
    dag = deserialize_dag(result["dag"])
    assert dag.nodes[0].status == StepStatus.DONE
    assert dag.nodes[1].status == StepStatus.SKIPPED
    assert dag.nodes[1].last_error_category == "wide_web_target_reached"
    assert dag.nodes[2].status == StepStatus.PENDING
    assert any(t.get("reason") == "wide_web_target_reached" for t in result["agent_trace"])
    scheduled = compiler.dag_executor_node({**current, **result})
    assert scheduled["current_executing_nodes"] == ["read"]


def test_sweep_respects_narrower_handoff_and_explicit_limits(collected):
    current = state()
    current["channel_call_allowance"] = 8
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert collected["calls"] == 8 and result["budget_state"]["used_tool_calls"] == 8
    assert deserialize_dag(result["dag"]).nodes[1].status == StepStatus.PENDING
    current.pop("channel_call_allowance")
    current["budget_state"] = {"unlimited": False, "max_tool_calls": 6, "max_wall_clock_seconds": 17}
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert collected["calls"] == 6 and collected["seconds"] <= 17
    assert result["budget_state"]["used_tool_calls"] == 6


def test_replan_supplements_only_missing_web_pages_preserving_citations(monkeypatch, collected):
    from app.evidence_ingestion import reconcile_evidence_ledger
    current = state()
    retained = [page(f"https://host{i // 5}.test/work/{i}").model_dump() for i in range(93)]
    retained[0]["acquisition"]["landing_url"] = "https://host0.test/abstract"
    retained[0]["acquisition"]["truncated"] = True
    retained[1]["source_backend"] = "pinned-http"
    retained[1]["acquisition"].update(format="pdf", requested_url="https://host0.test/request")
    snippet = page("https://next.test/work", coverage="snippet_only").model_dump()
    current.update(collected_evidence=[*retained, snippet], revision_count=1,
                   crawl_telemetry={"swept_plan_version": "prior", "fetched_total": 93},
                   wide_search_terms=["prior query"],
                   accepted_tool_operations={"early": {"status": "accepted",
                                              "evidence_ids": [retained[0]["evidence_id"]]}})

    async def supplement(_self, query, **kwargs):
        crawler = kwargs["crawler"]
        collected.update(goal=kwargs.get("target_fetched_pages"), seen=set(crawler.seen_urls),
                         previous=kwargs.get("previous_evidence"), queries=kwargs.get("previous_queries"))
        crawler.budget.query_terms.add("new query")
        changed = page("https://other.test/new", body="Changed data " * 50)
        changed.evidence_id = retained[0]["evidence_id"]
        rows = [changed, page("https://host0.test/work/0#result"), page("https://host0.test/abstract")]
        rows += [page(f"https://new{i}.test/work") for i in range(27)]
        pages = [SimpleNamespace(lead=SimpleNamespace(
            canonical_url=e.source_url, query="new query", engine="index")) for e in rows]
        return dict(evidence=rows, crawl_result=SimpleNamespace(pages=pages),
                    discovered_urls_count=47, waves_completed=1, requests_dispatched=60, telemetry={})

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", supplement)
    scope = dict(owner_id="owner", session_id=current["task_id"])
    prior = reconcile_evidence_ledger(current, None, **scope)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    merged = merge_evidence_by_id(current["collected_evidence"], result["collected_evidence"])
    reconcile_evidence_ledger({**current, "collected_evidence": merged}, prior, **scope)
    assert collected["goal"] == 27
    assert collected["queries"] == {"prior query"} and len(collected["previous"]) == 93
    assert {"https://host0.test/work/0", "https://host0.test/abstract", "https://host0.test/request"} <= collected["seen"]
    assert snippet["source_url"] not in collected["seen"]
    assert len(result["collected_evidence"]) == 27
    assert result["accepted_tool_operations"]["early"] == current["accepted_tool_operations"]["early"]
    assert merged[:93] == retained
    assert result["fetched_pages_count"] == 120
    assert result["crawl_telemetry"]["target_reached"]
    assert result["crawl_telemetry"]["target_fetched_pages"] == 120
    assert result["crawl_telemetry"]["unique_domains"] == 46
    assert set(result["wide_search_terms"]) == {"prior query", "new query"}
    assert result["budget_state"]["used_tool_calls"] == 60
    assert deserialize_dag(result["dag"]).nodes[2].status == StepStatus.PENDING


def test_replan_already_at_target_runs_explicit_read_without_another_open_sweep(collected):
    current = state()
    current.update(collected_evidence=[page(f"https://host{i}.test/work").model_dump() for i in range(120)],
                   revision_count=1, crawl_telemetry={"swept_plan_version": "prior", "fetched_total": 120})
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert not collected
    scheduled = compiler.dag_executor_node({**current, **result})
    assert scheduled["current_executing_nodes"] == ["read"]


def test_replan_distinct_candidates_merge_and_tool_costs_remain_local(monkeypatch, collected):
    current = state()
    current["query_understanding"]["scope_contract"]["target_fetched_pages"] = 2
    rounds = iter(("a", "b"))

    async def run_round(_self, query, **kwargs):
        host = next(rounds)
        item = page(f"https://{host}.test/work")
        lead = SimpleNamespace(canonical_url=item.source_url, query="trial", engine="index")
        shared = SimpleNamespace(canonical_url=f"https://other.test/work#{host}")
        kwargs["crawler"].budget.query_terms.add(host)
        return dict(evidence=[item], crawl_result=SimpleNamespace(
            leads=[lead, shared], pages=[SimpleNamespace(lead=lead)]),
            discovered_urls_count=2, waves_completed=1, requests_dispatched=3, telemetry={})

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", run_round)
    first = asyncio.run(compiler.wide_web_sweep_node(current))
    revised = {**current, **first, "dag": current["dag"], "completed_nodes": [], "revision_count": 1,
               "plan_manifest": {**current["plan_manifest"], "plan_version": "p2", "revision": 2}}
    result = asyncio.run(compiler.wide_web_sweep_node(revised))
    assert result["discovered_urls_count"] == 3
    assert result["crawl_telemetry"]["discovered_domains"] == 3
    assert result["crawl_telemetry"]["unique_domains"] == 2
    assert result["budget_state"]["used_tool_calls"] == 6
    assert len(result["collected_evidence"]) == 1


def test_public_supplement_keeps_only_topical_new_leads_and_explicit_sources(monkeypatch):
    current = state()
    current["user_query"] = "比较 Google 和 Meta 在数据中心网络中 RDMA 和 TCP 混部的拥塞控制与交换机缓冲共享"
    current["collected_evidence"] = [page(f"https://host{i}.test/paper").model_dump() for i in range(119)]
    current["crawl_telemetry"] = {"swept_plan_version": "p", "fetched_total": 119}
    dag = deserialize_dag(current["dag"])
    dag.nodes[0].query = "Google Meta RDMA congestion"
    dag.nodes[1].query = "github:queue experiment"
    current["dag"] = serialize_dag(dag)
    current.update(compiler.dag_executor_node(current))
    monkeypatch.setattr(compiler, "current_execution", AsyncMock(return_value=True))
    def lead(host, text):
        row = page(f"https://{host}/paper", coverage="discovery_only", body=text).model_dump()
        row.update(source_title=text, source_backend="bing-rss", collected_by="search")
        row["acquisition"]["format"] = "search_snippet"
        return row
    relevant = lead("useful.test", "RDMA TCP queue isolation in data centers")
    explicit = lead("github.com", "Specific public repository")
    results = {"first": [lead("maps.google.com", "Google Maps sign in"), lead("facebook.com", "Meta login"),
                         lead("host0.test", "RDMA TCP queue delay"), relevant,
                         lead("useful.test", "RDMA TCP buffer"), lead("overflow.test", "RDMA TCP data center")],
               "other": [explicit]}
    current["tool_result_envelopes"] = {}
    for node_id, items in results.items():
        binding = current["tool_handoffs"][node_id]
        current["tool_result_envelopes"][binding["operation_id"]] = {"binding": binding, "payload": {
            "collected_evidence": items, "node_outcomes": [{"node_id": node_id, "status": "success",
                                                            "result_count": len(items)}]}}
    result = asyncio.run(compiler.dag_results_aggregator(current))
    assert result["collected_evidence"] == [relevant, explicit]
    receipt = result["accepted_tool_operations"][current["tool_handoffs"]["first"]["operation_id"]]
    assert receipt["evidence_ids"] == [relevant["evidence_id"]]
    assert deserialize_dag(result["dag"]).nodes[0].result == {"result_count": 1}


def test_bounded_automatic_reads_preserve_explicit_requests(monkeypatch):
    current = state()
    current["collected_evidence"] = [page(f"https://host{i}.test/paper").model_dump() for i in range(119)]
    current["crawl_telemetry"] = {"swept_plan_version": "p", "fetched_total": 119}
    calls = []
    def observe(state, dag, **kwargs):
        calls.append(kwargs["remaining_calls"])
        return dag, state["plan_manifest"], []
    monkeypatch.setattr("app.discovery_handoff.extend_reads", observe)
    result = compiler.dag_executor_node(current)
    assert calls == [1]
    assert "read" in result["current_executing_nodes"]


def test_unrelated_automatic_login_page_is_rejected_without_rewriting_direct_read(monkeypatch):
    current = state()
    current["user_query"] = "比较 Google 和 Meta 在数据中心网络中 RDMA 和 TCP 混部的拥塞控制与交换机缓冲共享"
    current["crawl_telemetry"] = {"swept_plan_version": "p", "fetched_total": 99}
    dag = deserialize_dag(current["dag"])
    dag.nodes.append(PlanNode(node_id="auto", node_type="browser", query="https://accounts.google.com/login"))
    current["dag"] = serialize_dag(dag)
    current["plan_manifest"]["source_reads"] = [{"node_id": "auto", "url": dag.nodes[-1].query}]
    current.update(compiler.dag_executor_node(current))
    monkeypatch.setattr(compiler, "current_execution", AsyncMock(return_value=True))
    current["tool_result_envelopes"] = {}
    for node in dag.nodes[2:]:
        row = page(node.query, coverage="metadata_or_page_text", body="Sign into your Google account").model_dump()
        row.update(source_title="Sign in", source_backend="pinned-http")
        row["acquisition"]["format"] = "html"
        binding = current["tool_handoffs"][node.node_id]
        current["tool_result_envelopes"][binding["operation_id"]] = {"binding": binding, "payload": {
            "collected_evidence": [row], "node_outcomes": [{"node_id": node.node_id, "status": "success",
                                                            "result_count": 1}]}}
    result = asyncio.run(compiler.dag_results_aggregator(current))
    assert [e["source_url"] for e in result["collected_evidence"]] == ["https://explicit.test/paper"]
    assert deserialize_dag(result["dag"]).nodes[-1].result["result_count"] == 0


def test_partial_sweep_does_not_repeat_dispatched_open_searches_with_body_excerpts(monkeypatch, collected):
    current = state()
    current["channel_call_allowance"] = 100
    dag = deserialize_dag(current["dag"])
    dag.nodes.append(PlanNode(node_id="gap", node_type="search", query="missing baseline"))
    current["dag"] = serialize_dag(dag)
    sweep = SearchAgent.execute_wide_web_research_async

    async def dispatched(self, query, **kwargs):
        kwargs["crawler"].budget.query_terms.add(dag.nodes[1].query)
        return await sweep(self, query, **kwargs)

    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", dispatched)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert not result["crawl_telemetry"]["target_reached"]
    assert deserialize_dag(result["dag"]).nodes[1].status == StepStatus.SKIPPED
    scheduled = compiler.dag_executor_node({**current, **result})
    assert scheduled["current_executing_nodes"] == ["read", "gap"]


def test_open_sweep_cannot_take_over_a_named_channel_or_source(collected):
    current = state()
    dag = deserialize_dag(current["dag"])
    dag.nodes.extend([
        PlanNode(node_id="repo", node_type="search", query="github:switch queue testbed"),
        PlanNode(node_id="link", node_type="search", query="https://host.test/measurement"),
        PlanNode(node_id="weblink", node_type="search", query="web:https://host.test/paper"),
        PlanNode(node_id="source", node_type="search", query="experiment", source_ids=[str(uuid4())]),
    ])
    current["dag"] = serialize_dag(dag)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    remaining = [n.node_id for n in deserialize_dag(result["dag"]).nodes if n.status == StepStatus.PENDING]
    assert remaining == ["read", "repo", "link", "weblink", "source"]
    assert collected["seeds"] == [n.query for n in dag.nodes[:2]]


def test_explicit_web_prefix_routes_through_same_sweep_and_binds_original_plan(collected):
    current = state()
    dag = deserialize_dag(current["dag"])
    queries = [n.query for n in dag.nodes[:2]]
    for node in dag.nodes[:2]:
        node.query = "web: " + node.query
    current["dag"] = serialize_dag(dag)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    assert collected.get("seeds") == queries
    first, other, read = deserialize_dag(result["dag"]).nodes
    assert first.status == StepStatus.DONE and first.query == dag.nodes[0].query
    assert other.status == StepStatus.SKIPPED and read.status == StepStatus.PENDING
    assert any(op["node_id"] == first.node_id and op["evidence_ids"] == first.evidence_ids
               for op in result["accepted_tool_operations"].values())


def test_conditional_original_read_waits_for_its_actual_seed_outcome(collected):
    current = state()
    dag = deserialize_dag(current["dag"])
    dag.nodes[2].depends_on = ["other"]
    dag.nodes[2].condition = "evidence_found"
    current["dag"] = serialize_dag(dag)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    scheduled = compiler.dag_executor_node({**current, **result})
    assert scheduled["current_executing_nodes"] == ["other"]
    assert deserialize_dag(scheduled["dag"]).nodes[2].status == StepStatus.PENDING


def test_conflicting_values_reach_analysis_together_and_keep_original_checkpoint_hints(monkeypatch):
    from app.agents.analyst import AnalystAgent
    current = state()
    current["collected_evidence"] = [page(f"https://host{n}.test/work").model_dump() for n in (1, 2)]
    current["iteration_control"] = {"crag_supplement_rounds": 1}
    current["skill_context"] = {"effective_agent_hints": {"analyst": ["Compare workloads"]}}
    monkeypatch.setattr("app.source_lifecycle.current_synthesis_state", AsyncMock(return_value=current))
    monkeypatch.setattr("app.research_methods.prepare_raptor", AsyncMock())
    monkeypatch.setattr("app.native_research.prepare_self_rag", AsyncMock())
    monkeypatch.setattr("app.evidence_selection.detect_evidence_contradictions", lambda *args: {
        "contradictions": [{"entity": "Queue", "metric": "latency",
                            "claims": [{"source_id": 1, "raw": "10 ms"}, {"source_id": 2, "raw": "30 ms"}]}],
    })

    def analyze(self, query, evidence, *, analyst_hints, **kwargs):
        assert self.analysis_binding_hints == ["Compare workloads"]
        assert len(analyst_hints) == 2 and analyst_hints[0] == "Compare workloads"
        assert "10 ms" in analyst_hints[1] and "30 ms" in analyst_hints[1]
        return "Compare both sources"

    monkeypatch.setattr(AnalystAgent, "analyze", analyze)
    result = asyncio.run(compiler._analyze_evidence_node(current))
    assert result["analysis"] == "Compare both sources"



def test_full_public_scope_with_no_new_text_routes_to_audit_and_keeps_conflicts():
    from app.planning_control import iteration_decision, PlanningPolicy

    scope = {"tier": "deep_web", "target_fetched_pages": 2, "max_sources": 2}
    state = {"session": {"channels": ["web"]}, "use_internal_docs": False,
             "revision_count": 0, "revision_needed": True, "plan_manifest": {"plan_version": "v2"},
             "collected_evidence": [page(f"https://a.test/{i}").model_dump() for i in range(2)],
             "query_understanding": {"scope_contract": scope},
             "verification": {"conflicts": ["different baselines"]},
             "crawl_telemetry": {"target_reached": True, "swept_plan_version": "v2"}}
    policy = PlanningPolicy()
    before = iteration_decision(state, policy)
    assert before["action"] == "replan"
    state.update(revision_count=1, iteration_control=before)
    after = iteration_decision(state, policy)
    assert after["action"] == "report" and "evidence_conflicts" in after["gap_reasons"]
    assert compiler.should_revise({**state, "iteration_control": after}) == "generate_report"
    assert iteration_decision(dict(state, pending_approvals=["review"]), policy)["action"] == "pause"
    for other in [{"session": {"channels": ["web", "internal"]}}, {"use_internal_docs": True},
                  {"organization_research": {"purpose": "diligence"}}, {"crawl_telemetry": {}},
                  {"query_understanding": {"scope_contract": dict(scope, max_sources=3, target_fetched_pages=3)}},
                  {"collected_evidence": state["collected_evidence"][:1]}]:
        assert iteration_decision({**state, **other}, policy)["action"] == "replan"
