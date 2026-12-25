from app.claim_verification import select_excerpts
from app.graph.state import Evidence
from app.guardrails.policy import build_evidence_gate


def test_review_sees_english_affiliation_footnote_for_chinese_attribution():
    body = ("Journal of Example University (2025)\nInference methods\nAbstract\n" + "The model optimizes inference. " * 110 +
            "\nA. Author, Southeast\nUniversity, China.\n" + "Methods. " * 360)
    pair = [
        Evidence(content="东南大学", source_backend="openalex", collected_by="search",
                 acquisition={"coverage": "discovery_only"}),
        Evidence(content=body, collected_by="browser", source_backend="pinned-http",
                 acquisition={"coverage": "full_text", "format": "pdf"}),
    ]
    spans = select_excerpts("东南大学参与了这项推理优化研究。", pair, cited=[2], max_sources=1,
                            window=900, windows_per_source=2, audit_context=True)
    location = body.index("Southeast")
    assert any(e["start"] <= location and location+20 <= e["end"]
               and e["quote"] == body[e["start"]:e["end"]] for e in spans)


def test_index_and_arxiv_search_page_cannot_stand_in_for_a_paper():
    rows = [Evidence(content="Candidate 1", source_backend="openalex", collected_by="search",
                     acquisition={"coverage":"discovery_only"}),
            Evidence(content="Search results", source_url="https://arxiv.org/search/?query=inference",
                     source_backend="pinned-http", collected_by="browser",
                     acquisition={"coverage":"metadata_or_page_text"})]
    assert not build_evidence_gate(rows).allowed
