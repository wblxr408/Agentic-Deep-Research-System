"""Exercise the report writer at the same field failure as Agnes run 6."""
import json
from types import SimpleNamespace

import pytest

from app.agents.report import ReportContractError
from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget, TokenBudgetExceeded
from app.long_report import write_long_report


class Editor:
    def __init__(self, references, correction=None, *, finish="stop"):
        self.references = references
        self.correction = correction
        self.finish = finish
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def with_operation(self, operation, **metadata):
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **request: self.respond(operation, request))))

    def create(self, **request):
        pytest.fail("Unmetered editor operation")

    def respond(self, op, request):
        payload = json.loads(request["messages"][-1]["content"].splitlines()[1])
        self.calls.append((op, payload))
        finish = "stop"
        if op == "long_reading":
            answer = {"notes": [
                {"citation": row["citation_id"], "quote": 1, "finding": "Field trial",
                 "condition": "At peak load",
                 "role": "excluded" if row["citation_id"] > 188 else
                         "counter" if row["citation_id"] == 13 else "support"}
                for row in payload["sources"]
            ]}
        elif op == "long_editing":
            answer = {"title": "Equipment trials",
                      "lead": {"text": "The trials used network probes.", "citations": [14]},
                      "sections": [
                          {"heading": "Equipment", "paragraphs": [
                              {"text": "The first probe measured load.", "citations": [1]}]},
                          {"heading": "Load", "paragraphs": [
                              {"text": "The second probe sampled traffic.", "citations": [2]}],
                           "visuals": [{"kind": "diagram", "spec": {"title": "Trial layout"},
                                        "caption": "The trials recorded peak load.", "citations": self.references}]}]}
        elif op == "long_reference_repair":
            answer, finish = self.correction, self.finish
        elif op == "long_evidence_comparison":
            answer = {"additions": [], "skipped": [n["citation"] for n in payload["candidates"]]}
        else:
            pytest.fail(f"Unexpected expensive operation {op}")
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(answer)), finish_reason=finish)])


def write(client, size=14, budget=None):
    evidence = [
        Evidence(evidence_id=f"lab-{i}", collected_by="browser",
                 source_url=f"https://lab{i % 88}.org/study-{i}", source_title=f"Lab {i}",
                 content=f"Lab {i} recorded peak load with network probes. " * 12,
                 acquisition={"coverage": "full_text"})
        for i in range(1, size + 1)
    ]
    manifest = {}
    text = write_long_report(
        question="Compare equipment trials", analysis="Compare load", evidence=evidence, system="",
        client=client, model="agnes-3.0-pro", budget=budget or ModelTokenBudget(None), located_spans={},
        retained={}, on_section=lambda *_: None, manifest=manifest, editor_context={},
        scope_contract={"tier": "deep_web", "target_fetched_pages": 240})
    return text, extract_claims(text), manifest


def test_repeated_references_keep_every_distinct_source_without_model_rewrite():
    client = Editor([13, 2, 1, 2] * 5)
    text, claims, manifest = write(client)
    assert claims[-1]["citation_ids"] == [13, 2, 1]
    assert manifest["cited_sources"] == [1, 2, 13, 14]
    assert [op for op, _ in client.calls if op != "long_reading"] == ["long_editing"]


def test_single_visual_uses_only_its_sources_preserves_other_sections_and_counterevidence():
    client = Editor(list(range(1, 14)), {
        "citations": list(range(1, 13)),
        "paragraphs": [{"text": "Lab 13 recorded peak load with network probes.", "citations": [13]}]})
    text, claims, manifest = write(client)
    assert [op for op, _ in client.calls if op != "long_reading"] == ["long_editing", "long_reference_repair"]
    repair = client.calls[-1][1]
    assert {n["citation"] for n in repair["notes"]} == set(range(1, 14))
    assert all("peak load" in n["quote"] and "finding" not in n for n in repair["notes"])
    assert "sections" not in repair and "analysis" not in repair
    assert '"title": "Trial layout"' in text
    assert [claim["citation_ids"] for claim in claims] == [[14], [1], [2], [13], list(range(1, 13))]
    assert claims[-1]["text"].startswith("The trials recorded peak load.")
    assert manifest["cited_sources"] == list(range(1, 15))
    assert manifest["visual_reference_repair"]["original_sources"] == 13


@pytest.mark.parametrize("bad", [
    {"citations": list(range(1, 13)), "paragraphs": []},
    {"citations": list(range(1, 14)), "paragraphs": []},
    {"citations": list(range(1, 13)), "paragraphs": [{"text": "Foreign source.", "citations": [14]}]},
    {"citations": list(range(1, 13)), "paragraphs": [{"text": "Other source [14].", "citations": [13]}]},
    {"citations": list(range(1, 13)), "paragraphs": [{"text": "Changed.", "citations": [13]}],
     "caption": "Replace the original caption."},
])
def test_invalid_local_repair_cannot_publish_or_trigger_a_full_rewrite(bad):
    with pytest.raises(ReportContractError):
        write(Editor(list(range(1, 14)), bad))


@pytest.mark.parametrize("invalid", [True, 1.0, "1", 88, None])
def test_bad_identifier_after_length_limit_cannot_hide_behind_deduplication(invalid):
    client = Editor([1, 13] * 8 + [invalid])
    with pytest.raises(ReportContractError):
        write(client)
    assert [op for op, _ in client.calls if op != "long_reading"] == ["long_editing"]


def test_truncated_local_repair_cannot_complete_a_report():
    with pytest.raises(TokenBudgetExceeded) as failure:
        write(Editor(list(range(1, 14)), finish="length"))
    assert failure.value.reason == "model_output_limit"


def test_large_report_keeps_readings_and_meters_the_smaller_request_independently():
    editor = Editor(list(range(1, 14)), {
        "citations": list(range(1, 13)),
        "paragraphs": [{"text": "Lab 13 recorded peak load with network probes.", "citations": [13]}]})

    def transport(**request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        op = ("long_reading" if "sources" in data else "long_reference_repair" if "visual" in data
              else "long_evidence_comparison" if "candidates" in data else "long_editing")
        reply = editor.respond(op, request)
        reply.usage = {"prompt_tokens": 400, "completion_tokens": 250, "total_tokens": 650}
        return reply

    raw = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=transport)),
                          route_info={"route_id": "fixture", "provider": "agnes", "model": "agnes-3.0-pro",
                                      "context_tokens": 1_000_000, "data_class": "internal"})
    budget = ModelTokenBudget(None)
    _, claims, manifest = write(BudgetedClient(raw, budget, "report"), 240, budget)
    assert manifest["completed_batches"] == 30 and manifest["selected_sources"] == 240
    assert len(manifest["excluded_citations"]) == 52
    assert claims[-2]["citation_ids"] == [13]
    calls = budget.usage()["model_requests"]
    draft, repair, comparison = calls[30:]
    assert draft["operation"] == "long_editing" and draft["output_preflight"]["source_count"] == 188
    assert repair["operation"] == "long_reference_repair" and comparison["operation"] == "long_evidence_comparison"
    assert repair["prompt_bound"] < draft["prompt_bound"] and repair["output_cap"] < draft["output_cap"]
    assert budget.spent == sum(call["total_tokens"] for call in calls) == 33 * 650
