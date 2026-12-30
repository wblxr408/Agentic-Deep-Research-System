"""Open a delivered PDF and follow its links, including citations in tables."""
from collections import Counter, defaultdict

import pytest

from app.report_pdf import export_pdf


@pytest.fixture(scope="module")
def publication():
    fitz = pytest.importorskip("pymupdf")
    numbers = list(range(7, 206, 3))
    urls = {n: f"https://research.example.org/{n}/" + "long-source-address/" * (4 + n % 9)
            for n in numbers}
    references = [{"citation_id": f"citation:{n}", "source_url": url,
                   "source_title": f"研究报告第 {n} 期，交换机内存、链路利用率与延迟的比较"}
                  for n, url in urls.items()]
    text = "## 方法和结果\n\n" + "\n\n".join(
        f"第 {n} 项采用同一基线，按负载分组核对延迟变化。 [citation:{n}]" for n in numbers)
    text += "\n\n| 组别 | 来源 |\n|---|---|\n| 交叉对比 | [7][205] |"
    text += f"\n\n---\n\n[7]: <{urls[7]}>"
    pdf = export_pdf({"delivery_complete": True, "title": "不同工作负载下的网络性能比较",
                      "main_report_markdown": text, "citations": references}, "main")
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        yield doc, urls, fitz


def test_citations_land_on_their_numbered_reference_across_pages(publication):
    doc, urls, fitz = publication
    seen = Counter()
    destinations = set()
    for page in doc:
        assert page.search_for(f"Page {page.number + 1} / {len(doc)}")
        for link in page.get_links():
            if link["kind"] != fitz.LINK_GOTO:
                continue
            text = page.get_textbox(link["from"]).strip(" []\n")
            number = int(text)
            seen[number] += 1
            target = doc[link["page"]]
            destinations.add(target.number)
            point = link["to"]
            assert any(abs(hit.x0 - point.x) < 3 and 0 <= hit.y0 - point.y < 20
                       for hit in target.search_for(f"[{number}]")), (number, page.number, link)
            assert any(item.get("uri") == urls[number] for item in target.get_links())
    assert seen == Counter([*urls, 7, 205])
    assert len(destinations) > 1


def test_entries_that_fit_one_page_keep_the_whole_url_with_the_title(publication):
    doc, urls, fitz = publication
    pages = defaultdict(set)
    for page in doc:
        for link in page.get_links():
            if link["kind"] == fitz.LINK_URI:
                pages[link["uri"]].add(page.number)
    assert set(pages) == set(urls.values())
    for number, url in urls.items():
        assert len(pages[url]) == 1, (number, pages[url])
        target = doc[next(iter(pages[url]))]
        assert target.search_for(f"研究报告第 {number} 期")


def test_source_list_does_not_print_the_markdown_definition_separator(publication):
    doc, _, _ = publication
    text = "\n".join(page.get_text() for page in doc)
    assert "交叉对比" in text and "来源" in text and "研究报告第 7 期" in text
    assert "---" not in text.splitlines()
