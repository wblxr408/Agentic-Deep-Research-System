"""Keep affiliation and results together when the Chinese question lacks English keywords."""
from app.agents.report import ReportAgent
from app.graph.state import Evidence
from app.research_context import evidence_context


def paired_sources():
    sources = []
    for index in range(4):
        title = f"Efficient Distributed Inference for System {index}"
        url = f"https://example.org/{index}.pdf"
        lead = Evidence(content=title, source_url=url, source_title=title, collected_by="search",
                        source_backend="openalex", acquisition={"coverage": "discovery_only"})
        body = (title + "\nA. Author\nAbstract\n" + "The model runs on a partitioned device. " * 31
                + "Latency decreased under the measured load.\nI. Introduction\n" + "Background. " * 180
                + "\nA. Author is with Southeast\nUniversity, China.\n" + "An analytical model. " * 150)
        paper = Evidence(content=body, source_url=url, source_title=url, collected_by="browser",
                         source_backend="pinned-http", acquisition={"coverage": "full_text", "format": "pdf",
                                                                   "requested_url": url})
        sources.extend([lead, paper])
    return sources


def test_acquired_citations_recover_title_from_matching_paper_without_renumbering():
    evidence = paired_sources()
    citations = ReportAgent()._build_citations(evidence)
    assert [(row.citation_id, row.source_title) for row in citations[1::2]] == [
        (f"citation:{number+2}", evidence[number].source_title) for number in range(0, 8, 2)]


def test_research_context_includes_exact_author_and_abstract_passages_for_each_paper():
    evidence = paired_sources()
    _, view = evidence_context(evidence, "东南大学的推理优化研究", deep=False, max_bytes=34000)
    assert len(view["sources"]) == 4
    for source in view["sources"]:
        text = evidence[source["citation_id"] - 1].content
        affiliation = text.index("Southeast")
        result = text.index("Latency")
        for position in (affiliation, result):
            assert any(span["start"] <= position and span["end"] >= position + 30
                       and text[span["start"]:span["end"]] == span["quote"] for span in source["excerpts"])
