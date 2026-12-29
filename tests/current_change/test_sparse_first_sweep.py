"""A productive but sparse first pass must not strand large public tasks in serial reads."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.planner import PlannerAgent
from app.agents.search import SearchAgent
from app.discovery_handoff import TRANSPORT_VERSION
from app.graph import compiler
from app.graph.state import DAGDefinition, PlanNode, StepStatus, deserialize_dag, serialize_dag
from test_wide_sweep_coverage import page, state


def _initial():
    current = state()
    current["plan_manifest"]["strategy"] = "hybrid"
    current.update(status="running", use_internal_docs=False)
    current["session"].update(channels=["web"], max_revisions=3)
    current["query_understanding"]["scope_contract"].update(
        max_sources=240, target_fetched_pages=240, target_discovered_urls=2400, crawl_waves=6)
    return current


def _sparse():
    current = _initial()
    dag = deserialize_dag(current["dag"])
    for node in dag.nodes:
        node.status = StepStatus.DONE
    current.update(dag=serialize_dag(dag), completed_nodes=[n.node_id for n in dag.nodes],
                   collected_evidence=[page(f"https://lab{i}.edu/results").model_dump() for i in range(31)],
                   crawl_telemetry=dict(swept_plan_version="p", target_reached=False, waves_completed=6,
                                        discovered_total=488, new_pages=31, fetched_total=31, retained_pages=0))
    current["query_understanding"]["research_strategy"] = {"source_followup": {
        "version": TRANSPORT_VERSION, "scope_tier": "deep_web", "max_sources": 240,
        "max_depth": 4, "topic_terms": ["switch", "buffer"], "work_selection": "distinct_primary_works_v1"}}
    current["collected_evidence"].append({
        "evidence_id": "lead", "source_url": "https://other.edu/switch-buffer.pdf",
        "source_title": "Switch buffer measurements", "source_type": "web",
        "source_backend": "duckduckgo", "collected_by": "search", "content": "Switch buffer measurements",
        "acquisition": {"coverage": "discovery_only"}})
    return current


@pytest.mark.parametrize("protected", [None, "conditional", "retry"])
def test_sparse_sweep_keeps_unsent_and_explicit_work(monkeypatch, protected):
    current = _initial()
    dag = deserialize_dag(current["dag"])
    if protected == "conditional":
        dag.nodes[1].depends_on = ["first"]
        dag.nodes[1].condition = "no_evidence"
    if protected == "retry":
        dag.nodes[0].retry_count = 1
    current["dag"] = serialize_dag(dag)

    async def sweep(self, query, **kwargs):
        kwargs["crawler"].budget.query_terms.add(kwargs["seed_queries"][0]["query"].casefold())
        rows = [page(f"https://lab{i}.edu/results") for i in range(31)]
        pages = [SimpleNamespace(lead=SimpleNamespace(
            canonical_url=ev.source_url, query="different", engine="index")) for ev in rows]
        failed = {"url1": "ConnectError", "url2": "http_status_429", "url3": "ConnectError",
                  "url4": "internal message with private URL"}
        return dict(evidence=rows, crawl_result=SimpleNamespace(pages=pages, failed_urls=failed), discovered_urls_count=488,
                    waves_completed=6, requests_dispatched=660, telemetry={"waves_completed": 6})

    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kwargs: None)
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", sweep)
    current.update(asyncio.run(compiler.wide_web_sweep_node(current)))
    assert current["crawl_telemetry"]["task_totals"]["fetch_failures"] == {
        "ConnectError": 2, "http_status_429": 1, "other": 1}
    sent, unsent, explicit = deserialize_dag(current["dag"]).nodes
    assert not sent.evidence_ids and not current["node_outcomes"]
    assert unsent.status == explicit.status == StepStatus.PENDING
    assert compiler.should_continue_dag(current) == "continue"
    if protected:
        assert sent.status == StepStatus.PENDING
    else:
        assert sent.status == StepStatus.SKIPPED and sent.last_error_category == "wide_web_query_exhausted"
        assert set(compiler.dag_executor_node(current)["current_executing_nodes"]) == {"other", "read"}


@pytest.mark.parametrize("stage", ["executor", "aggregator"])
def test_sparse_sweep_defers_only_optional_link_expansion(stage):
    def schedule(current):
        if stage == "executor":
            return compiler.dag_executor_node(current)
        return asyncio.run(compiler.dag_results_aggregator(current))

    current = _sparse()
    fallback = schedule({**current, "planning_policy": {"max_replans": 1}})
    assert [row["query"] for row in fallback["plan_manifest"]["source_reads"]] == [
        "https://other.edu/switch-buffer.pdf"]
    scheduled = schedule(current)
    assert scheduled["plan_manifest"]["plan_version"] == "p"
    assert compiler.should_continue_dag({**current, "dag": scheduled["dag"]}) == "replan"


def test_refill_uses_remaining_capacity_and_retains_one_review(monkeypatch):
    current = _sparse()
    assert compiler.should_continue_dag(current) == "replan"

    def plan(self, query, **kwargs):
        self.last_plan_reason = "bounded_model_plan"
        return DAGDefinition(dag_name="more", nodes=[
            PlanNode(node_id="lab", node_type="search", query="queue depth field studies")])

    monkeypatch.setattr(PlannerAgent, "create_dag", plan)
    update = compiler.replan_node(current)
    updated = {**current, **update, "collected_evidence": current["collected_evidence"], "node_outcomes": []}
    assert updated["revision_count"] == 1 and compiler._should_run_wide_web_sweep(updated)
    assert updated["agent_trace"][-1]["replan_diff"]["gap_reasons"] == ["public_read_shortfall"]
    updated["wide_discoveries"] = {str(i): f"candidate{i}.org" for i in range(488)}
    counts = []

    async def refill(self, query, **kwargs):
        counts.append((kwargs["target_discovered_urls"], kwargs["target_fetched_pages"],
                       len(kwargs["previous_evidence"])))
        rows = [page("https://lab1.edu/results"), page("https://new.edu/article")]
        return dict(evidence=rows, crawl_result=SimpleNamespace(pages=[]), discovered_urls_count=1300,
                    waves_completed=6, requests_dispatched=500, telemetry={})

    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kwargs: None)
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", refill)
    result = asyncio.run(compiler.wide_web_sweep_node(updated))
    assert counts == [(1912, 209, 31)]
    assert result["fetched_pages_count"] == 32
    assert [row["source_url"] for row in result["collected_evidence"]] == ["https://new.edu/article"]
    current.update(revision_count=1, plan_history=[dict(plan_version="p", reason="public_read_shortfall:refill")])
    assert compiler.should_continue_dag(current) == "analyst"


@pytest.mark.parametrize("patch", [
    {"new_pages": 0}, {"retained_pages": 31}, {"waves_completed": 5}, {"discovered_total": 2400},
    {"swept_plan_version": "other"}, {"task_totals": {"sweeps": 2}},
])
def test_partial_or_stalled_sweep_does_not_spend_a_replan(patch):
    current = _sparse()
    current["crawl_telemetry"].update(patch)
    assert compiler.should_continue_dag(current) == "analyst"


@pytest.mark.parametrize("patch", [
    {"planning_policy": {"max_replans": 1}}, {"planning_policy": {"strategy": "fixed"}},
    {"session": {"channels": ["web"], "max_revisions": 1}}, {"use_internal_docs": True},
    {"channel_call_allowance": 0}, {"guardrail_decision": {"enabled_tools": ["search"]}},
    {"evidence_access_gaps": ["requested source"]}, {"analysis_workflow": {"status": "running"}},
])
def test_sparse_pass_keeps_budget_approval_and_review_boundaries(patch):
    assert compiler.should_continue_dag({**_sparse(), **patch}) == "analyst"
