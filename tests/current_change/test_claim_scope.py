"""A valid passage cannot certify the limits of an entire collection."""
from types import SimpleNamespace as NS
import json

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


EXPERIMENTS = ("We present results for one simulated workload. We also evaluate our hardware "
               "prototype in a leaf-spine testbed and simulate multiple network topologies.")


@pytest.mark.parametrize("claim,original,ok", [
    ("方案是当前材料中唯一直接针对该问题的定量仿真方案。", EXPERIMENTS, False),
    ("它是当前选段中唯一给出定量结果的方案。", EXPERIMENTS, False),
    ("该模型是唯一在混合负载下给出数值的工作。", EXPERIMENTS, False),
    ("这项工作尚无公开生产部署数据。", EXPERIMENTS, False),
    ("在所引选段中尚无公开生产部署数据。", EXPERIMENTS, True),
    ("选择建议不以平均时延为唯一依据。", EXPERIMENTS, True),
    ("本次实验的唯一变量是流量。", "Traffic was our only variable.", True),
    ("The algorithm is the only study reporting a reduction.", EXPERIMENTS, False),
    ("结果来自单一负载仿真，未覆盖混合负载。", EXPERIMENTS, False),
    ("测试证据来自单一负载仿真。", EXPERIMENTS, False),
    ("The paper was only evaluated in simulation.", EXPERIMENTS, False),
    ("仿真测量了一个工作负载，另有实机实验。", EXPERIMENTS, True),
    ("本次选段未覆盖混合负载下的遥测带宽。", EXPERIMENTS, True),
    ("所引仿真结果是在一种拓扑上测得的。", EXPERIMENTS, True),
    ("作者未评估分类精度。", "We do not evaluate\nclassification accuracy.", True),
    ("We do not evaluate accuracy.", EXPERIMENTS, False),
    ("作者未评估 RDMA/TCP 混合负载。", "We do not evaluate classification accuracy.", False),
    ("作者未评估 RDMA/TCP 混合负载。", "We do not test workloads mixing TCP with RDMA.", True),
    ("图 2 中的延迟结果来自一种负载仿真。", EXPERIMENTS, True),
    ("延迟测试证据来自仿真。", "We simulate it. Implementation of a hardware prototype is future work.", True),
])
def test_exhaustive_scope_requires_more_than_one_matching_passage(claim, original, ok):
    source = Evidence(evidence_id="study", collected_by="browser", acquisition={"coverage": "full_text"},
                      content=original)

    def respond(**request):
        row, = json.loads(request["messages"][-1]["content"].splitlines()[1])["claims"]
        verdict = dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                       premise_status="supported", conclusion_status="entailed",
                       passage_numbers=[1], reason="The excerpt mentions a simulation.")
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": [verdict]})), finish_reason="stop")], usage=None)

    result = audit_report(claim.rstrip("。.") + " [citation:1]。", [source],
                          client=NS(chat=NS(completions=NS(create=respond))), model="fixture")
    assert (result["supported_claims"] == 1 and not result["needs_review"]) is ok


@pytest.mark.parametrize("wording,kind,ok", [
    ("原文包括论文与博文，论坛提问者称遇到链路故障。", "conference_paper", False),
    ("原文包括论文与论坛问答，论坛提问者称遇到链路故障。", "conference_paper", True),
    ("博客介绍链路设计，论坛提问者称遇到链路故障。", "blog", True),
    ("论坛提问者称遇到链路故障，厂商官方回复建议提交工单。", "conference_paper", False),
    ("论坛提问者称遇到链路故障，论坛回复者建议提交工单。", "conference_paper", True),
    ("论坛提问者称遇到链路故障，选段未给出厂商官方回复。", "conference_paper", True),
    ("论坛提问者称遇到链路故障，回复者 Alex 回复建议提交工单。", "conference_paper", True),
])
def test_forum_does_not_establish_a_blog_or_an_official_reply(wording, kind, ok):
    sources = [Evidence(evidence_id=key, collected_by="browser", content=quote,
                        acquisition={"coverage": "full_text", "source_kind": kind_})
               for key, kind_, quote in [
                   ("article", kind, "Paper: We evaluate the design of a link."),
                   ("thread", "community", "User: The link is broken. Reply by Alex: Open a ticket.")]]

    def respond(**request):
        row, = json.loads(request["messages"][-1]["content"].splitlines()[1])["claims"]
        verdict = dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                       premise_status="supported", conclusion_status="entailed",
                       passage_numbers=[p["passage_number"] for p in row["passages"]],
                       secondary_attributions=[{"citation_id": 2, "phrase": "论坛提问者称遇到链路故障"}],
                       reason="The forum question is attributed.")
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": [verdict]})), finish_reason="stop")], usage=None)

    result = audit_report(wording.rstrip("。") + " [citation:1][citation:2]。", sources,
                          client=NS(chat=NS(completions=NS(create=respond))), model="fixture")
    assert (result["supported_claims"] == 1 and not result["needs_review"]) is ok
