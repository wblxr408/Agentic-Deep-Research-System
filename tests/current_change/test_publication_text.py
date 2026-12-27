"""Local reproductions of missing paper links, evidence and truncation information."""
import re

import pymupdf
import pytest

from app.publication_text import extract_publication_pdf, publication_pdf_url


def paper(*pages):
    with pymupdf.open() as doc:
        for content in pages:
            page = doc.new_page()
            if content:
                assert page.insert_textbox((24, 24, 570, 812), content, fontsize=9) >= 0
        return doc.tobytes()


def test_long_paper_keeps_late_measurements_and_conclusion_as_verbatim_page_passages():
    data = paper(
        "FlowTune: Isolating queue delays\nA. Smith, Network Lab\nAbstract\n" + "Shared cache behavior. " * 70,
        *(["Background\n" + "Participants validated a prior topology with no scheduling. " * 57] * 4),
        "Experimental evaluation\nFlowTune reduced TCP queue delay from 18 ms to 9 ms at 65% RDMA load.\n"
        + "A calibration run used a different test fixture. " * 50,
        "Conclusion\nFlowTune cannot guarantee TCP latency with bursty RDMA workload.",
        "References\n" + "Other authors, TCP queue delay under changing load. " * 30,
    )
    text, truncated, pages = extract_publication_pdf(data, "FlowTune TCP queue delay under RDMA")
    assert "18 ms to 9 ms at 65% RDMA load." in text
    assert "FlowTune cannot guarantee TCP latency" in text
    assert "A. Smith, Network Lab" in text
    assert truncated and pages == 8 and len(text) <= 12000
    # Disjoint passages carry separate provenance. None can cross a gap.
    excerpts = re.split(r"(?:^|\n\n)\[Page (\d+)\]\n", text)
    assert not excerpts[0]
    numbers = list(map(int, excerpts[1::2]))
    assert numbers == sorted(numbers) and {1, 6, 7} <= set(numbers)
    with pymupdf.open(stream=data, filetype="pdf") as source:
        for number, excerpt in zip(numbers, excerpts[2::2]):
            assert excerpt.strip() and excerpt in source[number - 1].get_text("text")


def test_page_truncation_is_independent_of_character_limit_and_counts_only_readable_pages():
    data = paper("First", "", *[f"Content {n}" for n in range(3, 27)])
    text, truncated, pages = extract_publication_pdf(data, "Content")
    assert truncated and len(text) < 12000
    assert pages == 24 and "[Page 25]\nContent 25" in text
    assert "Content 26" not in text


def test_small_excerpt_prioritizes_query_measurements_over_other_sections_and_references():
    data = paper(
        "Operating conditions\nNetwork Lab\n" + "Scope and setup. " * 40,
        "Results\nOther projects reduced memory traffic by 6%.\n" + "Memory screening. " * 42,
        "Results\nQueue isolation gave TCP a latency of 7 ms.\n" + "Traffic patterns varied. " * 45,
        "Conclusions\nThe TCP queue mechanism required isolation.",
        "References\n" + "TCP latency and queue isolation, 2019. " * 40,
    )
    text, truncated, pages = extract_publication_pdf(data, "TCP queue isolation latency", 480)
    assert "Queue isolation gave TCP a latency of 7 ms." in text
    assert "The TCP queue mechanism required isolation." in text
    assert "Network Lab" in text and "References" not in text
    assert truncated and pages == 5 and len(text) <= 480


def test_small_paper_preserves_real_page_numbers_and_exact_fit_is_not_truncation():
    data = paper("Title and author", "Results: measured improvement was 23 percent.")
    expected = "[Page 1]\nTitle and author\n\n[Page 2]\nResults: measured improvement was 23 percent."
    assert extract_publication_pdf(data, "results", len(expected)) == (expected, False, 2)


def test_conclusion_on_same_page_as_bibliography_stays_available():
    data = paper(
        "Introduction\n" + "Architecture overview for this architecture. " * 50,
        "Conclusion\nQueue isolation requires separate priorities.\n"
        "References\n" + "TCP queue isolation latency and throughput. " * 30,
    )
    text, _, _ = extract_publication_pdf(data, "TCP queue isolation latency", 450)
    assert "Queue isolation requires separate priorities." in text
    assert "References" not in text


def test_pdf_control_characters_do_not_corrupt_storage_or_join_words(monkeypatch):
    data = paper("Results")
    monkeypatch.setattr(pymupdf.Page, "get_text", lambda *args: "5\x00ms\nTCP\x0bqueue")
    text, _, _ = extract_publication_pdf(data, "TCP")
    assert text == "[Page 1]\n5 ms\nTCP queue"


def test_publisher_ignores_non_paper_assets_even_if_described_only_in_query_or_image():
    html = """<meta name="citation_pdf_url" content="/download?type=slides">
        <a href="/files/one.pdf"><img alt="Poster PDF"></a>
        <a href="/files/two.pdf"><img alt="Full paper PDF"></a>"""
    assert publication_pdf_url(html, "https://publisher.test/paper") == "https://publisher.test/files/two.pdf"


def test_publisher_prefers_citation_pdf_over_slide_and_poster_links_preserving_document_version():
    html = """<html><head><meta name="citation_pdf_url" content="../pdf/paper-v2?rev=2&amp;type=pdf#page=1"></head>
        <body><a href="/slides.pdf">Slides</a><a href="/poster.pdf">PDF</a>
        <a href="/other.pdf">Other work</a></body></html>"""
    assert publication_pdf_url(html, "https://publisher.test/event/paper") == (
        "https://publisher.test/pdf/paper-v2?rev=2&type=pdf"
    )


def test_publisher_fallback_selects_paper_and_discards_non_paper_assets():
    html = """<a href="presentation.pdf">PDF</a><a href="/a.pdf">Poster (PDF)</a>
        <a href="/x.pdf">Supplemental material</a><a href="javascript:open()">Download PDF</a>"""
    assert publication_pdf_url(html, "https://publisher.test/paper") is None
    html += '<a href="/files/2025/work.pdf?version=3"><b>Full paper</b> (PDF)</a>'
    assert publication_pdf_url(html, "https://publisher.test/paper") == (
        "https://publisher.test/files/2025/work.pdf?version=3"
    )


@pytest.mark.parametrize("size", [26_296_061, 32 * 1024 * 1024])
def test_large_publisher_paper_retains_results_with_existing_page_and_excerpt_limits(size):
    source = paper("Intro", *(["Background information. " * 36] * 23),
                   "Results\nTCP latency was 7 ms.", "Omitted appendix")
    # Insert PDF whitespace before startxref, preserving offsets and the EOF marker.
    head, marker, tail = source.rpartition(b"startxref")
    data = b"".join((head, b" " * (size - len(source)), marker, tail))
    text, truncated, pages = extract_publication_pdf(data, "TCP latency", 480)
    assert "[Page 25]\nResults\nTCP latency was 7 ms." in text
    assert pages == 25 and truncated and len(text) <= 480
    assert "Omitted appendix" not in text


def test_reject_oversized_pdf_before_page_reading():
    data = paper("Intro").ljust(32 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match="pdf_too_large"):
        extract_publication_pdf(data, "Intro")
