"""A press account and a primary record have separate, mandatory attributions."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.publication_revision import revise_publication_report


@pytest.mark.parametrize("first", ["skipped", "unchanged", "lost_primary", "lost_press", "foreign",
                                   "new_measurement", "missing_attribution", "separate_accounts",
                                   "duplicate_account", "inserted_reference", "misbound_replacement",
                                   "misbound_ordered", "misbound_grouped", "last_number", "same_clauses"])
@pytest.mark.parametrize("decision", ["supported", "different_claim", "missing_role"])
def test_mixed_comparison_must_keep_both_accounts_and_survive_fresh_review(first, decision):
    evidence = [Evidence(evidence_id=f"doc-{i}", collected_by="browser", content=text,
                         acquisition={"source_kind": role, "coverage": "full_text"})
                for i, (text, role) in enumerate([
                    ("A reporter describes Aster's link retries. A separate test reached 42 Gbps.", "industry_reporting"),
                    ("We use packet recovery at Birch.", "primary"),
                    ("An unrelated product.", "primary")])]
    original = "Aster 采用链路重试，Birch 使用数据包恢复 [citation:1][citation:2]。"
    repaired = "据行业媒体报道，Aster 采用链路重试 [citation:1]，而 Birch 自述使用数据包恢复 [citation:2]。"
    seen, reviewed = [], []
    budget = ModelTokenBudget(None)

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        if 'targets' in packet:
            target, = packet["targets"]
            seen.append(target)
            draft = {
                "skipped": None, "unchanged": original,
                "lost_primary": "据行业媒体报道，Aster 采用链路重试 [citation:1]。",
                "lost_press": "Birch 使用数据包恢复 [citation:2]。",
                "foreign": repaired.replace("2]", "3]"),
                "new_measurement": repaired.replace("链路重试", "链路重试，吞吐达 42 Gbps"),
                "last_number": repaired.replace("链路重试", "链路重试，吞吐达 42 Gbps"),
                "same_clauses": repaired.replace("而 Birch 自述使用数据包恢复", "据行业媒体报道，Aster 采用链路重试"),
                "missing_attribution": repaired.removeprefix("据行业媒体报道，"),
                "misbound_replacement": "据行业媒体报道，Birch 使用数据包恢复 [citation:2]，Aster 采用链路重试 [citation:1]。",
                "misbound_ordered": "Aster 采用链路重试 [citation:1]，据行业媒体报道，Birch 使用数据包恢复 [citation:2]。",
                "misbound_grouped": "据行业媒体报道，Aster 采用链路重试，Birch 自述使用数据包恢复 [citation:1][citation:2]。",
                "separate_accounts": None, "duplicate_account": None, "inserted_reference": None,
            }[first] if len(seen) == 1 else repaired
            response = {"repairs": [] if not draft else [{"claim_id": target['claim_id'], "replacement": draft}]}
            if first.endswith('account') or first in {'separate_accounts', 'inserted_reference'}:
                accounts = [{"citation_id": 1, "clause": "据行业媒体报道，Aster 采用链路重试"},
                            {"citation_id": 2, "clause": "而 Birch 自述使用数据包恢复"}]
                if first == 'duplicate_account' and len(seen) == 1:
                    accounts.append(accounts[1])
                if first == 'inserted_reference' and len(seen) == 1:
                    accounts[1]['clause'] += ' [citation:3]'
                response = {"repairs": [{"claim_id": target['claim_id'], "accounts": accounts}]}
        else:
            row, = packet['claims']
            reviewed.append(row['text'])
            response = {"verdicts": [{
                "claim_id": row["claim_id"], "status": "supported", "assessment_kind": "fact",
                "premise_status": "supported", "conclusion_status": "entailed",
                "passage_numbers": [p["passage_number"] for p in row["passages"]],
                "reason": "Both sources support their own statement.",
                "secondary_attributions": ([] if decision == "missing_role" else
                                           [{"citation_id": 1, "phrase": "行业媒体报道"}]),
                "repair_relations": [{"obligation_id": pair["obligation_id"],
                                      "relation": "different_claim" if decision == 'different_claim'
                                      else "direct_correction", "reason": "Reviewed in context."}
                                     for pair in row.get("repair_obligations", [])],
            }]}
        return NS(choices=[NS(message=NS(content=json.dumps(response)), finish_reason="stop")],
                  usage=NS(prompt_tokens=250, completion_tokens=100, total_tokens=350))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=respond))), budget, "report")
    initial = audit_report(original, evidence, client=BudgetedClient(client, budget, "audit"), model="fixture")
    if first == "last_number":
        initial["repair_rounds"] = [{"before": 6, "after": 3}, {"before": 3, "after": 1}]
    assert initial["claims"][0]["unattributed_citation_ids"] == [1]
    result, audit = revise_publication_report(original, initial, evidence=evidence, client=client,
                                              model="fixture", budget=budget, deadline=None)
    assert reviewed == [original, repaired]
    if first != 'separate_accounts':
        assert len(seen) in (2, 3) and seen[1]['rejected_revision']['reason']
    assert seen[0]['required_attributions'] == [{'citation_id': 1, 'source_kind': 'industry_reporting'}]
    if decision == 'supported':
        assert result == repaired and not audit['needs_review']
        assert {x['evidence_id'] for x in audit['claims'][0]['source_checks']} == {'doc-0', 'doc-1'}
    else:
        assert result == original and audit['needs_review']
