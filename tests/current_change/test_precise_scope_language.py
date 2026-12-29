"""Final review must keep a comparison local and a coverage claim bounded."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


def review(text, article):
    """An approving reader cannot override a deterministic scope conflict."""
    evidence = [
        Evidence(evidence_id=str(index), collected_by="browser", content=body,
                 acquisition={"coverage": "full_text"})
        for index, body in enumerate((article, "另一项研究描述了早期工程部署。"))
    ]

    def approve(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        verdicts = [
            dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                 premise_status="supported", conclusion_status="entailed",
                 passage_numbers=[1], reason="The excerpt supports the measurement.")
            for row in packet["claims"]
        ]
        message = NS(content=json.dumps({"verdicts": verdicts}))
        return NS(choices=[NS(message=message, finish_reason="stop")],
                  usage=NS(prompt_tokens=90, completion_tokens=40, total_tokens=130))

    client = NS(chat=NS(completions=NS(create=approve)))
    report = text if "[citation:" in text else text + " [citation:1]"
    audit = audit_report(report, evidence, client=client, model="fixture")
    claim, = audit["claims"]
    assert claim["model_verdict"] == "supported" and claim["source_checks"][0]["quote_valid"]
    if audit["needs_review"]:
        assert claim["status"] == "unverifiable"
        assert audit["revision_requests"][0]["claim_id"] == claim["claim_id"]
    return audit


ARTICLE = ("At increased loads the mechanism reduces pauses by 60% on average\n"
           "compared to REF and by 71.2% compared to LEGACY.")
TABLE = ("| 方法 | 条件 | 结果 | 证据 |\n|---|---|---|---|\n"
         "| A | {} | 暂停平均减少 60% | [citation:1] |")


@pytest.mark.parametrize("text", [
    "相较 REF，暂停平均减少 60%。",
    "在高负载下，与 REF 相比，暂停平均减少 60%。",
    "Compared to REF, pauses decreased by 60% on average.",
    "The mechanism reduces pauses by 60% on average, compared with REF.",
    "暂停平均减少 60%，基线为 REF。",
    TABLE.format("较 REF"),
])
def test_adjacent_comparison_stays_with_its_measurement(text):
    assert not review(text, ARTICLE)["needs_review"]


@pytest.mark.parametrize("text", [
    "相较 LEGACY，暂停平均减少 60%。",
    "相较 REF，吞吐提高 10%，暂停平均减少 60%。",
    "相较 REF，暂停减少 60%。",
    "采用 REF 的工作负载，暂停平均减少 60%。",
    "REF 方案较 LEGACY 将暂停平均减少 60%。",
    "暂停平均减少 60%，相比 REF，吞吐提升 10%。",
    "相较 REF，暂停平均减少 60%，基线为 LEGACY。",
    TABLE.format("对比 LEGACY"),
])
def test_unrelated_or_incomplete_comparisons_require_revision(text):
    audit = review(text, ARTICLE)
    assert audit["needs_review"] and "REF" in audit["claims"][0]["reason"]


@pytest.mark.parametrize("source,name", [
    ("The mechanism reduces pauses by 60% on average vs. REF.", "REF"),
    ("The mechanism reduces pauses by 60% on average compared with HostCC.", "HostCC"),
    ("The mechanism reduces pauses by 60% on average. " + ARTICLE, "REF"),
])
def test_abbreviation_and_shorter_restatement_cannot_hide_the_baseline(source, name):
    audit = review("暂停平均减少 60%。", source)
    assert audit["needs_review"] and name in audit["claims"][0]["reason"]
    assert not review(f"相较 {name}，暂停平均减少 60%。", source)["needs_review"]


def test_fronted_comparator_in_the_source_stays_with_the_first_gain():
    source = "Compared with REF, the method reduces pauses by 60% on average and improves latency by 5%."
    assert review("暂停平均减少 60%。", source)["needs_review"]
    assert not review("相比 REF，暂停平均减少 60%。", source)["needs_review"]
    assert not review("时延改善 5%。", source)["needs_review"]


@pytest.mark.parametrize("text", [
    "甲方案是选段中唯一标题直接对应该场景的方案。",
    "本批材料中，团队甲仅以合作方身份出现，没有其他一手数据。",
    "在所选文献中，唯一直接对应此场景的是甲方案。",
    "在本次调研的来源中，未发现该团队的研究证据。",
    "所选材料中，团队甲只介绍了实验；未见其他部署证据。",
])
def test_one_paper_does_not_establish_collection_wide_exclusivity(text):
    audit = review(text, "大会资料介绍团队甲作为合作方参与了甲方案的实验。")
    assert audit["needs_review"]


@pytest.mark.parametrize("text", [
    "所选材料中，甲研究报告了吞吐量；乙论文的选段未见部署证据。",
    "所选材料中，甲研究报告了吞吐量，但这篇论文的选段未见部署证据。",
    "本批材料中，该论文的选段仅提及团队甲的合作。",
    "本次选段中，甲方案仅有一台设备参与测试。",
    "不能仅凭该论文认定甲是选段中唯一处理此问题的方案。",
])
def test_a_local_caveat_does_not_deny_all_other_research(text):
    audit = review(text, "该论文介绍甲方案的一台设备，报告了吞吐量与团队甲的合作。")
    assert not audit["needs_review"]
