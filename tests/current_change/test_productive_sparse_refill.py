"""An incomplete but productive refill must not divert the next slot to browser fan-out."""

import asyncio

import pytest

from app.graph import compiler
from test_sparse_first_sweep import _sparse
from test_wide_sweep_coverage import page


def _after_refill():
    state = _sparse()
    state.update(revision_count=1, plan_history=[{
        "plan_version": "p", "reason": "public_read_shortfall:bounded_model_plan",
    }])
    state["crawl_telemetry"].update(
        task_totals={"sweeps": 2}, discovered_total=1481, fetched_total=176,
        retained_pages=174, new_pages=2,
    )
    state["collected_evidence"][:-1] = [
        page(f"https://lab{i % 62}.edu/results/{i}").model_dump() for i in range(176)
    ]
    return state


@pytest.mark.parametrize("stage", ["executor", "aggregator"])
def test_keep_64_remaining_slots_for_a_wide_refill_before_optional_browsing(stage):
    state = _after_refill()
    update = (compiler.dag_executor_node(state) if stage == "executor"
              else asyncio.run(compiler.dag_results_aggregator(state)))
    assert not update["plan_manifest"].get("source_reads")
    assert compiler.should_continue_dag({**state, "dag": update["dag"]}) == "replan"


@pytest.mark.parametrize("change", [
    {"revision_count": 2}, {"planning_policy": {"max_replans": 2}},
    {"session": {"channels": ["web"], "max_revisions": 2}},
    {"plan_history": [{"reason": "revision_request:bounded_model_plan", "plan_version": "p"}]},
    {"channel_call_allowance": 0}, {"use_internal_docs": True},
    {"guardrail_decision": {"enabled_tools": ["search"]}},
])
def test_reserved_review_and_authority_limits_still_apply(change):
    assert compiler.should_continue_dag({**_after_refill(), **change}) == "analyst"


@pytest.mark.parametrize("change", [
    {"new_pages": 0, "retained_pages": 176}, {"retained_pages": 176},
    {"task_totals": {"sweeps": 1}}, {"task_totals": {}},
    {"waves_completed": 5}, {"discovered_total": 2400},
])
def test_stale_or_exhausted_refill_cannot_defer_optional_reads(change):
    state = _after_refill()
    state["crawl_telemetry"].update(change)
    assert compiler.should_continue_dag(state) == "analyst"
    assert compiler.dag_executor_node(state)["plan_manifest"]["source_reads"]
