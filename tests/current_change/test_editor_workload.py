"""Count usable original sources at the operation boundary without changing report inputs."""
import json
from types import SimpleNamespace

import pytest

from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.long_report import write_long_report


class LocalTransport:
    def __init__(self, *, repair=False):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.complete))
        self.repair = repair
        self.operations = []
        self.requests = []

    def complete(self, **request):
        self.requests.append(request)
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "sources" in data:
            # Two independent observations from one original. Two other
            # originals are explicitly excluded after reading.
            notes = [
                {"citation": n, "quote": 1, "finding": "Measured a baseline", "condition": "trial", "role": role}
                for n, role in [(1, "support"), (1, "limit"), (2, "excluded"), (3, "support"), (4, "excluded")]
            ]
            response = {"notes": notes}
        else:
            assert sorted(n["citation"] for n in data["notes"]) == [1, 1, 3]
            assert all("trial" in n["quote"] for n in data["notes"])
            heading = "References" if self.repair and "revision" not in data else "Comparison"
            response = {
                "title": "Load experiment",
                "lead": {"text": "The first trial used a baseline.", "citations": [1]},
                "sections": [{"heading": heading, "paragraphs": [
                    {"text": "The third trial tested the alternative.", "citations": [3]},
                ]}],
            }
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(response)), finish_reason="stop")])


class RecordingClient(LocalTransport):
    def with_operation(self, operation, *, content_unit_id=None, source_count=0):
        self.operations.append((operation, source_count))
        return self


class LegacyClient(LocalTransport):
    def with_operation(self, operation, *, content_unit_id=None):
        self.operations.append(operation)
        return self


def compose(client):
    originals = [
        Evidence(evidence_id=f"study-{i}", source_url=f"https://lab{i}.example.org/trial",
                 source_title=f"Study {i}", collected_by="browser",
                 content=f"Study {i} conducted a trial comparing a baseline with an alternative. " * 12,
                 acquisition={"coverage": "full_text"})
        for i in range(1, 5)
    ]
    manifest = {}
    report = write_long_report(
        question="Compare the load trials.", analysis="Review the trials.", evidence=originals,
        system="", client=client, model="agnes-3.0-pro", budget=ModelTokenBudget(None),
        located_spans={}, retained={}, on_section=lambda *_: None, manifest=manifest, editor_context={},
        scope_contract={"tier": "deep_web"},
    )
    assert manifest["selected_sources"] == 4
    assert manifest["excluded_citations"] == [2, 4]
    assert manifest["cited_sources"] == [1, 3]
    assert [row["citation_ids"] for row in extract_claims(report)] == [[1], [3]]
    assert "The first trial used a baseline. [citation:1]" in report
    assert "The third trial tested the alternative. [citation:3]" in report
    for request in client.requests:
        assert "source_count" not in request
        assert all("source_count" not in m["content"] for m in request["messages"])


@pytest.mark.parametrize("repair", [False, True])
def test_only_editor_operations_receive_distinct_eligible_source_count(repair):
    client = RecordingClient(repair=repair)
    compose(client)
    expected = [("long_reading", 0), ("long_editing", 2)]
    if repair:
        expected.append(("long_editing_repair", 2))
    assert client.operations == expected


def test_existing_custom_client_keeps_operation_binding_without_workload_parameter():
    client = LegacyClient(repair=True)
    compose(client)
    assert client.operations == ["long_reading", "long_editing", "long_editing_repair"]


def test_plain_custom_transport_does_not_need_a_budget_adapter():
    client = LocalTransport()
    compose(client)
    assert len(client.requests) == 2
