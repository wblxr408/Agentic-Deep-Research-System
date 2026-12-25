"""Package consumer cases for phase isolation and an optional local MCP tool."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import sys
from uuid import uuid4
from pathlib import Path

import asyncpg
import pytest

from app.config import get_settings
from app.graph.compiler import mcp_node
from app.skills.defaults import _bundled_methods
from app.skills.models import SkillMetaRecord, SkillContentRecord
from app.skills.parser import derive_coarse_terms
from app.skills.registry import SkillRegistry
from app.skills.stages import compile_stage_skills


async def bundled_registry(monkeypatch):
    async def offline():
        return None

    registry = SkillRegistry(str(uuid4()))
    monkeypatch.setattr(registry, "ensure_loaded", offline)
    monkeypatch.setattr(registry, "_get_redis_safe", offline)
    now = datetime.now(timezone.utc)
    metas = []
    for meta, markdown, body, sections in _bundled_methods():
        metas.append(
            SkillMetaRecord(
                id=meta.slug,
                metadata=meta,
                coarse_terms=derive_coarse_terms(meta),
                created_at=now,
                updated_at=now,
            )
        )
        registry._remember_content(
            SkillContentRecord(
                skill_id=meta.slug,
                version=meta.version,
                created_at=now,
                markdown_content=markdown,
                body=body,
                prompt=sections.get("prompt", ""),
                constraints=sections.get("constraints", ""),
            )
        )
    registry._rebuild_indexes(metas)
    return registry


@pytest.mark.asyncio
async def test_researcher_selects_cross_source_writing_without_extending_permissions(monkeypatch):
    registry = await bundled_registry(monkeypatch)
    selected = await registry.resolve_for_session(query="长程调研：跨来源比较多个城市的试点收益与分歧")
    stages = compile_stage_skills(
        selected.as_dict(), task_tools={"search"}, disciplines=[], template="markdown-v1", char_budget=12000
    )
    assert stages["ready"]
    assert stages["dispatch_tools"] == ["search"]
    assert any(
        e["has_model_content"] and e["loaded_references"] == ["comparison"]
        for e in stages["profiles"]["report"]["entries"]
    )
    assert all("comparison" not in e["loaded_references"] for e in stages["profiles"]["planner"]["entries"])


@pytest.mark.asyncio
async def test_packaged_workflow_links_scale_method_and_eligibility_in_a_real_sentence(monkeypatch):
    from app.api import research
    from types import SimpleNamespace
    from app.guardrails import build_guardrail_decision

    monkeypatch.setattr(research, "get_settings", get_settings)
    registry = await bundled_registry(monkeypatch)
    example = Path("config/examples/long-research.json").read_text(encoding="utf-8")
    request = research.ResearchRequest.model_validate_json(example)
    selected = (await registry.resolve_for_session(query=request.query)).as_dict()
    _, preview = await research._prepare_query_understanding(
        None,
        request,
        SimpleNamespace(id=str(uuid4())),
        selected,
        research.get_research_budget(research.normalize_research_length(request.output_length)),
        build_guardrail_decision(request.query),
    )
    assert preview["ready"] and preview["writing_plan"]["source_batch_size"] > 0
    assert len(preview["slots"]["scale"]["quantities"]) == 2
    assert "mcp" not in selected["effective_tool_allowlist"]
    assert any(
        "comparison" in row["loaded_references"]
        for row in selected["stage_compilation"]["profiles"]["report"]["entries"]
    )


@pytest.mark.asyncio
async def test_rates_use_only_declared_counts_and_never_turn_errors_into_evidence(monkeypatch):
    from app.governance import mcp

    conn = await asyncpg.connect(get_settings().database.url, timeout=6)

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield conn

    async def get_pool():
        return Pool()

    monkeypatch.setattr(mcp, "get_db_pool", get_pool)
    try:
        await conn.execute("""CREATE TEMP TABLE mcp_server_registry(server_id text, trust_status text,
           allowed_tools_json jsonb, read_only_default boolean, secret_policy_json jsonb, fingerprint text)""")
        policy = {
            "transport": {"kind": "stdio", "command": sys.executable, "args": ["-m", "app.metrics_mcp"]},
            "allowed_data_classes": ["public"],
        }
        await conn.execute(
            """INSERT INTO mcp_server_registry VALUES
            ('adrs-metrics','trusted','["compare_rates"]',true,$1,'test-v1')""",
            json.dumps(policy),
        )
        query = "adrs-metrics:compare_rates 10/100 15/100"

        async def compare(raw, proposed=None):
            return await mcp_node(
                {
                    "user_query": "比较试点前后两个同口径样本 " + raw,
                    "task_id": str(uuid4()),
                    "session": {"owner_id": str(uuid4())},
                    "executing_nodes": ["calc"],
                    "query_understanding": {"network_context": {"data_class": "public"}},
                    "dag": {
                        "dag_name": "comparison",
                        "nodes": [{"node_id": "calc", "node_type": "mcp", "query": proposed or raw}],
                    },
                }
            )

        result = await compare(query)
        assert result["node_outcomes"][0]["status"] == "success", result["node_outcomes"]
        values = json.loads(result["collected_evidence"][0]["content"])
        assert values["percentage_points"] == 5 and values["relative_change_percent"] == 50
        no_base = await compare("adrs-metrics:compare_rates 0/100 15/100")
        assert json.loads(no_base["collected_evidence"][0]["content"])["relative_change_percent"] is None
        for bad in [
            await compare(query, query + "0"),
            await compare("adrs-metrics:compare_rates 1/0 15/100"),
        ]:
            assert not bad["collected_evidence"]
            assert bad["node_outcomes"][0]["status"] == "terminal_error"
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_opt_in_metric_reaches_fixed_plan_only_for_a_configured_public_request(monkeypatch):
    from types import SimpleNamespace
    from app.api.research import (
        ResearchRequest,
        _prepare_query_understanding,
        get_research_budget,
        normalize_research_length,
    )
    from app.graph.compiler import _compile_execution_plan, _guardrail_question
    from app.api import research

    monkeypatch.setattr(research, "get_settings", get_settings)
    from app.guardrails import build_guardrail_decision
    from app.graph.state import DAGDefinition, PlanNode, StepStatus
    from app.governance import mcp

    conn = await asyncpg.connect(get_settings().database.url, timeout=6)

    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield conn

    async def get_pool():
        return Pool()

    monkeypatch.setattr(mcp, "get_db_pool", get_pool)
    command = "adrs-metrics:compare_rates 10/100 15/100"
    question = "长程调研，比较公开试点的延期率及其变化。\n" + command
    owner = SimpleNamespace(id=str(uuid4()))

    async def prepare(query, **extra):
        request = ResearchRequest(query=query, **extra)
        context = {}
        _, snapshot = await _prepare_query_understanding(
            conn,
            request,
            owner,
            context,
            get_research_budget(normalize_research_length(request.output_length)),
            build_guardrail_decision(query),
        )
        state = {
            "task_id": str(uuid4()),
            "session": {"execution_id": str(uuid4()), "owner_id": owner.id},
            "user_query": query,
            "skill_context": context,
            "query_understanding": snapshot,
        }
        state["guardrail_decision"] = build_guardrail_decision(_guardrail_question(state)).model_dump()
        fallback = DAGDefinition(
            dag_name="simple", nodes=[PlanNode(node_id="lookup", node_type="search", query="试点来源")]
        )
        plan, _ = _compile_execution_plan(state, fallback, SimpleNamespace(), "fixed")
        assert any(n.node_type == "search" and n.status == StepStatus.PENDING for n in plan.nodes)
        return state, [n for n in plan.nodes if n.node_type == "mcp" and n.status == StepStatus.PENDING]

    try:
        await conn.execute("""CREATE TEMP TABLE mcp_server_registry(server_id text PRIMARY KEY, trust_status text,
           transport text, endpoint text, allowed_tools_json jsonb, read_only_default boolean,
           secret_policy_json jsonb, fingerprint text)""")
        assert not (await prepare(question))[1]
        registration = Path("config/examples/adrs-metrics.sql").read_text(encoding="utf-8")
        await conn.execute(registration)
        assert not (await prepare("这个例子是什么含义 " + command + "？"))[1]
        assert not (await prepare(question, use_internal_docs=True))[1]
        assert not (await prepare(question, query_options={"data_policy": {"max_model_class": "public"}}))[1]
        state, calculations = await prepare(question)
        assert [n.query for n in calculations] == [command]
        assert not calculations[0].parallel
        node = calculations[0].model_copy(update={"query": "other:write"})
        result = await mcp_node(
            {
                **state,
                "dag": DAGDefinition(dag_name="changed", nodes=[node]).model_dump(),
                "executing_nodes": [node.node_id],
            }
        )
        assert (
            not result["collected_evidence"]
            and result["node_outcomes"][0]["error_category"] == "undeclared_comparison"
        )
        await conn.execute("UPDATE mcp_server_registry SET trust_status='untrusted'")
        await conn.execute(registration)
        assert not (await prepare(question))[1]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_optional_service_disconnect_and_empty_payload_cannot_invent_measurements(monkeypatch):
    from app.governance import mcp

    class Registry:
        @asynccontextmanager
        async def acquire(self):
            yield self

        async def fetchrow(self, *args):
            return {
                "trust_status": "trusted",
                "allowed_tools_json": ["compare_rates"],
                "read_only_default": True,
                "fingerprint": "local-v1",
                "secret_policy_json": {
                    "transport": {"kind": "stdio", "command": "python", "args": ["-m", "app.metrics_mcp"]},
                    "allowed_data_classes": ["public"],
                },
            }

    async def pool():
        return Registry()

    monkeypatch.setattr(mcp, "get_db_pool", pool)
    command = "adrs-metrics:compare_rates 10/100 15/100"
    for reply in [
        {},
        {"isError": False, "text": "{}"},
        ExceptionGroup("SDK transport", [BrokenPipeError("disconnect")]),
    ]:

        async def execute(request):
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(mcp, "build_default_mcp_executor", lambda: execute)
        result = await mcp_node(
            {
                "user_query": "比较延期数据\n" + command,
                "task_id": str(uuid4()),
                "session": {"owner_id": str(uuid4())},
                "executing_nodes": ["calc"],
                "query_understanding": {"network_context": {"data_class": "public"}},
                "dag": {
                    "dag_name": "comparison",
                    "nodes": [{"node_id": "calc", "node_type": "mcp", "query": command}],
                },
            }
        )
        assert not result["collected_evidence"]
        assert result["node_outcomes"][0]["status"] == "terminal_error"


@pytest.mark.parametrize("nodes,calls", [(2, 6), (6, 1)])
def test_optional_calculation_cannot_displace_the_source_or_synthesis(nodes, calls):
    from types import SimpleNamespace
    from app.graph.compiler import _compile_execution_plan
    from app.graph.state import DAGDefinition, PlanNode, StepStatus
    from app.query_understanding import interpret_query, QueryOptions, DeliveryRequest

    query = "调研延期数据与试点配置\nadrs-metrics:compare_rates 10/100 15/100"
    snapshot = interpret_query(
        query,
        QueryOptions(),
        DeliveryRequest(),
        owner_id="user",
        organization=None,
        skill_context={},
        request_limits={},
    )
    state = {
        "task_id": str(uuid4()),
        "user_query": query,
        "session": {"execution_id": str(uuid4())},
        "planning_policy": {"strategy": "fixed", "max_plan_nodes": nodes},
        "budget_state": {"max_tool_calls": calls},
        "query_understanding": snapshot,
        "skill_context": {
            "stage_compilation": {"ready": True, "dispatch_tools": ["search", "mcp"], "profiles": {}}
        },
    }
    plan = DAGDefinition(
        dag_name="limited", nodes=[PlanNode(node_id="s", node_type="search", query="试点来源")]
    )
    compiled, manifest = _compile_execution_plan(state, plan, SimpleNamespace(), "fixed")
    assert [n.node_type for n in compiled.nodes if n.status == StepStatus.PENDING] == ["search", "analyst"]
    assert any(
        a["reason"] == "optional_comparison_budget_reserved_for_sources" for a in manifest["adjustments"]
    )


def test_repeated_planner_proposals_cannot_multiply_one_user_calculation():
    from types import SimpleNamespace
    from app.graph.compiler import _compile_execution_plan
    from app.graph.state import DAGDefinition, PlanNode, StepStatus
    from app.query_understanding import interpret_query, QueryOptions, DeliveryRequest

    command = "adrs-metrics:compare_rates 10/100 15/100"
    query = "核对公开试点口径和数字\n" + command
    snapshot = interpret_query(
        query,
        QueryOptions(),
        DeliveryRequest(),
        owner_id="one",
        organization=None,
        skill_context={},
        request_limits={},
    )
    state = {
        "task_id": str(uuid4()),
        "user_query": query,
        "session": {"execution_id": str(uuid4())},
        "query_understanding": snapshot,
        "skill_context": {
            "stage_compilation": {"ready": True, "dispatch_tools": ["search", "mcp"], "profiles": {}}
        },
    }
    plan = DAGDefinition(
        dag_name="redundant",
        nodes=[
            PlanNode(node_id="s", node_type="search", query="试点来源"),
            PlanNode(node_id="wrong", node_type="mcp", query="other:tool"),
            PlanNode(node_id="calc", node_type="mcp", query=command),
            PlanNode(node_id="repeat", node_type="mcp", query=command),
        ],
    )
    compiled, _ = _compile_execution_plan(state, plan, SimpleNamespace(), "model")
    active = [n.query for n in compiled.nodes if n.node_type == "mcp" and n.status == StepStatus.PENDING]
    assert active == [command]
    state["collected_evidence"] = [
        {
            "evidence_id": "older",
            "source_type": "document",
            "collected_by": "browser",
            "acquisition": {
                "format": "mcp_tool_output",
                "server_id": "adrs-metrics",
                "tool_name": "compare_rates",
            },
            "content": "本次比较结果",
        }
    ]
    second, _ = _compile_execution_plan(state, plan, SimpleNamespace(), "replan")
    assert not [n for n in second.nodes if n.node_type == "mcp" and n.status == StepStatus.PENDING]
