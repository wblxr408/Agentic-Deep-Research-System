"""The index discovers work. Only the source read can support the report."""
from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.guardrails.policy import build_evidence_gate
from app.research_context import evidence_context


def publication_sources():
    return [
        Evidence(content="Southeast University · Inference optimization · Author",
                 collected_by="search", source_channel="web", source_backend="openalex",
                 source_url="https://example.org/paper.pdf", acquisition={"coverage": "discovery_only"}),
        Evidence(content="Southeast University. Inference optimization for distributed models. " * 20,
                 collected_by="browser", source_channel="web", source_backend="pinned-http",
                 source_url="https://example.org/paper.pdf", acquisition={"coverage": "full_text"}),
    ]


def test_bibliography_alone_cannot_start_an_academic_answer():
    assert not build_evidence_gate(publication_sources()[:1]).allowed


def test_an_acquired_paper_keeps_its_original_number_in_the_analysis():
    sources = publication_sources()
    _, manifest = evidence_context(sources, "东南大学的推理优化研究", deep=False, max_bytes=16000)
    assert [(s["citation_id"], s["evidence_id"]) for s in manifest["sources"]] == [(2, sources[1].evidence_id)]


def test_a_bibliographic_lead_is_not_a_valid_citation_for_a_result():
    review = audit_report("实验表明端侧模型在该测试集上的平均时延降低了百分之三十 [citation:1]。",
                          publication_sources(), client=None, model="offline")
    assert [claim["status"] for claim in review["claims"]] == ["invalid_citation"]
