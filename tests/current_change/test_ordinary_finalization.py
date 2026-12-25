"""Exercise the retained, ordinary publication report via the report agent."""
import json
from types import SimpleNamespace as NS

import pytest

from app.agents.report import ReportAgent
from app.claim_verification import audit_report, extract_claims
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded


def trial(*, changed=False, deny=False, unrelated=False):
    sources = []
    for index, name in enumerate(("Inference on GPUs", "Inference for robots", "Inference on phones")):
        url = f"https://example.org/{index}.pdf"
        sources.append(Evidence(source_backend="openalex", collected_by="search",
                                source_url=url, source_title=name,
                                content=f"{name} · 海滨大学 · Coastal University · Wu · 2025",
                                acquisition={"coverage": "discovery_only"}))
        school = "Other University" if index == 2 or index == 1 and unrelated else "Coastal University"
        sources.append(Evidence(source_url=url, collected_by="browser", acquisition={"coverage": "full_text"},
                                content=f"{name}\nM. Wu, {school}\nAbstract: CPU caching at batch size 8. "
                                        "Robot image reuse with 2 frames."))
    draft = """# 海滨大学推理优化
## 测试
批大小为 8 时测量了缓存性能 [citation:2]。
在该场景中使用 CPU 缓存 [citation:2]。
机器人利用图像复用减少计算 [citation:4]。
复用范围为相邻两帧 [citation:4]。
该校主导全部研究 [citation:2]。
手机工作负载也使用了缓存 [citation:6]。
第一阶段采用缓存 [citation:2]。全机型均提升 [citation:2]。
未给出公开基线。
"""
    requests = []

    def respond(**request):
        packet = json.loads(request["messages"][-1]["content"].splitlines()[1])
        requests.append(packet["claims"])
        rows = []
        for claim in packet["claims"]:
            blocked = claim["claim_id"] == "claim:8" if len(requests) == 1 else deny
            rows.append(dict(claim_id=claim["claim_id"], status="unsupported" if blocked else "supported",
                             assessment_kind="fact", premise_status="supported", conclusion_status="entailed",
                             passage_number=1, reason="Evaluated using source passage."))
        return NS(choices=[NS(message=NS(content=json.dumps({"verdicts": rows})), finish_reason="stop")],
                  usage=NS(prompt_tokens=100, completion_tokens=50, total_tokens=150))

    agent = ReportAgent()
    agent.model = "reviewer"
    agent.request_budget = ModelTokenBudget(120000)
    agent._client = NS(chat=NS(completions=NS(create=respond)))
    review = audit_report(draft, sources, client=agent._client, model=agent.model)
    assert review["needs_review"] and review["supported_claims"] == 7
    output, _ = agent.resume_audit(
        user_query="海滨大学的推理优化研究", evidence_list=sources,
        saved_report=draft.replace("8", "9") if changed else draft,
        saved_citations=[c.model_dump() for c in agent._build_citations(sources)], saved_audit=review,
        module_report={}, organization_research={}, organization_statistics=None, technical_reading=None,
        analysis_workflow=None, report_context={}, writing_plan={}, supported_finalization=True)
    return output, agent.last_audit, requests, draft


def test_deliver_only_whole_supported_paragraphs_from_affiliated_papers_and_reaudit_new_attributions():
    output, review, requests, draft = trial()
    assert not review["needs_review"] and review["supported_claims"] == len(extract_claims(output))
    assert review["reused_supported_claims"] == 4
    assert [row["text"] for row in review["claims"] if row.get("verification_reused")] == [
        row["text"] for row in extract_claims(draft)[:4]]
    assert {n for row in review["claims"] for n in row["citation_ids"]} == {2, 4}
    assert "https://example.org/2.pdf" not in output and "https://example.org/1.pdf" in output
    assert len(requests) == 2 and len(requests[1]) == review["newly_checked_claims"] > 0


@pytest.mark.parametrize("options", [{"unrelated": True}, {"deny": True}])
def test_no_partial_success_if_too_little_remains_or_affiliation_review_fails(options):
    output, review, requests, draft = trial(**options)
    assert output == draft and review["needs_review"]


def test_unreviewed_replacement_is_rejected():
    with pytest.raises(TokenBudgetExceeded, match="audit_resume_report_changed"):
        trial(changed=True)
