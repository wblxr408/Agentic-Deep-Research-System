"""Consumer-visible failures from the deep-web workflow incident."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents import analyst, planner
from app.core.time import utc_now_naive
from app.graph.state import Evidence
from app.guardrails import build_guardrail_decision
from app.skills import registry
from app.skills.models import SkillContentRecord, SkillMetaRecord, SkillMetadata


def _response(data):
    choice = SimpleNamespace(message=SimpleNamespace(content=json.dumps(data)), finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=None), "test-model", False


async def test_cold_skill_selection_survives_unresponsive_cache(monkeypatch):
    now = utc_now_naive()
    ids = [f"research-{i}" for i in range(5)]
    metas = [
        SkillMetaRecord(
            id=key, metadata=SkillMetadata(name=key, slug=key, description="Source review"),
            created_at=now, updated_at=now,
        )
        for key in ids
    ]
    contents = {
        (key, 1): SkillContentRecord(
            skill_id=key, version=1, markdown_content="", body="", prompt=key, created_at=now,
        )
        for key in ids
    }

    async def stalled(*args, **kwargs):
        await asyncio.sleep(4)
        raise TimeoutError

    redis = SimpleNamespace(get=AsyncMock(side_effect=stalled), set=AsyncMock(side_effect=stalled))
    monkeypatch.setattr(registry, "get_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(registry, "read_generation", AsyncMock(return_value=1))
    monkeypatch.setattr(registry, "list_skill_meta", AsyncMock(return_value=metas))
    monkeypatch.setattr(registry, "get_skill_content_batch", AsyncMock(return_value=contents))
    skills = registry.SkillRegistry("owner")
    try:
        async with asyncio.timeout(1.5):
            selection = await skills.resolve_for_session(query="RDMA", manually_enabled_skill_ids=ids)
    except TimeoutError:
        pytest.fail("Research setup stalled on its optional Redis cache")
    assert set(selection.effective_skill_ids) == set(ids)
    assert set(selection.effective_prompt_sections["prompt"].split()) == set(ids)
    assert redis.get.await_count == 1 and not redis.set.await_count


def test_default_deep_planning_accepts_serialized_policy(monkeypatch):
    agent = planner.PlannerAgent()
    agent._client = object()
    agent.routed_fallback = None
    monkeypatch.setattr(planner, "call_chat_with_fallback", lambda *args, **kwargs: _response({
        "dag_name": "public research", "nodes": [{"node_type": "search", "query": "RDMA switching"}],
    }))
    policy = build_guardrail_decision("Compare transport approaches").model_dump(mode="json")
    try:
        dag = agent.create_dag(
            "Compare transport approaches", use_internal_docs=False,
            scope_contract={"tier": "deep_web"}, guardrail_decision=policy,
        )
    except AttributeError as error:
        pytest.fail(f"Persisted guardrails prevented planning: {error}")
    assert any(node.query == "RDMA switching" for node in dag.nodes)
    assert not any(node.node_type == "rag" for node in dag.nodes)


def _analyst(monkeypatch):
    agent = analyst.AnalystAgent()
    agent._client = object()
    agent.routed_fallback = None
    responses = iter([
        {
            "findings": [
                {"claim": "fabricated", "citation_ids": [999]},
                {"claim": "unattributed"},
                {"claim": "bool", "citation_ids": [True]},
                {"claim": "supported", "citation_ids": [1]},
            ],
            "data_points": [{"value": 10, "citation_id": 999}, {"value": 5, "citation_id": 1}],
            "conflicts": [{"claim_a": "fake", "citation_a": 999, "citation_b": 1}],
        },
        {"analysis_text": "Supported [citation:1]"},
    ])
    monkeypatch.setattr(analyst, "call_chat_with_fallback", lambda *a, **kw: _response(next(responses)))
    evidence = [Evidence(
        source_url="https://example.org/rdma", source_title="RDMA switching",
        content="Measured throughput for the test cluster was 5 Gbps. " * 18,
        acquisition={"coverage": "full_text"}, collected_by="browser",
    )]
    return agent, evidence


@pytest.mark.parametrize("use_async", [False, True])
async def test_wide_web_checkpoints_have_a_completed_stage(monkeypatch, use_async):
    agent, evidence = _analyst(monkeypatch)
    progress = []
    kwargs = dict(scope_contract={"tier": "deep_web"}, on_progress=progress.append)
    if use_async:
        result = await agent.analyze_wide_web_hierarchical_async("RDMA", evidence, **kwargs)
    else:
        result = agent.analyze("RDMA", evidence, **kwargs)
    assert result == "Supported [citation:1]"
    assert progress and progress[0].get("status") == "running"
    assert "wide_web_map_completed" in progress[0]["completed"]
    assert progress[0]["batches"] == 1


def test_invalid_batch_citations_do_not_turn_into_source_one(monkeypatch):
    agent, evidence = _analyst(monkeypatch)
    result = agent.analyze("RDMA", evidence, scope_contract={"tier": "deep_web"})
    assert result == "Supported [citation:1]"
    assert agent.last_context_manifest["distilled_counts"] == {
        "findings": 1, "data_points": 1, "conflicts": 0, "gaps": 0,
    }

async def test_initial_install_keeps_preview_id_valid_until_the_owner_changes_skills(monkeypatch):
    generation = 0
    async def install(*args, **kwargs):
        nonlocal generation
        generation = max(1, generation)
        return []
    async def read(*args):
        return generation
    monkeypatch.setattr(registry, "read_generation", read)
    monkeypatch.setattr(registry, "list_skill_meta", install)
    monkeypatch.setattr(registry, "get_redis", AsyncMock(return_value=None))
    skills = registry.SkillRegistry("new-owner")
    preview = await skills.resolve_for_session(query="Network telemetry")
    submission = await skills.resolve_for_session(query="Network telemetry")
    assert preview.registry_revision == submission.registry_revision
    generation += 1
    changed = await skills.resolve_for_session(query="Network telemetry")
    assert changed.registry_revision != preview.registry_revision
    fresh = await registry.SkillRegistry("new-owner").resolve_for_session(query="Network telemetry")
    assert fresh.registry_revision == changed.registry_revision
