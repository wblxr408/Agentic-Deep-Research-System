"""A tool batch shares classification work, not worker data or future authority."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from app import data_governance as governance
from app import tool_handoff as tools
from app.channels.models import ChannelError
from app.graph.compiler import execute_tool_batch
from app.graph.state import deserialize_dag, serialize_dag
from app.planning_control import make_handoff, retained_material_by_node
from test_wide_sweep_coverage import page, state


OLD = "https://pilot.org/paper"
NEW = "https://journal.org/paper"
UNTRUSTED = "https://irrelevant.org/claim"


def batch():
    root = state()
    dag = deserialize_dag(root["dag"])
    dag.nodes[-1].query = OLD
    root.update(dag=serialize_dag(dag), current_executing_nodes=[node.node_id for node in dag.nodes],
                collected_evidence=[page(OLD, body=("Data for switch measurements " * 15) + UNTRUSTED).model_dump()])
    root["query_understanding"]["data_governance"] = governance.freeze_policy(
        root["user_query"], {"input_class": "internal"}, {}, None, {})
    return root, dag


def bind(root, dag):
    root["tool_handoffs"] = tools.prepare_handoffs(root, dag, root["current_executing_nodes"], 12, 60)


@pytest.fixture
def contexts(monkeypatch):
    built = []
    real = governance.network_context

    def observe(root):
        value = real(root)
        built.append(value)
        return value

    monkeypatch.setattr(governance, "network_context", observe)
    return built


def test_prepare_classifies_once_for_search_and_browser_with_per_request_bindings(contexts):
    root, dag = batch()
    bind(root, dag)
    assert len(contexts) == 1
    for node in dag.nodes:
        separate = make_handoff(root, node, call_allowance=4, seconds=60)
        bound = root["tool_handoffs"][node.node_id]
        assert bound["operation_id"] == separate["operation_id"]
        assert bound["call_allowance"] == 4
    assert "network_context" not in root["query_understanding"]


def test_send_rechecks_once_and_workers_do_not_share_mutable_grants(contexts):
    root, dag = batch()
    bind(root, dag)
    contexts.clear()
    payloads = [send.arg for send in execute_tool_batch(root)]
    assert len(payloads) == 3 and len(contexts) == 1
    assert not payloads[0]["collected_evidence"] and payloads[-1]["collected_evidence"] == root["collected_evidence"]
    grants = [p["query_understanding"]["network_context"] for p in payloads]
    grants[0]["approved_read_url_ids"].clear()
    for grant in grants[1:]:
        governance.authorize_network(OLD, grant, operation="read")
        with pytest.raises(ChannelError):
            governance.authorize_network(UNTRUSTED, grant, operation="read")
    assert "network_context" not in root["query_understanding"]


def test_material_change_before_send_rejects_stale_operation_then_rebinds(monkeypatch, contexts):
    root, dag = batch()
    bind(root, dag)
    old = root["tool_handoffs"]["first"]["operation_id"]
    root["collected_evidence"] = [page(NEW).model_dump()]
    stale = execute_tool_batch(root)[0].arg
    work = AsyncMock(return_value={})
    check = AsyncMock(return_value=True)
    monkeypatch.setattr(tools, "current_execution", check)
    rejected = asyncio.run(tools.bound_tool_node(work)(stale))
    assert rejected["tool_result_envelopes"][old]["rejection"] == "tool_query_context_binding_conflict"
    check.assert_not_called()
    work.assert_not_called()
    bind(root, dag)
    fresh = execute_tool_batch(root)[0].arg
    grant = fresh["query_understanding"]["network_context"]
    governance.authorize_network(NEW, grant, operation="read")
    with pytest.raises(ChannelError):
        governance.authorize_network(OLD, grant, operation="read")
    assert fresh["tool_handoff"]["operation_id"] != old
    assert len(contexts) == 4


def test_accepted_lineage_does_not_rebuild_network_grants_or_admit_other_owners(contexts):
    root, dag = batch()
    bind(root, dag)
    binding = root["tool_handoffs"]["first"]
    op = binding["operation_id"]
    evidence = page(NEW).model_dump()
    root["tool_result_envelopes"] = {
        op: {"binding": deepcopy(binding), "payload": {"collected_evidence": [evidence]}, "started": True}}
    contexts.clear()
    update = tools.accept_results(root)
    assert update["collected_evidence"] == [evidence]
    received = {**root, **update, "collected_evidence": root["collected_evidence"] + [evidence]}
    assert retained_material_by_node(received) == {"first": {evidence["evidence_id"]}}
    assert not contexts
    received["collected_evidence"] = root["collected_evidence"]
    assert not retained_material_by_node(received).get("first")
    received["session"] = {**root["session"], "owner_id": "other"}
    received["collected_evidence"] = [evidence]
    assert not retained_material_by_node(received)
    root["session"] = received["session"]
    bind(root, dag)
    rejected = tools.accept_results(root)
    assert rejected["accepted_tool_operations"][op]["reason"] == "result_binding_conflict"
    assert not rejected["collected_evidence"]


def test_narrower_frozen_context_wins_and_zero_budget_does_not_dispatch(contexts):
    root, dag = batch()
    assert tools.prepare_handoffs(root, dag, root["current_executing_nodes"], 0, 60) == {}
    root["query_understanding"]["network_context"] = {
        "data_class": "internal", "approved_read_url_ids": [], "approved_search_query_ids": []}
    bind(root, dag)
    for send in execute_tool_batch(root):
        with pytest.raises(ChannelError):
            governance.authorize_network(OLD, send.arg["query_understanding"]["network_context"], operation="read")
    assert not contexts
