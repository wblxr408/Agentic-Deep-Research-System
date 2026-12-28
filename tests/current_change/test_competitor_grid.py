"""A rival's message size is a condition, not the measured subject."""

import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.graph.state import Evidence


GRID = """Standalone
Metric
Competing with
Bulk
Bulk QP
(32KB Msg.)
Throughput-sensitive
(8KB Msg.)
76.8 Gbps
22.5 Gbps
54.3 Gbps
Delay-sensitive
(512B Msg.)
7.10 us
14.20 us
83.5 Gbps
Table 7: Shared queue measurements."""


def check(text, *, grid=GRID, quote=None):
    original = Evidence(evidence_id="original", collected_by="browser", content=grid,
                        acquisition={"coverage": "full_text"})
    if quote is None:
        return verify_numeric_claims_deterministic(text + " [citation:1]", [original])
    start = grid.index(quote)
    row = dict(text=text, citation_ids=[1], source_checks=[
        dict(evidence_id="original", quote_valid=True, quote_start=start,
             quote_end=start + len(quote), source_quote=quote)])
    return verify_numeric_claims_deterministic([row], [original])


@pytest.mark.parametrize("text", [
    "32KB 吞吐敏感 QP 与 8KB QP 竞争时由 76.8 Gbps 降至 22.5 Gbps，512B 时延敏感 QP 由 7.10 µs 升至 14.20 µs",
    "The 32KB QP competing with an 8KB QP fell from 76.8 Gbps to 22.5 Gbps",
    "| Device | 32KB 与 8KB QP 竞争 | 32KB QP 由 76.8 Gbps 降至 22.5 Gbps | [citation:1] |",
])
def test_competitor_cannot_receive_the_other_rows_measurements(text):
    report = check(text)
    assert report["mismatch_count"] == 2
    row, = report["mismatched_claims"]
    assert {x["claim_tuple"]["raw"] for x in row["issues"]} == {"76.8 Gbps", "22.5 Gbps"}
    for issue in row["issues"]:
        assert issue["reason"] == "measurement_subject_mismatch"
        assert issue["expected_subject"] == "8KB"
        assert issue["source_citation_id"] == 1


@pytest.mark.parametrize("text", [
    "8KB 吞吐敏感 QP 与 32KB QP 竞争时由 76.8 Gbps 降至 22.5 Gbps，512B 时延敏感 QP 由 7.10 µs 升至 14.20 µs",
    "The 8KB QP competing with a 32KB QP fell from 76.8 Gbps to 22.5 Gbps",
    "与 32KB QP 竞争时，8KB QP 吞吐由 76.8 Gbps 降至 22.5 Gbps",
    "32KB QP 吞吐为 54.3 Gbps",
    "8KB QP: 76800 Mbps",
])
def test_row_owner_and_competitor_measurements_are_distinct(text):
    report = check(text, quote=GRID)
    assert report["verified_tuples"] >= 2 and not report["mismatch_count"]


def test_competition_grid_requires_a_complete_selected_table():
    assert check("8KB QP: 76.8 Gbps", quote=GRID[GRID.index("76.8"):])["mismatch_count"]


def test_incomplete_grid_does_not_infer_an_owner():
    result = check("32KB QP: 22.5 Gbps", grid=GRID.replace("54.3 Gbps\n", ""))
    assert result["mismatch_count"]
    assert "expected_subject" not in result["mismatched_claims"][0]["issues"][0]


def test_unknown_message_units_do_not_abort_review():
    result = check("32KB QP: 22.5 Gbps", grid=GRID.replace("8KB", "8iB"))
    assert result["mismatch_count"]
    assert "expected_subject" not in result["mismatched_claims"][0]["issues"][0]


@pytest.mark.parametrize("clause", ["时延敏感 QP 为", "the delay-sensitive QP reached"])
def test_changing_subject_must_not_inherit_the_previous_message_size(clause):
    result = check("32KB QP 吞吐为 54.3 Gbps，" + clause + " 83.5 Gbps", quote=GRID)
    assert result["mismatch_count"] == 1
    assert result["mismatched_claims"][0]["issues"][0]["claim_tuple"]["raw"] == "83.5 Gbps"
