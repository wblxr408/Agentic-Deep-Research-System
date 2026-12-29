"""A model verdict must preserve peak improvements in measured results."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import _scope_conflict, audit_report
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget


SOURCE = ("In simulations the system can improve the accuracy of prior systems in per-\n"
          "flow accounting approximation (i.e., a baseline [31] with Count-Min sketches [32]) up to 22.5×.")


def _audit(claim):
    def accept(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        verdicts = [{"claim_id": row["claim_id"], "status": "supported", "assessment_kind": "fact",
                     "premise_status": "supported", "conclusion_status": "entailed",
                     "passage_number": 1, "reason": "The gain appears in the excerpt."}
                    for row in packet["claims"]]
        message = NS(content=json.dumps({"verdicts": verdicts}))
        return NS(choices=[NS(message=message, finish_reason="stop")],
                  usage=NS(prompt_tokens=500, completion_tokens=100, total_tokens=600))

    client = BudgetedClient(NS(chat=NS(completions=NS(create=accept))), ModelTokenBudget(None), "audit")
    evidence = Evidence(evidence_id="sim", collected_by="browser", content=SOURCE)
    return audit_report(claim, [evidence], client=client, model="reviewer")


def test_audit_reopens_unqualified_gain_even_when_reviewer_and_number_match():
    template = "| 方法 | 条件 | 结果 | 证据 |\n|---|---|---|---|\n| 方案 | 仿真 | 记账精度{}提升 22.5× | [citation:1] |"
    bad = _audit(template.format(""))
    row, = bad["claims"]
    assert row["model_verdict"] == "supported" and row["source_checks"][0]["quote_valid"]
    assert bad["needs_review"] and row["status"] == "unverifiable"
    assert "22.5" in bad["revision_requests"][0]["reason"]
    good = _audit(template.format("最高"))
    assert good["supported_claims"] == 1 and not good["needs_review"]


def _conflict(text, *sources):
    docs = {str(i): NS(content=t, acquisition={}) for i, t in enumerate(sources)}
    checks = [{"quote_valid": True, "evidence_id": key, "quote": doc.content, "source_quote": doc.content,
               "quote_start": 0, "quote_end": len(doc.content)} for key, doc in docs.items()]
    return _scope_conflict({"text": text, "source_checks": checks}, docs)


@pytest.mark.parametrize(("claim", "source"), [
    ("该方案的 22.5× 记账精度提升来自仿真。", SOURCE),
    ("吞吐量提高了 18％。", "Throughput improved by up\nto 18%."),
    ("The method reduces latency by 6.4%.", "延迟降幅最高可达 6.4%。"),
    ("The simulation reports a 3x speedup.", "We observed up to a 3× speedup."),
    ("带宽最高提升 8%，精度提升 22.5 倍。", SOURCE),
])
def test_bound_applies_to_the_specific_improvement(claim, source):
    assert _conflict(claim, source)


@pytest.mark.parametrize("claim", [
    "记账精度提升最高达 22.5 倍。", "记账精度提升 22.5×（上限）。", "仿真中记账精度最大提升 22.5×。",
    "记账精度提升介于 3× 和 22.5× 之间。", "记账精度提升 3–22.5×。", "仿真精度提升至多 22.5 倍。",
    "记账精度提升 3×–22.5×。", "记账精度提升范围为 3 倍至 22.5 倍。",
    "The maximum accuracy gain was 22.5x.", "The gain was up to 22.5×.",
    "该系统采用 22.5 倍光学镜头。", "吞吐量提升 22.5%。", "精度提升 2.5×。",
])
def test_explicit_limits_ranges_and_other_values_remain_eligible_for_semantic_review(claim):
    assert not _conflict(claim, SOURCE)


def test_other_citation_and_non_gain_statistic_do_not_supply_an_upper_limit():
    assert not _conflict("另一组记账精度提升 22.5 倍。", SOURCE, "In our test accuracy improved 22.5×.")
    assert not _conflict("吞吐量提升 22.5 倍。", SOURCE)
    assert not _conflict("时延下降 20%。", "At up to 20% load we observed lower latency.")
    assert not _conflict("平均吞吐提升 5%。", "Throughput increased by 5%. The maximum load was 70%.")
    assert not _conflict("另一组记账精度提升 22.5 倍。", SOURCE, "Accuracy increased by 22.50x in our run.")
    assert _conflict("记账精度提升 22.5 倍。", SOURCE, "Throughput increased by 22.5x in our run.")


def test_population_limit_is_not_a_limit_on_a_different_outcome():
    assert not _conflict("平均吞吐提升 3 倍。", "With up to 120 clients, mean throughput improved 3x.")


def test_upper_modifier_immediately_before_verified_start_is_not_lost():
    start = SOURCE.index("22.5")
    check = {"evidence_id": "e", "quote_valid": True, "source_quote": SOURCE[start:], "quote": SOURCE[start:],
             "quote_start": start, "quote_end": len(SOURCE)}
    docs = {"e": NS(content=SOURCE, acquisition={})}
    assert _scope_conflict({"text": "精度提升 22.5×", "source_checks": [check]}, docs)
    unrelated = {"e": NS(content="The model has 22.5× optical zoom. " + SOURCE, acquisition={})}
    check.update(quote_start=0, quote_end=len("The model has 22.5× optical zoom."),
                 source_quote="The model has 22.5× optical zoom.", quote="The model has 22.5× optical zoom.")
    assert not _scope_conflict({"text": "精度提升 22.5×", "source_checks": [check]}, unrelated)
