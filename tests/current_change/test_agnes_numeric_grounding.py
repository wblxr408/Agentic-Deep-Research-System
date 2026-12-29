"""Real report excerpts and counterexamples for numeric verification."""
import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.graph.state import Evidence
from app.numeric_limit_scope import limit_conflict


def audit(claim, original):
    evidence = Evidence(evidence_id="source", content=original, collected_by="browser")
    return verify_numeric_claims_deterministic(
        [{"claim_id": "claim:1", "text": claim, "citation_ids": [1]}], [evidence]
    )


def test_repetitions_must_match_exactly_and_cannot_be_replaced_by_packet_counts_or_ratios():
    claim = "每测重复 1 万次"
    original = "Each test was repeated 10,000 times to ensure statistical stability."
    assert audit(claim, original)["verified_tuples"] == 1
    for unrelated in ("Each test was repeated 9,999 times.", "10,000 packets", "10,000 times faster"):
        assert audit(claim, unrelated)["mismatch_count"] == 1


@pytest.mark.parametrize("claim,original", [
    ("吞吐下降 35%–55%", "35-55% throughput degradation."),
    ("BRAM 消耗降 63%–73%", "a 63–73% reduction versus RoCE and IRN"),
])
def test_shared_percent_sign_verifies_both_endpoints(claim, original):
    result = audit(claim, original)
    assert result["total_numeric_tuples"] == result["verified_tuples"] == 2
    assert audit(claim.replace("%–", "–"), original)["verified_tuples"] == 2
    upper_only = original.replace("–", "-").split("-", 1)[1]
    assert audit(claim, upper_only)["mismatch_count"] == 1
    assert audit(claim, original.replace("%", "pp"))["mismatch_count"] == 2


def test_a_range_does_not_establish_a_fixed_value_or_an_unrelated_interval():
    original = "35-55% throughput degradation, 70% load."
    assert audit("吞吐下降 35%", original)["mismatch_count"] == 1
    assert audit("吞吐下降 55%", original)["mismatch_count"] == 1
    assert audit("吞吐下降 35%–70%", original)["mismatch_count"] > 0


def test_simulator_name_does_not_turn_the_study_year_into_nanoseconds():
    claim = "2021 NS-2 仿真"
    assert audit(claim, "Published: 12 September 2021. The simulator is NS-2.")["verified_tuples"] == 1
    assert audit(claim, "Published in 2020. Measured latency: 2021 ns.")["mismatch_count"] == 1
    assert audit("延迟为 15 ns", "The latency was 15ns.")["verified_tuples"] == 1


def test_simulator_disambiguation_keeps_the_lower_bound_of_a_latency_range():
    result = audit("最低时延为 15 ns", "Latency: 15ns-2 µs.")
    assert result["verified_tuples"] == 1


HDCQ = "HDCQ effectively reduces the AFCT of short ﬂows by up to 24% while maintaining the throughput of long ﬂows."
CARC = "CARC can reduce tail latency by up to 1.40× and improve throughput by up to 1.35× compared to HostCC."


def conflict(claim, original):
    evidence = Evidence(evidence_id="source", content=original, collected_by="browser")
    check = {"evidence_id": "source", "quote_valid": True, "source_quote": original,
             "quote_start": 0, "quote_end": len(original)}
    return limit_conflict({"text": claim, "source_checks": [check]}, {"source": evidence})


@pytest.mark.parametrize("claim,original", [
    ("短流平均 FCT 较 RED/PIAS 降 24%（材料记载）", HDCQ),
    ("CARC 在 200Gbps eRPC 下尾延迟降 1.40×、吞吐最高升 1.35×", CARC),
    ("CARC 在 200Gbps eRPC 下尾延迟最高降 1.40×、吞吐升 1.35×", CARC),
])
def test_short_gain_verbs_preserve_each_upper_bound(claim, original):
    assert conflict(claim, original)
    assert not conflict(claim, original.replace("up to ", ""))


def test_correct_bounds_and_unrelated_conditions_remain_valid():
    assert not conflict("尾延迟最高降 1.40×、吞吐最高升 1.35×", CARC)
    assert not conflict("固件升级后输入负载为 24%", HDCQ)
