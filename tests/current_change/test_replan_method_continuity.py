"""Use the planner's actual method selection and the compiler's resulting analyst calls."""
import json
from types import SimpleNamespace as NS

import pytest
import test_compiled_reading_reuse as reading
from test_compiled_reading_reuse import skills, task

from app.agents import planner
from app.graph import compiler

analyze = reading.analyze


def plan(state, monkeypatch, **selection):
    result = {"nodes": [{"query": "queue delay measurement", "node_type": "search"}], **selection}
    model = NS(choices=[NS(message=NS(content=json.dumps(result)), finish_reason="stop")],
               usage={"prompt_tokens": 230, "completion_tokens": 50, "total_tokens": 280})
    monkeypatch.setattr(planner, "call_chat_with_fallback", lambda *_a, **_kw: (model, "local-model", False))
    monkeypatch.setattr(planner, "get_settings", lambda: NS(llm=NS(provider="agnes", model="local-model")))
    agent = planner.PlannerAgent()
    agent.stage_skill_compilation = state["skill_context"]["stage_compilation"]
    agent.routed_fallback = None
    agent._client = NS()
    dag = agent.create_dag(state["user_query"])
    assert agent.last_plan_reason == "bounded_model_plan" and agent.method_catalog_offered
    reason = ("revision_request:" if state.get("plan_manifest") else "") + agent.last_plan_reason
    _, state["plan_manifest"] = compiler._compile_execution_plan(state, dag, agent, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["omitted", "explicit", "malformed", "registry", "tampered", "execution"])
async def test_supplementary_plan_preserves_only_valid_same_execution_reading_methods(change, monkeypatch, analyze):
    state = task()
    plan(state, monkeypatch, method_choices=[dict(stage="analyst", skill_ids=["method-0"], reason="Assess delay")])
    initial, first = await analyze(state)
    assert len(initial) == 2 and "dimension 0" in first and "dimension 3" not in first
    update = {}
    if change == "explicit":
        update["method_choices"] = [dict(stage="analyst", skill_ids=["method-3"], reason="Other measure")]
    elif change == "registry":
        state["skill_context"] = skills(revision=2)
    elif change == "malformed":
        update["method_choices"] = None
    elif change == "tampered":
        state["plan_manifest"]["question_method_plan"]["decisions"][0]["reason"] = "Untrusted"
    elif change == "execution":
        state["session"]["execution_id"] = "other-execution"
    plan(state, monkeypatch, **update)
    again, second = await analyze(state)
    if change == "omitted":
        assert again == [] and "dimension 3" not in second
        assert any(row["reason"] == "retained_analyst_method_selection"
                   for row in state["plan_manifest"]["adjustments"])
    else:
        assert again == initial and "dimension 3" in second


@pytest.mark.asyncio
async def test_long_pages_keep_their_reading_window_across_a_realistic_refill(monkeypatch, analyze):
    state = task(pages=240)
    state["query_understanding"]["scope_contract"]["reading_budget_bytes"] = 432000
    all_pages = state["collected_evidence"]
    for i, item in enumerate(all_pages):
        item["content"] = " ".join(
            f"Trial {i} queue delay at step {j} under heavy load compared to baseline."
            for j in range(100))
    state["collected_evidence"] = all_pages[:219]
    plan(state, monkeypatch, method_choices=[dict(stage="analyst", skill_ids=["method-0"], reason="Assess delay")])
    initial, _ = await analyze(state)
    assert sorted(n for group in initial for n in group) == list(range(1, 220))
    for end in (223, 240):
        start = len(state["collected_evidence"])
        state["collected_evidence"] = all_pages[:end]
        plan(state, monkeypatch)
        reads, summary = await analyze(state)
        assert sorted(n for group in reads for n in group) == list(range(start+1, end+1))
        assert state["analysis_workflow"]["map_reuse"]["reused_sources"] == start
        payload = json.loads(next(line for line in reversed(summary.splitlines()) if line.startswith("{")))
        assert sorted(n for d in payload["facet_digests"] for n in d["citation_ids"]) == list(range(1, end+1))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["unchanged", "auto_projection", "different_gap",
                                    "lost_body", "private", "policy", "user_method"])
async def test_web_reading_isolated_from_a_blocked_discovery(change, monkeypatch, analyze):
    from copy import deepcopy
    from app.data_governance import freeze_policy

    state = task()
    state["session"]["channels"] = ["web"]
    state["query_understanding"]["data_governance"] = freeze_policy(
        state["user_query"], {"input_class": "public"}, {"channels": ["web"]}, None, {})
    bad = deepcopy(state["collected_evidence"][0])
    bad.update(evidence_id="blocked", source_url="http://untrusted.org/article",
               content="Blocked material must not reach synthesis.")
    bad["acquisition"]["coverage"] = "full_text" if change == "lost_body" else "discovery_only"
    state["collected_evidence"].append(bad)
    if change == "private":
        state["use_internal_docs"] = True
    if change == "user_method":
        entries = state["skill_context"]["stage_compilation"]["profiles"]["analyst"]["entries"]
        entries[0]["activation"] = "explicit_user_selection"
    plan(state, monkeypatch)
    initial, _ = await analyze(state)
    assert sorted(n for group in initial for n in group) == list(range(1, 13))
    if change == "different_gap":
        bad["source_url"] = "http://untrusted.org/other"
    if change == "policy":
        state["guardrail_decision"] = {"enabled_tools": ["browser"]}
    if change in {"auto_projection", "user_method"}:
        plan(state, monkeypatch, method_choices=[dict(stage="analyst", skill_ids=["method-0"], reason="Focus")])
    reads, summary = await analyze(state)
    assert state["evidence_access_gaps"] == [
        {"evidence_id": "blocked", "reason": "current_public_source_scope_not_established"}]
    assert "Blocked material" not in summary and "untrusted.org" not in summary
    if change in {"unchanged", "auto_projection"}:
        assert reads == []
        assert state["analysis_workflow"]["map_reuse"]["reused_sources"] == 12
        if change == "auto_projection":
            assert "dimension 0" in summary and "dimension 3" not in summary
    else:
        assert reads == initial
