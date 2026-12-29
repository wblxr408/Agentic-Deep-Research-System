"""A malformed paragraph must not prevent verifiable repairs elsewhere."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.publication_revision import revise_publication_report


@pytest.mark.parametrize("proposal", [
    "inherited", "punctuation", "omitted", "misplaced", "unrelated", "invented", "compact",
    "retry_scope", "empty_batch",
])
def test_independent_repairs_get_reviewed_in_their_own_context(proposal):
    first = "标记链路在整座城市的全部网络都能改善传输效率。"
    second = "旁路链路在这项实验中按照预先确定的次序切换了备用路由。"
    third = "该项测试同时观察了标记链路和旁路链路。 [citation:1][citation:2]"
    header = "| 对象 | 适用条件 | 观察结果 | 来源 |\n|---|---|---|"
    old = "| 路由 | 高负载 | 全部成功 | [citation:3] |"
    fixed = "| 路由 | 低负载 | 切换成功 | [citation:3] |"
    body = first + second + third + "\n\n" + header + "\n" + old
    claim = "标记链路在局部测试中改善了传输效率"
    cited = claim + " [citation:2]。"
    evidence = [Evidence(evidence_id=str(i), collected_by="browser", content=passage,
                         acquisition={"coverage": "full_text"}) for i, passage in enumerate(
                             [second + "同时测试了两条链路。", claim + "。同时测试了两条链路。",
                              "在低负载条件下路由切换成功。"], 1)]
    requests, reviewed = [], []

    def respond(**request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if "targets" in data:
            edits = []
            for target in data["targets"]:
                if target["claim_id"] == "claim:4":
                    edits.append(dict(claim_id="claim:4", condition="低负载", outcome="切换成功"))
                elif target["claim_id"] == "claim:1":
                    requests.append(target)
                    if proposal in {"omitted", "empty_batch"} and len(requests) == 1:
                        continue
                    # A Latin full stop would glue two unspaced Chinese sentences together.
                    text = {"punctuation": cited[:-1], "misplaced": cited[:-1] + ".",
                            "invented": claim + "，提升 99% [citation:2]。",
                            "compact": claim + "。[citation:2]"}.get(proposal, cited)
                    if proposal == "retry_scope" and len(requests) == 1:
                        text = "标记链路在所有测试中改善了传输效率 [citation:2]。"
                    edits.append(dict(claim_id="claim:1", replacement=text))
            if proposal == "empty_batch" and len(requests) == 1:
                edits = []
            out = {"repairs": edits}
        else:
            verdicts = []
            sources = {e["excerpt_reference"]: e["citation_id"] for e in data["excerpts"]}
            for row in data["claims"]:
                key = row["claim_id"]
                correct = row["text"] not in (first, old) and "所有测试" not in row["text"]
                assignments = {"claim:1": [2], "claim:2": [1], "claim:3": [1, 2], "claim:4": [3]}
                obligations = row.get("repair_obligations", [])
                if obligations:
                    reviewed.append(key)
                verdicts.append(dict(
                    claim_id=key, status="supported" if correct else "unverifiable",
                    assessment_kind="fact", premise_status="supported", conclusion_status="entailed",
                    reason="Checked the actual tested condition.",
                    passage_numbers=[p["passage_number"] for p in row["passages"]
                                     if sources[p["excerpt_references"][0]] in assignments[key]],
                    repair_relations=[dict(obligation_id=item["obligation_id"],
                                           relation="different_claim" if key == "claim:1" and
                                           proposal == "unrelated" else "direct_correction",
                                           reason="Tested scope checked separately.") for item in obligations]))
            out = {"verdicts": verdicts}
        return NS(choices=[NS(message=NS(content=json.dumps(out)), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    budget = ModelTokenBudget(None)
    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    audit = audit_report(body, evidence, client=BudgetedClient(client, budget, "audit"), model="fixture")
    assert [r["status"] for r in audit["claims"]] == ["unverifiable", "supported", "supported", "unverifiable"]
    updated, checked = revise_publication_report(body, audit, evidence=evidence, client=client,
                                                model="fixture", budget=budget, deadline=None)
    assert updated.endswith(fixed) and "claim:4" in reviewed
    assert len(checked["claims"]) == 4
    if proposal in {"misplaced", "unrelated", "invented"}:
        assert updated.startswith(first + second + third)
        assert checked["needs_review"] and checked["supported_claims"] == 3
    else:
        assert not checked["needs_review"] and checked["supported_claims"] == 4
        assert {"claim:1", "claim:2"} <= set(reviewed)
        assert [r["citation_ids"] for r in checked["claims"]] == [[2], [1], [1, 2], [3]]
        assert all(r["source_checks"] for r in checked["claims"])
        assert first not in updated and claim in updated and third in updated
    if proposal in {"retry_scope", "empty_batch"}:
        assert len(requests) == 2 and requests[-1]["rejected_revision"]["reason"]
    if proposal == "misplaced":
        assert "claim:1" in checked["publication_revision_attempts"][0]["structural_rejections"]
