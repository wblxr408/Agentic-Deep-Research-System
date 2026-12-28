"""An unfinished deep-web pass should not require two full analyses."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import data_governance
from app.agents.planner import PlannerAgent
from app.agents.search import SearchAgent
from app.graph import compiler
from app.graph.state import DAGDefinition, PlanNode, StepStatus, deserialize_dag, merge_lists, serialize_dag
from app.planning_control import make_handoff
from app.query_understanding import identity
from test_wide_sweep_coverage import page, state


def partial():
    current = state()
    current["session"].update(channels=["web"], max_revisions=3)
    current["query_understanding"]["scope_contract"].update(
        target_fetched_pages=240, max_sources=240, target_discovered_urls=2400, crawl_waves=6)
    prior = [page(f"https://host{n}.org/study").model_dump() for n in range(216)]
    dag = deserialize_dag(current["dag"])
    for node in dag.nodes:
        node.status = StepStatus.DONE
    current.update(status="running", use_internal_docs=False, dag=serialize_dag(dag),
                   completed_nodes=[n.node_id for n in dag.nodes], collected_evidence=prior,
                   wide_search_terms=["switch buffer measurements"],
                   crawl_telemetry=dict(swept_plan_version="p", waves_completed=6, target_reached=False,
                                        discovered_total=1600, fetched_total=216, target_fetched_pages=240))
    return current


@pytest.mark.parametrize("case", ["auto", "new", "requested", "review", "discussion", "other_plan"])
def test_refill_does_not_queue_previously_dispatched_automatic_anchors(monkeypatch, case):
    current = partial()
    dag = deserialize_dag(state()["dag"])
    anchor = dag.nodes[0]
    if case != "requested":
        anchor.node_id = "discover_" + identity({"query": anchor.query})[:20]
    current.update(dag=serialize_dag(dag), completed_nodes=[], revision_count=1,
                   plan_history=[dict(plan_version="p", reason="public_read_shortfall:bounded_model_plan")],
                   wide_search_terms=[anchor.query.casefold()])
    current["crawl_telemetry"]["swept_plan_version"] = "initial"
    if case == "new":
        current["wide_search_terms"] = ["some other topic"]
    if case == "review":
        current["plan_history"][-1]["reason"] = "revision_request:bounded_model_plan"
    if case == "other_plan":
        current["plan_history"][-1]["plan_version"] = "obsolete"
    if case == "discussion":
        current["session"]["discussion_acquisition"] = {"max_reads": 2}

    async def collect(self, query, **kwargs):
        assert kwargs["previous_queries"] == set(current["wide_search_terms"])
        return dict(evidence=[], crawl_result=SimpleNamespace(pages=[]), discovered_urls_count=1700,
                    waves_completed=6, requests_dispatched=90, telemetry={})

    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kwargs: None)
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", collect)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    previous, new_search, explicit = deserialize_dag(result["dag"]).nodes
    assert new_search.status == explicit.status == StepStatus.PENDING
    assert not previous.evidence_ids and not result["crawl_telemetry"]["target_reached"]
    if case == "auto":
        assert previous.status == StepStatus.SKIPPED
        assert previous.last_error_category == "wide_web_query_exhausted"
        assert result["completed_nodes"] == [previous.node_id]
    else:
        assert previous.status == StepStatus.PENDING


@pytest.mark.parametrize("sent,discovered", [(True, 161), (False, 161), (True, 160)])
def test_exhausted_allocation_honors_actual_dispatch_after_duplicate_urls(monkeypatch, sent, discovered):
    current = partial()
    current["crawl_telemetry"]["swept_plan_version"] = "older"
    previous = {data_governance.read_identity(row["source_url"]): f"host{i}.org"
                for i, row in enumerate(current["collected_evidence"])}
    previous.update({str(i): "archive.org" for i in range(2239 - len(previous))})
    current.update(dag=state()["dag"], completed_nodes=[], revision_count=3,
                   wide_search_terms=[], wide_discoveries=previous)

    async def collect(self, query, **kwargs):
        assert kwargs["target_discovered_urls"] == 161
        if sent:
            kwargs["crawler"].budget.query_terms.add(kwargs["seed_queries"][0]["query"].casefold())
        # A previous index also returned these URLs. Their union is still
        # below 2400 even when this plan used all 161 available places.
        return dict(evidence=[], crawl_result=SimpleNamespace(pages=[]), discovered_urls_count=discovered,
                    waves_completed=5, requests_dispatched=278, telemetry={})

    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kwargs: None)
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", collect)
    result = asyncio.run(compiler.wide_web_sweep_node(current))
    previous, unsent, explicit = deserialize_dag(result["dag"]).nodes
    assert unsent.status == explicit.status == StepStatus.PENDING
    assert not result["crawl_telemetry"]["discovery_limit_reached"]
    assert not previous.evidence_ids
    assert previous.status == (StepStatus.SKIPPED if sent and discovered == 161 else StepStatus.PENDING)


def test_replan_for_missing_pages_before_analysis_then_return_to_analysis(monkeypatch):
    current = partial()
    assert compiler.should_continue_dag(current) == "replan"
    briefs = []

    def plan(self, query, **kwargs):
        briefs.append(kwargs["revision_focus"])
        self.last_plan_reason = "bounded_model_plan"
        return DAGDefinition(dag_name="more", nodes=[
            PlanNode(node_id="new", node_type="search", query="switch queue depth tests")])

    monkeypatch.setattr(PlannerAgent, "create_dag", plan)
    result = compiler.replan_node(current)
    assert briefs and "24" in briefs[0] and "240" in briefs[0]
    assert result["revision_count"] == 1 and result["plan_manifest"]["plan_version"] != "p"
    assert result["agent_trace"][-1]["replan_diff"]["gap_reasons"] == ["public_read_shortfall"]
    assert result["retained_synthesis"] is None
    updated = {**current, **result, "collected_evidence": current["collected_evidence"],
               "node_outcomes": merge_lists([], result["node_outcomes"])}
    assert compiler._should_run_wide_web_sweep(updated)
    current["revision_count"] = result["revision_count"]
    assert compiler.should_continue_dag(current) == "analyst"


@pytest.mark.parametrize("overrides", [
    {"planning_policy": {"autonomy": "single_pass"}},
    {"planning_policy": {"strategy": "fixed"}},
    {"planning_policy": {"max_replans": 0}},
    {"session": {"channels": ["web"], "max_revisions": 0}},
    {"session": {"channels": ["web"], "discussion_acquisition": {"max_reads": 1}}},
    {"budget_state": {"hard_stop_reason": "time"}},
    {"channel_call_allowance": 0},
    {"guardrail_decision": {"enabled_tools": ["search"]}},
    {"organization_research": {"scope": {"entities": []}}},
    {"use_internal_docs": True},
    {"analysis": "Already reviewed"},
    {"plan_manifest": {"plan_version": "newer"}},
])
def test_no_early_replan_outside_allowed_initial_public_sweep(overrides):
    assert compiler.should_continue_dag({**partial(), **overrides}) == "analyst"


@pytest.mark.parametrize("case,expected", [
    ("active", "replan"), ("exhausted", "analyst"), ("final_revision", "analyst"),
    ("stalled", "analyst"), ("superseded", "analyst"), ("verification", "analyst"),
    ("no_reserve", "analyst"), ("unchanged_reads", "analyst"),
])
def test_another_productive_sweep_before_synthesis_keeps_one_review_round(case, expected):
    current = partial()
    current["collected_evidence"] += [page(f"https://additional{n}.org/report").model_dump() for n in range(12)]
    current["crawl_telemetry"].update(retained_pages=193, new_pages=35, fetched_total=228)
    current.update(revision_count=1, plan_history=[dict(reason="public_read_shortfall:bounded_model_plan",
                                                      plan_version="p")])
    if case == "exhausted":
        current["planning_policy"] = {"max_replans": 1}
    if case == "final_revision":
        current["session"]["max_revisions"] = 2
    if case == "no_reserve":
        current["planning_policy"] = {"max_replans": 2}
    if case == "stalled":
        current["crawl_telemetry"]["new_pages"] = 0
    if case == "unchanged_reads":
        current["crawl_telemetry"]["retained_pages"] = 228
    if case == "superseded":
        current["plan_history"][0]["plan_version"] = "old"
    if case == "verification":
        current["plan_history"][0]["reason"] = "revision_request:bounded_model_plan"
    assert compiler.should_continue_dag(current) == expected


def test_wait_for_explicit_work_and_respect_discovery_and_read_limits():
    current = partial()
    dag = deserialize_dag(current["dag"])
    dag.nodes[-1].status = StepStatus.PENDING
    current["completed_nodes"].pop()
    current["dag"] = serialize_dag(dag)
    assert compiler.should_continue_dag(current) == "continue"
    current = partial()
    assert compiler.should_continue_dag({**current, "pending_approvals": [{"node_id": "read"}]}) == "approval_reviewer"
    current["crawl_telemetry"]["discovered_total"] = 2400
    assert compiler.should_continue_dag(current) == "analyst"
    current["crawl_telemetry"]["discovered_total"] = 1600
    current["collected_evidence"] += [page(f"https://another{n}.org/").model_dump() for n in range(24)]
    assert compiler.should_continue_dag(current) == "analyst"


def test_transient_planner_failure_preserves_first_reads_for_normal_analysis(monkeypatch):
    current = partial()

    def unavailable(*args, **kwargs):
        raise TimeoutError("provider busy")

    monkeypatch.setattr(PlannerAgent, "create_dag", unavailable)
    assert compiler.should_continue_dag(current) == "replan"
    update = compiler.replan_node(current)
    assert update["iteration_control"]["action"] == "analyst"
    assert update["iteration_control"]["replan_failure"]["next_stage"] == "analyst"
    assert update["revision_count"] == 1
    assert len({**current, **update}["collected_evidence"]) == 216


def test_one_network_context_per_sweep_binds_every_seed_and_expires_between_sweeps(monkeypatch):
    current = state()
    current["collected_evidence"] = [page("https://retained.org/one").model_dump()]
    nodes = deserialize_dag(current["dag"]).nodes[:2]
    expected = {make_handoff(current, n, call_allowance=5, seconds=10)["operation_id"] for n in nodes}
    real = data_governance.network_context
    contexts = []

    def observe(snapshot):
        value = real(snapshot)
        contexts.append(value)
        return value

    async def collect(self, query, **kwargs):
        assert kwargs["network_context"] == contexts[-1]
        rows = [page(f"https://new{n}.org/one") for n in range(2)]
        pages = [SimpleNamespace(lead=SimpleNamespace(
            canonical_url=ev.source_url, query=kwargs["seed_queries"][n]["query"], engine="index"))
            for n, ev in enumerate(rows)]
        return dict(evidence=rows, crawl_result=SimpleNamespace(pages=pages), discovered_urls_count=8,
                    waves_completed=1, requests_dispatched=4, telemetry={})

    monkeypatch.setattr(data_governance, "network_context", observe)
    monkeypatch.setattr(compiler, "refresh_kill_switches", AsyncMock())
    monkeypatch.setattr(SearchAgent, "_check_wide_web_control", lambda **kwargs: None)
    monkeypatch.setattr(SearchAgent, "execute_wide_web_research_async", collect)
    first = asyncio.run(compiler.wide_web_sweep_node(current))
    assert set(first["accepted_tool_operations"]) == expected
    assert len(contexts) == 1
    current["collected_evidence"] = [page("https://retained.org/two").model_dump()]
    second = asyncio.run(compiler.wide_web_sweep_node(current))
    assert len(contexts) == 2 and contexts[0]["approved_read_url_ids"] != contexts[1]["approved_read_url_ids"]
    assert set(second["accepted_tool_operations"]).isdisjoint(expected)
