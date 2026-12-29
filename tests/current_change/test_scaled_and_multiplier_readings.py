"""Numeric checks for identifier-like scales and comparative multiplier ranges."""
import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.graph.state import Evidence


def audit(claim, source):
    evidence = Evidence(evidence_id="paper", content=source, collected_by="browser")
    return verify_numeric_claims_deterministic(
        [{"claim_id": "claim:1", "text": claim, "citation_ids": [1]}], [evidence]
    )


def test_method_identifiers_do_not_claim_trillions_but_adjacent_measurements_still_need_support():
    source = "Reverie reduces PFC pauses by 60% on average."
    result = audit("Reverie 平均减少 60%、端侧方法包括 Uno、HF2T、Pyrrha。", source)
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 1
    assert audit("HF2T、Pyrrha 等直接作用于拥塞。", "405B parameters")["status"] == "abstained"
    assert audit("HF2T 共2T个参数", "2 trillion parameters")["verified_tuples"] == 1
    assert audit("HF2T 共2T个参数", "405B parameters")["mismatch_count"] == 1


CCMA = "CCMA maintains zero Incast probability while greatly improving the goodput of TCP by 7.8–13.5 times."
CLAIM = "CCMA 在保持零 incast 概率的同时将 TCP 吞吐提升 7.8–13.5 倍。"


@pytest.mark.parametrize("source", [
    CCMA,
    "CCMA maintains zero Incast probability, improves TCP’s goodput by 7.8∼13.5 times, and reduces FCT.",
    "CCMA can improve TCP goodput by 7.8 ∼13.5 times in a wide range of aggregation scenarios.",
    "The new method is 7.8-13.5 times faster.",
])
def test_the_entire_multiplier_interval_is_verified(source):
    result = audit(CLAIM, source)
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 2
    assert audit("TCP 吞吐提升 7.8×–13.5×", source)["verified_tuples"] == 2


@pytest.mark.parametrize("source", [
    "Tests were repeated 7.8–13.5 times.",
    "Each connection timed out 7.8–13.5 times.",
    "Goodput improved by 7.8–13.5%.",
    "Throughput improved by 7.8×. Latency fell by 13.5×.",
    "The original interval was 7.8–9× and the final interval was 11–13.5×.",
    CCMA.replace("7.8", "6.8"),
    CCMA.replace("13.5", "14.5"),
])
def test_a_range_cannot_be_built_from_other_units_repetitions_or_unrelated_results(source):
    assert audit(CLAIM, source)["mismatch_count"] > 0


def test_interval_does_not_support_a_fixed_gain():
    assert audit("TCP 吞吐提升 13.5 倍", CCMA)["mismatch_count"] == 1
