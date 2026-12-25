"""Check ordinary report editing against the real auditor with a deterministic provider."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.publication_revision import revise_publication_report


CONTEXT = "东南大学团队在 A100 上测量了单批延迟 [citation:1]。"
FINDING = "实验采用 128 个输入词元 [citation:1]。"
UNSUPPORTED = "所有工作负载的延迟均下降了 25% [citation:1]。"
NARROWED = "在批大小为 1 的实验中，延迟下降了 25% [citation:1]。"
BODY = "# 推理优化\n\n" + CONTEXT + "\n\n- " + FINDING + UNSUPPORTED + "\n"


def exercise(*, replacement=NARROWED, verdict="supported", relation="supported_narrowing", limited=False):
    papers = [Evidence(evidence_id="paper", collected_by="browser", content=(
        "Southeast University tested 128 input tokens on A100. Latency dropped by 25% at batch size 1."
    ))]
    budget = ModelTokenBudget(120000)
    targets, reviewed = [], []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "claims" in packet:
            reviewed.append([row["claim_id"] for row in packet["claims"]])
            results = []
            for row in packet["claims"]:
                status = ("unsupported" if len(reviewed) == 1 else verdict) if row["claim_id"] == "claim:3" else "supported"
                results.append({
                    "claim_id": row["claim_id"], "status": status, "assessment_kind": "fact",
                    "premise_status": "supported", "conclusion_status": "entailed", "passage_number": 1,
                    "reason": "Only batch size 1 was tested.",
                    "repair_relations": [{"obligation_id": item["obligation_id"], "relation": relation,
                                          "reason": "The tested workload is specified."}
                                         for item in row.get("repair_obligations", [])],
                })
            data = {"verdicts": results}
        else:
            targets.extend(packet["targets"])
            data = {"repairs": [{"claim_id": "claim:3", "replacement": replacement}]}
        return NS(choices=[NS(message=NS(content=json.dumps(data)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(BODY, papers, client=BudgetedClient(client, budget, "audit"), model="reviewer")
    assert initial["supported_claims"] == 2 and initial["audit_incomplete"] is False
    if limited:
        budget.limit = budget.spent + 128
    text, result = revise_publication_report(BODY, initial, evidence=papers, client=client,
                                             model="reviewer", budget=budget, deadline=None)
    return text, result, targets, reviewed, budget


def test_verified_narrowing_preserves_data_and_rechecks_only_the_changed_paragraph():
    text, audit, targets, reviewed, budget = exercise()
    assert text == BODY.replace(UNSUPPORTED, NARROWED)
    assert audit["needs_review"] is False and audit["supported_claims"] == 3
    assert audit["reused_supported_claims"] == 1 and audit["newly_checked_claims"] == 2
    assert [row["claim_id"] for row in targets] == ["claim:3"]
    assert reviewed == [["claim:1", "claim:2", "claim:3"], ["claim:2", "claim:3"]]
    assert [row["purpose"] for row in budget.calls] == ["audit", "report", "audit"]
    assert audit["repair_rounds"][0]["before"] == 1 and audit["repair_rounds"][0]["after"] == 0


@pytest.mark.parametrize("options, calls", [
    ({"verdict": "unsupported"}, 3),
    ({"relation": "different_claim"}, 3),
    ({"replacement": ""}, 2),
    ({"replacement": NARROWED.replace("citation:1", "citation:2")}, 2),
    ({"limited": True}, 1),
])
def test_rejected_or_unaffordable_edits_keep_the_original_unresolved(options, calls):
    text, audit, _, _, budget = exercise(**options)
    assert text == BODY
    assert audit["needs_review"] and audit["supported_claims"] == 2
    assert len(budget.calls) == calls
