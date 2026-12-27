"""Check model-to-plan reference binding without a network or model request."""
import json
from types import SimpleNamespace

import pytest

from app.agents.planner import PlannerAgent
from app.research_perspectives import perspective_manifest


def plan(refs):
    return {
        "dag_name": "Network evaluation",
        "perspectives": [
            {"perspective_id": "tcp_delay", "label": "Queue latency",
             "question": "What are the measured delays?", "rationale": "Compare like workloads."},
            {"perspective_id": "design", "label": "Isolation mechanisms",
             "question": "How are queues isolated?", "rationale": "Identify the mechanism."},
        ],
        "nodes": [{"node_id": "delays", "node_type": "search", "query": "TCP latency data",
                   "perspective_ids": refs}],
        "edges": [],
    }


def test_model_plan_preserves_declared_questions_and_query_without_fixed_fallback(monkeypatch):
    agent = PlannerAgent()
    agent._client = SimpleNamespace(base_url=None)
    agent.routed_fallback = None
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=json.dumps(plan([" TCP-Delay ", "Isolation mechanisms"]))))])
    monkeypatch.setattr("app.agents.planner.call_chat_with_fallback", lambda *a, **kw: (response, "fixture", False))
    monkeypatch.setattr("app.agents.planner.collect_usage_metrics", lambda **kw: {})
    dag = agent.create_dag("Compare TCP queue isolation", scope_contract={"tier": "deep_web"})
    assert agent.last_plan_reason == "bounded_model_plan"
    assert dag.nodes[0].query == "TCP latency data"
    assert dag.nodes[0].perspective_ids == ["tcp_delay", "design"]
    assert [(q["perspective_id"], q["node_ids"]) for q in perspective_manifest(dag)] == [
        ("tcp_delay", ["delays"]), ("design", ["delays"]),
    ]


@pytest.mark.parametrize("refs", [["other"], ["p1"], ["tcp_delay", "TCP Delay"], ["Queue latency"]])
def test_unknown_duplicate_or_ambiguous_perspective_is_not_guessed(refs):
    payload = plan(refs)
    payload["perspectives"][1]["label"] = "Queue latency"
    with pytest.raises(ValueError):
        PlannerAgent()._parse_dag(payload, "Compare TCP queues")


def test_exact_identifier_wins_and_unrelated_references_stay_strict():
    payload = plan(["tcp_delay"])
    payload["perspectives"][1]["label"] = "tcp_delay"
    payload["nodes"][0]["depends_on"] = ["UNDECLARED"]
    dag = PlannerAgent()._parse_dag(payload, "Compare TCP queues")
    assert dag.nodes[0].perspective_ids == ["tcp_delay"]
    assert dag.nodes[0].depends_on == ["UNDECLARED"]
    payload["nodes"][0]["source_ids"] = ["tcp_delay"]
    with pytest.raises(ValueError):
        PlannerAgent()._parse_dag(payload, "Compare TCP queues")
