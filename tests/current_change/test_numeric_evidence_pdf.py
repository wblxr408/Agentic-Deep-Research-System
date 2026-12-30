"""Check cited measurements against their own PDF units, intervals and series."""
import pytest

from app.claim_verification import verify_numeric_claims_deterministic


def check(text, body, *, clip=0):
    passage = {"evidence_id": "doc", "quote_start": clip, "quote_end": len(body),
               "source_quote": body[clip:], "quote_valid": True}
    claim = {"claim_id": "a", "text": text, "citation_ids": [1], "source_checks": [passage]}
    return verify_numeric_claims_deterministic([claim], [{"evidence_id": "doc", "content": body}])


TOPOLOGY = (
    "25Gbpslinks;linkdelayto2 µs (thus17 . 28 µs baseRTTand\n"
    "54KB bandwidth-delay product) and an oversubscription\nof4,similarlytopreviouswork.\n"
    "5 . 12KBbuffer-per-port-per-Gbps"
)


def test_glued_measurements_keep_decimal_places_and_topology_ratio():
    result = check("25Gbps 链路，时延 2µs，RTT 17.28µs，BDP 54KB，4 倍收敛比，缓冲 5.12KB。", TOPOLOGY)
    assert result["total_numeric_tuples"] == result["verified_tuples"] == 6


@pytest.mark.parametrize("claim", [
    "25GBps 链路", "RTT 28µs", "17.28ms", "缓冲 12KB", "提升 4 倍", "收敛比为 5 倍",
])
def test_glued_numbers_do_not_justify_wrong_units_fractional_tails_or_gain(claim):
    assert check(claim, TOPOLOGY)["mismatch_count"] == 1


@pytest.mark.parametrize(("claim", "body"), [
    ("5 倍", "a factor 5 of the worst-case queueing delay bound"),
    ("多路径流获得 2~5 倍吞吐。", "achieve 2-5\ntimes greater throughput than single-path flows"),
])
def test_explicit_factors_and_intervals(claim, body):
    result = check(claim, body)
    assert result["verified_tuples"] == result["total_numeric_tuples"] > 0


@pytest.mark.parametrize(("claim", "body"), [
    ("5 倍", "factor 5 was assigned to the control group"),
    ("2~5 倍", "repeated 2-5 times with one flow"),
    ("5 倍", "achieve 2-5 times greater throughput than one flow"),
    ("2~6 倍", "achieve 2-5 times greater throughput than one flow"),
    ("4 倍收敛比", "an oversubscription of 4-8"),
    ("2025 年吞吐", "2024 throughput"),
])
def test_comparison_keeps_scope_and_both_endpoints(claim, body):
    assert check(claim, body)["mismatch_count"] > 0


@pytest.mark.parametrize(("claim", "fragment"), [
    ("25 Gbps", "25Gbpslinks"), ("17.28µs", "thus17 . 28 µs"), ("5.12KB", "5 . 12KBbuffer"),
    ("5 倍", "a factor 5 of the bound"), ("2~5 倍", "2-5 times greater throughput than one stream"),
])
def test_pdf_repairs_must_be_inside_authorized_passage(claim, fragment):
    assert check(claim, fragment + " Other conditions.", clip=len(fragment))["mismatch_count"] > 0


def test_topology_ratio_can_be_the_only_quantity_but_a_speedup_is_not_a_topology_ratio():
    assert check("4 倍收敛比", "an oversubscription of 4, as specified")["mismatch_count"] == 0
    assert check("4 倍收敛比", "a factor 4 of the default throughput")["mismatch_count"] == 1


BARS = (
    "DTA 8B\nGDR 64B\nCPU 64B\n0\n5\n10\n15\n6.4\n15.9\n12.8\n"
    "Payload Bandwidth in Gbps\nFig. 9. Comparison of DTA 8B, to DFA with GDR 64B, and RDMA 64B\n"
    "with memcopy. Other unrelated transfer rates include 15 Gbps and 12.8 Gbps."
)


def test_figure_series_bound_to_label_size_and_caption():
    text = "载荷带宽 DTA 8B 为 6.4 Gbps，低于 GDR 64B 的 15.9 Gbps 与 RDMA 64B 带 memcopy 的 12.8 Gbps。"
    result = check(text, BARS.replace(" and 12.8 Gbps", ""))
    assert result["mismatch_count"] == 0
    assert result["verified_tuples"] >= 3


def test_figure_series_typed_vector():
    claim = "| DTA 8B vs GDR 64B vs CPU 64B | 带宽 | 6.4 vs 15.9 vs 12.8 Gbps |"
    assert check(claim, BARS.replace(" and 12.8 Gbps", ""))["mismatch_count"] == 0
    assert check(claim.replace("6.4 vs 15.9", "15.9 vs 6.4"), BARS)["mismatch_count"] > 0


@pytest.mark.parametrize(("text", "body", "clip"), [
    ("DTA 8B 15 Gbps", BARS, 0),
    ("GDR 64B 12.8 Gbps", BARS, 0),
    ("DTA 8B 6.4 GBps", BARS, 0),
    ("CPU 64B 12.8 Gbps", BARS, 7),
    ("CPU 64B 12.8 Gbps", BARS.replace("10\n", "11\n"), 0),
    ("RDMA 64B 带 memcopy 的 12.8 Gbps", BARS.replace("with memcopy.", "without memcopy."), 0),
])
def test_figure_ticks_mismatched_series_and_incomplete_sources_rejected(text, body, clip):
    assert check(text, body, clip=clip)["mismatch_count"] > 0
