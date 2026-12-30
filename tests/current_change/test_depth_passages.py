"""Keep both the baseline order and the measured tail series in the same usable passage."""
from app.graph.state import Evidence
from app.research_context import wide_web_facet_batches
from app.long_report import _editor_context_quotes, _editor_sources, _numbered_passages

QUESTION = "以 Harbor 为共同基线，比较 Alpine 与 Delta 的尾延迟和性能。"
ABSTRACT = "Alpine improves latency by up to 65% compared with recent systems in the Delta benchmark."
MEASURED = ("Alpine achieves mean latency reductions of 13%, 15%, and 7% over Shore, Harbor, and Coast, "
            "respectively, with corresponding 99th-percentile latency reductions of 19%, 23%, and 16%.")
BODY = (ABSTRACT + "\n\n" + "Harbor used the standard configuration for this evaluation. " * 75
        + "\n\n[Page 10]\n" + MEASURED + " The hardware was identical for all experiments." * 14)
PAPER = Evidence(collected_by="browser", content=BODY, source_title="Latency study",
                 source_url="https://study.example/results", acquisition={"coverage": "full_text"})


def test_analysis_delivers_a_single_selectable_quote_containing_the_full_comparison():
    batches, _ = wide_web_facet_batches([PAPER], QUESTION, max_pages=240, total_budget_bytes=220_000)
    excerpt = batches[0]["sources"][0]["excerpt"]
    assert len(excerpt.encode()) <= 917
    passages = _numbered_passages({"excerpts": [{"quote": p, "start": 0} for p in excerpt.split("\n\n")]})
    assert any(MEASURED in text and text in BODY for text, _, _ in passages)


def test_author_receives_exact_deciding_passage_even_when_the_reader_picked_the_abstract():
    row = {"citation": 1, "quote": ABSTRACT, "role": "support"}
    spans = [("long_report_quote", 0, len(ABSTRACT))]
    _editor_context_quotes(row, PAPER, spans, False, question=QUESTION)
    visible = next(_editor_sources([row]))
    assert any(MEASURED in BODY[start:end] and BODY[start:end] in visible.values() for _, start, end in spans)


def test_chinese_comparison_request_without_the_word_baseline_still_retrieves_measurements():
    batches, _ = wide_web_facet_batches([PAPER], "比较 Alpine 和 Delta 的延迟", max_pages=240, total_budget_bytes=220_000)
    assert MEASURED in batches[0]["sources"][0]["excerpt"]
