"""A number alone cannot carry the baseline or statistic from a comparison."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


@pytest.mark.parametrize("sentence,approved", [
    ("选段列出 60% 暂停降低、up to 33% 时延改善和 LEGACY 基线", False),
    ("新调度方法较 REF 将暂停次数减少 60%", False),
    ("新调度方法较 LEGACY 将暂停次数平均减少 60%", False),
    ("新调度方法的暂停次数平均减少了 60%", False),
    ("新调度方法较 REF 将暂停次数平均减少了 60%", True),
    ("At higher loads, the mechanism reduced pauses by 60% on average compared to REF", True),
    ("新方法将平均时延降低 20%", True),
    ("新方法在 60% 负载下将平均时延降低 20%", True),
])
def test_comparative_average_keeps_its_local_baseline(sentence, approved):
    article = ("At higher loads, the mechanism reduces pauses by 60% on average\n"
               "compared to REF and by 71.2% compared to LEGACY. "
               "At 60% load it reduced mean latency by 20%. It improved tail latency by up to 33%.")
    evidence = [Evidence(evidence_id="one", collected_by="browser", content=article,
                         acquisition={"coverage": "full_text"})]

    def respond(**request):
        row, = json.loads(request["messages"][-1]["content"].splitlines()[1])["claims"]
        verdict = dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                       premise_status="supported", conclusion_status="entailed",
                       passage_numbers=[1], reason="All numbers appear in the source.")
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": [verdict]})), finish_reason="stop")],
                  usage=NS(prompt_tokens=90, completion_tokens=40, total_tokens=130))

    audit = audit_report(sentence + " [citation:1]", evidence,
                         client=NS(chat=NS(completions=NS(create=respond))), model="fixture")
    claim, = audit["claims"]
    assert claim["model_verdict"] == "supported" and claim["source_checks"][0]["quote_valid"]
    assert (claim["status"] == "supported") is approved
    if not approved:
        assert audit["needs_review"] and "REF" in claim["reason"]
