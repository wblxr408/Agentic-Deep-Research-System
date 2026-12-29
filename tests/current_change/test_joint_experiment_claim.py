"""A shared conclusion needs the shared experiment in the cited passages."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence


@pytest.mark.parametrize("statement,second_source,eligible", [
    ("可直接改善混部拥塞的公开证据来自缓冲隔离、标记时机与调度", "Marking reduced queueing for short TCP flows.", False),
    ("缓冲隔离、标记时机均直接改善混合负载下的拥塞", "We measured TCP alone.", False),
    ("Isolation and marking directly reduce congestion under mixed traffic",
     "We tested TCP alone.", False),
    ("Isolation and marking directly reduce congestion under mixed traffic",
     "Marking reduced congestion with competing TCP and RDMA traffic.", True),
    ("可直接改善混部拥塞的公开证据来自缓冲隔离与标记时机", "We observed lower congestion for mixed workloads.", True),
    ("缓冲隔离针对混部，标记时机的效果来自单一负载", "We measured TCP alone.", True),
    ("不能直接证明两者都改善混部拥塞", "We measured TCP alone.", True),
    ("建议验证两者能否直接改善混部拥塞", "We measured TCP alone.", True),
])
def test_joint_conclusion_is_not_inherited_across_sources(statement, second_source, eligible):
    evidence = [Evidence(evidence_id=str(i), collected_by="browser", content=quote,
                         acquisition={"coverage": "full_text"})
                for i, quote in enumerate(["Isolation reduced congestion with TCP and RDMA sharing a buffer.",
                                           second_source], 1)]

    def respond(**request):
        row, = json.loads(request["messages"][-1]["content"].splitlines()[1])["claims"]
        verdict = dict(claim_id=row["claim_id"], status="supported", assessment_kind="fact",
                       premise_status="supported", conclusion_status="entailed",
                       passage_numbers=[p["passage_number"] for p in row["passages"]],
                       reason="The two papers each describe a mechanism.")
        out = json.dumps({"verdicts": [verdict]})
        return NS(choices=[NS(message=NS(content=out), finish_reason="stop")], usage=None)

    result = audit_report(statement + " [citation:1][citation:2]。", evidence,
                          client=NS(chat=NS(completions=NS(create=respond))), model="fixture",
                          cross_language_retrieval=False)
    assert result["needs_review"] is not eligible
    assert result["supported_claims"] == int(eligible)
    if not eligible:
        assert result["revision_requests"] and result["claims"][0]["status"] == "unverifiable"
