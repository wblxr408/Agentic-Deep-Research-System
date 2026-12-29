"""A row comparison must keep the measured participant and the two conditions."""
import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.publication_revision import _review_targets

GRID = """Standalone
Metric
Competing with
Background
Background flow
(32KB Packet)
Interactive
(1KB Packet)
47.8 Gbps
13.6 Gbps
34.2 Gbps
Realtime
(128B Packet)
1.7 us
8.2 us
53.1 Gbps
Table 4: Effect of concurrent traffic."""


def _inputs(text, *, grid=GRID, selected=None):
    if selected is None:
        selected = grid
    offset = grid.index(selected)
    evidence = [dict(content=grid, evidence_id="sample", acquisition={"coverage": "full_text"})]
    claim = dict(claim_id="claim:1", text=text, citation_ids=[1], status="supported",
                 source_checks=[dict(evidence_id="sample", quote_valid=True, quote_start=offset,
                                     quote_end=offset + len(selected), source_quote=selected)])
    return [claim], evidence


@pytest.mark.parametrize("text", [
    "交互流吞吐从 13.6 Gbps 升至 53.1 Gbps",
    "吞吐从 13.6 Gbps 增加到 34.2 Gbps",
    "竞争流吞吐 34.2 Gbps → 53.1 Gbps",
    "The scheduler raised throughput from 13600 Mbps to 53.1 Gbps.",
    "延迟从 8.2 µs 降至 1.7 µs",
    "1KB 流吞吐由 13.6 Gbps 上升至 47.8 Gbps",
    "The intervention reduced latency from 8.2 us to 1.7 us.",
    "1KB 流吞吐从 47.8 Gbps 提高至 13.6 Gbps",
    "延迟从单独运行的 8.2 μs 降至竞争时的 1.7 μs",
    "The latency fell from 8.2 us in isolation to 1.7 us under contention.",
    "延迟从 8.2 μs 变为 1.7 μs",
    "| Controller | 并发 | 延迟 8.2 μs 降至 1.7 μs | [citation:1] |",
])
def test_intact_table_cannot_certify_wrong_columns_or_backwards_effect(text):
    audit = verify_numeric_claims_deterministic(*_inputs(text))
    assert audit["mismatch_count"] == 2
    row, = audit["mismatched_claims"]
    for issue in row["issues"]:
        assert issue["reason"] == "measurement_comparison_mismatch"
        assert issue["source_citation_id"] == 1
        assert issue["closest_source_tuple"] is None


@pytest.mark.parametrize("text", [
    "引入竞争后吞吐从 47.8 Gbps 降至 13.6 Gbps，延迟从 1.7 µs 升至 8.2 µs",
    "For the interactive flow, throughput dropped from 47800 Mbps to 13.6 Gbps.",
    "单独运行到竞争，1KB 流吞吐为 47.8 Gbps → 13.6 Gbps",
    "延迟由竞争时的 8.2 μs 恢复到单独运行时的 1.7 μs",
    "The latency fell from 8.2 us under contention to 1.7 us in isolation.",
    "1KB 流竞争时为 13.6 Gbps，32KB 背景流同时为 34.2 Gbps",
    "交互流竞争时为 13.6 Gbps，背景流同时为 34.2 Gbps",
])
def test_true_rows_and_non_directional_measurements_remain_supported(text):
    result = verify_numeric_claims_deterministic(*_inputs(text))
    assert result["verified_tuples"] >= 2 and result["mismatch_count"] == 0


def test_partial_table_does_not_supply_comparison_context():
    result = verify_numeric_claims_deterministic(*_inputs(
        "延迟自 1.7 μs 增至 8.2 μs", selected="1.7 us\n8.2 us"))
    assert result["mismatch_count"] == 2


def test_compact_range_cannot_hide_a_cross_row_result():
    result = verify_numeric_claims_deterministic(*_inputs("吞吐从 13.6→53.1 Gbps"))
    assert result["mismatch_count"] >= 1


def test_another_table_without_the_competition_design_is_not_ordered_by_assumption():
    claims, evidence = _inputs("延迟从 8.2 μs 降至 1.7 μs", grid="Latency fell from 8.2 us to 1.7 us.")
    result = verify_numeric_claims_deterministic(claims, evidence)
    assert result["mismatch_count"] == 0


@pytest.mark.parametrize(("text", "mismatches"), [
    ("流量从 47.8 Gbps 降至 47.6 Gbps", 0),
    ("流量从 47.6 Gbps 升至 47.8 Gbps", 2),
    ("流量从 47.8 Gbps 降至 47.5 Gbps", 2),
])
def test_nearby_cells_cannot_be_substituted_by_relative_tolerance(text, mismatches):
    grid = GRID.replace("13.6 Gbps", "47.6 Gbps").replace("53.1 Gbps", "47.5 Gbps")
    result = verify_numeric_claims_deterministic(*_inputs(text, grid=grid))
    assert result["mismatch_count"] == mismatches


def test_revision_targets_remove_invalid_effects_without_losing_other_numbers():
    rows, evidence = _inputs("单流吞吐 47.8 Gbps。控制器使吞吐由 13.6 Gbps 升至 53.1 Gbps，延迟由 8.2 μs 降至 1.7 μs")
    audit, targets = _review_targets({"claims": rows}, evidence)
    assert audit.get("needs_review") is True
    assert targets[0]["status"] == "unverifiable"
    assert set(targets[0]["unverified_quantities"]) == {"13.6 Gbps", "53.1 Gbps", "8.2 μs", "1.7 μs"}
