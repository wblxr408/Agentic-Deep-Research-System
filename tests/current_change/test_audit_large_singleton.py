"""A long, many-source claim must not disappear behind the normal batch target."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report, extract_claims
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget


def review(calls, *, context=None, provider="agnes", limit=None, peers=0, omit=False, **options):
    pages = [Evidence(evidence_id=f"lab{i}", collected_by="browser",
                      content=f"Lab {i} recorded a queue delay under load. " * 151)
             for i in range(1, 13)]
    report = "All labs recorded delays under load. " + "".join(f"[citation:{i}]" for i in range(1, 13))
    report += "".join(f"\n\nLab {i} recorded a queue delay. [citation:{i}]" for i in range(1, peers + 1))
    paragraph = extract_claims(report)[0]["paragraph_id"]
    windows = {paragraph: {"id": "review", "spans": {
        p.evidence_id: [("original", 0, len(p.content))] for p in pages}}}

    def create(**request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        calls.append(data)
        rows = []
        for claim in data["claims"]:
            passages = [p["passage_number"] for p in claim["passages"]]
            rows.append({"claim_id": claim["claim_id"], "status": "supported",
                         "passage_numbers": passages[:-1] if omit else passages,
                         "assessment_kind": "fact", "premise_status": "supported",
                         "conclusion_status": "entailed"})
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": rows})), finish_reason="stop")],
                  usage={"prompt_tokens": 22000, "completion_tokens": 100, "total_tokens": 22100})

    route = {"provider": provider, "data_class": "internal"}
    if context is not None:
        route["context_tokens"] = context
    client = NS(route_info=route, chat=NS(completions=NS(create=create)))
    return audit_report(report, pages, model="agnes-3.0-pro" if provider == "agnes" else "other",
                        client=BudgetedClient(client, ModelTokenBudget(limit), "audit"),
                        paragraph_windows=windows, cross_language_retrieval=False, **options)


@pytest.mark.parametrize("context,provider,peers", [(None, "agnes", 4), (128000, "other", 1)])
def test_long_single_claim_keeps_every_original_and_is_a_separate_call(context, provider, peers):
    calls = []
    result = review(calls, context=context, provider=provider, peers=peers)
    assert result["checked_claims"] == result["supported_claims"] == 1 + peers
    assert len(calls) == 2
    large, = [data for data in calls if len(data["sources"]) == 12]
    assert len(large["claims"]) == 1
    assert large["claims"][0]["required_citation_ids"] == list(range(1, 13))
    assert [x["quote"] for x in large["excerpts"]] == [x["quote"] for x in result["claims"][0]["excerpts"]]
    assert not result["budget_incomplete"] and not result["audit_incomplete"]


def test_durable_large_claim_replays_its_verdict_without_payment_and_missing_source_is_rejected():
    calls, saves = [], []
    first = review(calls, on_progress=saves.append, omit=True)
    assert first["checked_claims"] == 1 and first["supported_claims"] == 0
    second = review(calls, on_progress=saves.append, retained_progress=saves[-1])
    assert len(calls) == 1 and second["reused_response_batches"] == 1
    assert second["supported_claims"] == 0


@pytest.mark.parametrize("provider,context", [("agnes", 4096), ("other", None)])
def test_unknown_or_insufficient_context_blocks_only_the_large_claim(provider, context):
    calls = []
    result = review(calls, provider=provider, context=context)
    assert not calls and result["unfinished_claim_ids"] == ["claim:1"]
    assert result["audit_incomplete"] and not result["budget_incomplete"]
    assert "context" in result["claims"][0]["reason"].lower()


def test_explicit_task_allowance_still_blocks_even_when_model_has_room():
    calls = []
    result = review(calls, limit=6000)
    assert not calls and result["budget_incomplete"]
    assert result["batching"]["batches"][0]["reason"] == "original_token_or_time_allowance"
