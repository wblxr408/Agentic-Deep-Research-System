"""A valid citation and matching figure can still omit a decisive workload."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


def review(sentence, quote):
    def create(**request):
        packet = json.loads(request['messages'][-1]['content'].splitlines()[1])
        rows = [{"claim_id": claim["claim_id"], "status": "supported", "passage_numbers": [1],
                 "premise_status": "supported", "assessment_kind": "fact", "conclusion_status": "entailed"}
                for claim in packet["claims"]]
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": rows})), finish_reason="stop")],
                  usage={"prompt_tokens": 2000, "completion_tokens": 120, "total_tokens": 2120})

    page = Evidence(evidence_id="a", content=quote, collected_by="browser",
                    acquisition={"coverage": "full_text"}, source_title="Measured performance")
    return audit_report(sentence, [page], model="model", cross_language_retrieval=False,
                        client=NS(chat=NS(completions=NS(create=create))))


BURST = ("We tested two schemes. The new policy improves flow completion times "
         "for bursty workloads by up to 27% compared to the baseline.")
RATES = ("The bandwidth was changed from 25 Mbps to 100 Mbps and 300 Mbps, and the FCT of the three "
         "flows was observed. The FCT of Argo was reduced by about 42% compared to Delta.")
SIM = ("We evaluate routing in a programmable Clos fabric using P4 enabled switches. "
       "The simulation includes synthetic traffic. Results indicate that Relay TE consistently "
       "outperforms ECMP and ALB. It reduces FCT by up to 38% and shortens reroute times from 55 ms to 15 ms.")


@pytest.mark.parametrize("text,quote", [
    ("新策略的流完成时间最多降低 27%。 [citation:1]", BURST),
    ("Argo 的 FCT 相对 Delta 降低约 42%。 [citation:1]", RATES),
    ("| 路由策略 | 数据中心 | FCT 最多降低38% | [citation:1] |", SIM),
    ("| 路由策略 | 数据中心 | 重路由从55ms缩短至15ms | [citation:1] |", SIM),
])
def test_supported_verdict_reopens_missing_measured_conditions(text, quote):
    result = review(text, quote)
    assert result["claims"][0]["model_verdict"] == "supported"
    assert result["needs_review"] and result["supported_claims"] == 0
    assert result["claims"][0]["status"] == "unverifiable"


@pytest.mark.parametrize("text,quote", [
    ("突发负载下，新策略的流完成时间最多降低27%。 [citation:1]", BURST),
    ("25、100和300 Mbps 下三个流的 FCT 相对 Delta 降低约42%。 [citation:1]", RATES),
    ("| 路由策略 | P4 Clos 仿真中的 Relay-TE | FCT 最多降低38% | [citation:1] |", SIM),
    ("| 路由策略 | P4 Clos 仿真中的 Relay TE | 重路由从55ms缩短至15ms | [citation:1] |", SIM),
    ("新策略的流完成时间最多降低 12%。 [citation:1]", BURST + " Across all workloads FCT decreased by up to 12%."),
    ("队列长度降低 27%。 [citation:1]", BURST + " Queue length decreased by 27%."),
    ("The FCT fell by up to 27% on bursty traffic. [citation:1]", BURST),
])
def test_keep_explicit_conditions_and_unrelated_results(text, quote):
    result = review(text, quote)
    assert result["supported_claims"] == 1


@pytest.mark.parametrize("confirm", [True, False])
def test_correct_verified_experiment_context_without_paid_rewriting(confirm):
    from app.llm_budget import ModelTokenBudget
    from app.publication_revision import revise_publication_report

    text = "Argo 的 FCT 相对 Delta 降低约 42%。 [citation:1]"
    source = Evidence(evidence_id="a", content=RATES, collected_by="browser",
                      acquisition={"coverage": "full_text"}, source_title="Measured performance")
    calls = []

    def create(**request):
        data = json.loads(request['messages'][-1]['content'].splitlines()[1])
        if 'claims' in data:
            calls.append('verification')
            item, = data['claims']
            response = {"verdicts": [{
                "claim_id": item["claim_id"], "status": "supported", "passage_numbers": [1],
                "assessment_kind": "fact", "premise_status": "supported", "conclusion_status": "entailed",
                "repair_relations": [{"obligation_id": pair["obligation_id"], "reason": "Conditions reviewed.",
                                      "relation": "supported_narrowing" if confirm else "uncertain"}
                                     for pair in item["repair_obligations"]]}]}
        elif 'targets' in data:
            calls.append('editor')
            response = {"repairs": []}
        else:
            response = {}
        return NS(choices=[NS(message=NS(content=json.dumps(response)), finish_reason="stop")],
                  usage={"prompt_tokens": 2000, "completion_tokens": 120, "total_tokens": 2120})

    updated, outcome = revise_publication_report(
        text, review(text, RATES), evidence=[source], model="model", budget=ModelTokenBudget(None),
        client=NS(chat=NS(completions=NS(create=create))), deadline=None)
    assert calls and calls[0] == 'verification'
    if confirm:
        assert not outcome['needs_review'] and 'editor' not in calls
        assert "三条流" in updated and all(rate in updated for rate in ("25", "100", "300"))
        assert text in updated and outcome['numeric_audit']['mismatch_count'] == 0
    else:
        assert outcome['needs_review'] and updated == text
