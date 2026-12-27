"""A fetched document may only contribute an excerpt to the evidence set."""
import pytest
from bs4 import BeautifulSoup

from app.report_offline import render_html
from app.report_publication import Publication, Section


@pytest.mark.parametrize("language", ["zh", "en"])
def test_reader_can_distinguish_complete_and_truncated_pages_from_cited_sources(language):
    doc = Publication("Lab study", [Section("Conditions")], {"2": ("Switches", "https://example.com/paper")},
                      language=language, crawl_summary=dict(discovered_pages=275, fetched_pages=120, complete_pages=37,
                                                          truncated_pages=83, unique_domains=14))
    dom = BeautifulSoup(render_html(doc), "html.parser")
    counts = {item.span.get_text(): int(item.strong.get_text()) for item in dom.select(".rail-stat")}
    labels = ("候选网页", "取得正文", "未截断", "仅保留选段", "引用来源") if language == "zh" else (
        "Discovered", "Fetched", "Untruncated", "Excerpts only", "Cited sources")
    assert [counts.get(label) for label in labels] == [275, 120, 37, 83, 1]
    assert [a.get("href") for a in dom.select(".source-list a")] == ["https://example.com/paper"]


def test_dated_review_distinguishes_preprints_from_in_period_evidence_without_changing_claims():
    from app.research_delivery import build_delivery_view
    from app.report_publication import publication

    report = "# 混部实验\n\n工作负载不同 [citation:1][citation:2][citation:3][citation:4]。"
    refs = [{"citation_id": f"citation:{i}", "source_url": f"https://{path}", "source_title": f"Paper {i}"}
            for i, path in enumerate(["arxiv.org/pdf/2305.01234v2", "arxiv.org/abs/2508.00567",
                                      "arxiv.org/pdf/2603.01234.pdf", "example.org/pdf/2603.01234"], 1)]
    view = build_delivery_view(task_id="t", execution_id="e", query="比较 2024 至 2025 年", report=report, citations=refs,
              understanding={"slots":{"time_window":{"start_date":"2024-01-01","end_date":"2025-12-31"}}},
              organization_result={}, audit=None)
    rendered = publication(view)
    assert rendered.sources["1"][0].endswith("arXiv 2023-05 · 早于研究时段）")
    assert rendered.sources["2"][0].endswith("arXiv 2025-08）")
    assert rendered.sources["3"][0].endswith("arXiv 2026-03 · 晚于研究时段）")
    assert rendered.sources["4"] == ("Paper 4", refs[3]["source_url"])
    assert all(row["source_title"] == f"Paper {i}" for i, row in enumerate(refs, 1))
    assert view["report_markdown"].startswith("# 混部实验\n\n工作负载不同 [1][2][3][4]。")
