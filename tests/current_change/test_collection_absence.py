"""One passage cannot establish the coverage of an entire literature search."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


@pytest.mark.parametrize("text,local", [
    ("本次选段中甲团队在 2026 年之前的直接研究证据未出现，仅在发布会中提及。", False),
    ("在所选材料中，标题直接声明面向协同调度的只有项目甲，其余均是独立场景。", False),
    ("本批资料中，仅有该团队在会上的发言。", False),
    ("Across the selected excerpts, no earlier research by the team was found.", False),
    ("Only one project in the reviewed sources addresses joint scheduling.", False),
    ("这篇会议材料的选段中未出现早期研究的实验数据。", True),
    ("本次选段中，发言人只在实验环境中测试该配置。", True),
    ("本次选段中，甲项目仅有一台设备参与实验。", True),
    ("The cited passage gives no information about the earlier experiment.", True),
    ("所选材料中提到该方法没有降低本次实验的丢包率。", True),
])
def test_audit_limits_model_approval_to_the_scope_actually_checked(text, local):
    evidence = [
        Evidence(evidence_id=str(i), collected_by="browser", content=article,
                 acquisition={"coverage": "full_text"})
        for i, article in enumerate(["甲团队在发布会上介绍了协同调度。2026 年。", "甲团队早期实验，协同调度项目乙。"], 1)
    ]

    def respond(**request):
        row, = json.loads(request["messages"][-1]["content"].splitlines()[1])["claims"]
        verdict = dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                       premise_status="supported", conclusion_status="entailed",
                       passage_numbers=[1], reason="Supported by the selected passage.")
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": [verdict]})), finish_reason="stop")],
                  usage=NS(prompt_tokens=90, completion_tokens=40, total_tokens=130))

    result = audit_report(text + " [citation:1]", evidence,
                          client=NS(chat=NS(completions=NS(create=respond))), model="fixture")
    claim, = result["claims"]
    assert claim["model_verdict"] == "supported" and claim["source_checks"][0]["quote_valid"]
    assert (claim["status"] == "supported") is local
    assert bool(result["needs_review"]) is not local
    if not local:
        assert result["revision_requests"][0]["claim_id"] == claim["claim_id"]
