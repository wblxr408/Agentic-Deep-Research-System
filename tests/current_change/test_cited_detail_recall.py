"""Missing details in a cited original must reach the audit with their exact locators."""

import pytest

from app.claim_verification import select_excerpts, shared_passage_payload
from app.graph.state import Evidence


def source(detail, *, key="paper"):
    opening = "Abstract\nThe study reports controlled evaluations of a network protocol."
    main = "This lab compared benchmarks in repeated cluster experiments and field trials, quality research ResultsAlpha 2021."
    other = "Methods include automated scheduling, packet analysis, failure recovery and validation, design ResultsBeta 2023."
    body = opening.ljust(2400) + main.ljust(2400) + other.ljust(2400) + detail.ljust(1300)
    return Evidence(evidence_id=key, source_url=f"https://{key}.example.org/test",
                    source_title="Network experiments", content=body, collected_by="browser",
                    acquisition={"coverage": "full_text"})


BASE = ("Repeated cluster experiments, field trials and benchmarks, quality research ResultsAlpha 2021. "
        "Automated scheduling, packet analysis, failure recovery and validation, design ResultsBeta 2023. ")


def read(query, evidence, ids):
    return select_excerpts(BASE + query, evidence, cited=ids, max_sources=len(ids),
                           window=1400, windows_per_source=3, audit_context=True)


@pytest.mark.parametrize(("query", "detail"), [
    ("拓扑为 2 spine、8 leaf，25G/100G 链路。", "Two spine switches and eight leaf switches used 25G and 100G links."),
    ("RoCE single QP ECMP hash collision only half throughput",
     "RoCE with one QP suffers from ECMP hash collisions and generally achieves only half the possible throughput."),
    ("RED/PIAS 短流平均 FCT 降 24%", "Compared with RED and PIAS, short flows improved by up to 24%."),
    ("可靠性 MTBF 80.5 小时", "The highest MTBF of 80.5 hours was observed on the instrument."),
    ("AlphaLab used 30Gbps telemetry.", "AlphaLab generally kept telemetry below 30 Gbps."),
])
def test_restore_missing_condition_without_replacing_original_excerpts(query, detail):
    paper = source(detail)
    rows = read(query, [paper, source(detail, key="uncited")], [1])
    assert all(row["citation_id"] == 1 for row in rows)
    assert any(detail in row["quote"] for row in rows)
    assert "Abstract" in rows[0]["quote"]
    assert any("field trials" in row["quote"] for row in rows)
    assert any("failure recovery" in row["quote"] for row in rows)
    assert len(rows) <= 4
    _, fragments, passage_refs = shared_passage_payload(rows)
    for row in rows:
        loc = row["locator"]
        exact = paper.content[loc["start"]:loc["end"]]
        assert exact == row["quote"] == "".join(fragments[i - 1]["quote"] for i in passage_refs[row["excerpt_id"]])
        assert loc["evidence_id"] == paper.evidence_id
    assert sum(len(row["quote"]) for row in rows) <= 3 * 1800 + 800


@pytest.mark.parametrize("unrelated", [
    "A random survey of unrelated crops measured 24%.",
    "Plant variety RED and PIAS had a relative increase of 124%.",
    "References\n[1] RED PIAS 24% improvement in FCT.\n[2] More research.",
])
def test_do_not_add_unrelated_numbers_or_references(unrelated):
    rows = read("24% FCT improvement versus RED/PIAS", [source(unrelated)], [1])
    assert len(rows) == 3 and all(unrelated not in row["quote"] for row in rows)


def test_publication_year_in_opening_before_abstract_is_available_to_reviewer():
    paper = source("")
    paper.content = ("Proceedings of Systems Lab Conference, March 2025. "
                     "The Farside scheduler.").ljust(1149) + "\n" + paper.content
    rows = read("Farside scheduler at SLC 2025", [paper], [1])
    assert any("March 2025" in row["quote"] for row in rows)
    assert any("field trials" in row["quote"] for row in rows)
    assert any("failure recovery" in row["quote"] for row in rows)


def test_unused_general_words_in_another_cited_source_do_not_add_a_passage():
    other = source("A guide to communication, congestion, transport and control.", key="other")
    paper = source("MTBF was 80.5 hours for this device.")
    rows = read("MTBF 80.5 hours in communication, congestion control and transport.", [paper, other], [1, 2])
    assert any("80.5 hours" in row["quote"] for row in rows)
    assert all("A guide" not in row["quote"] for row in rows)


def test_window_edge_cannot_turn_124_percent_into_a_match_for_24_percent():
    paper = source(" " * 399 + "124% FCT increase in this trial.")
    rows = read("24% FCT", [paper], [1])
    assert len(rows) == 3
    assert all("24% FCT" not in row["quote"] for row in rows)


def test_many_citations_cannot_expand_one_claim_by_more_than_two_short_passages():
    originals = [source("MTBF was 80.5 hours for this device.", key=str(i)) for i in range(5)]
    rows = read("MTBF 80.5 hours", originals, [1, 2, 3, 4, 5])
    assert {r["citation_id"] for r in rows} == {1, 2, 3, 4, 5}
    assert 0 < sum(len(r["quote"]) for r in rows[15:]) <= 1600


def test_ordinary_retrieval_and_short_retry_stay_inside_requested_size():
    paper = source("Measured MTBF of 80.5 hours.")
    for audit, windows in [(False, 3), (True, 2)]:
        rows = select_excerpts(BASE + "MTBF 80.5 hours", [paper], cited=[1],
                               window=1400, windows_per_source=windows, audit_context=audit)
        assert len(rows) == windows
