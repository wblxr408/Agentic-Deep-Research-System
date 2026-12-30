"""Current numeric audit failures, with report-level checks on minimal retained layouts."""

import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.graph.state import Evidence


def check(sentence, *sources, shorten=False):
    evidence = [Evidence(evidence_id=f"source-{i}", collected_by="browser", content=source,
                         acquisition={"coverage": "full_text"}) for i, source in enumerate(sources)]
    checks = []
    for item in evidence:
        end = len(item.content)
        start = 10 if shorten else 0
        checks.append(dict(quote_valid=True, evidence_id=item.evidence_id, quote_start=start,
                           quote_end=end, source_quote=item.content[start:]))
    row = dict(text=sentence, claim_id="claim:1", citation_ids=list(range(1, len(sources) + 1)),
               source_checks=checks)
    return verify_numeric_claims_deterministic([row], evidence)


TABLE = """# streams
CPU/sec
Gbps
Linux TCP
1 stream
1.17
22.0
200 streams
1.15
12.4
Snap/Pony
1 stream
1.05
38.5
200 streams
1.05
39.1
Snap/Pony
1 stream
1.05
67.5
w/ 5kB MTU
200 streams
1.05
65.7
Snap/Pony
1 stream
1.05
82.2
w/ 5kB+I/OAT

[Page 9]
200 streams
1.05
80.5
Table 1. Throughput measured for two network stacks.
"""


def test_stream_grid_binds_both_slash_values_with_their_own_rows_and_header_unit():
    result = check("Linux TCP 单流吞吐 22Gbps、200 并发流时降至 12.4Gbps，而 Snap/Pony 在 "
                   "1 流/200 流下为 38.5/39.1Gbps、5kB MTU 时达 67.5Gbps。", TABLE)
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 6
    assert result["mismatched_claims"] == []
    alternate = TABLE.replace("Snap/Pony", "Other/Stack").replace("39.1", "44.2")
    assert check("Other/Stack at 200 streams achieved 44.2Gbps.", alternate)["verified_tuples"] == 1


@pytest.mark.parametrize("claim", [
    "Snap/Pony 在 1 流/200 流下为 12.4/39.1Gbps。",
    "Snap/Pony 在 1 流/200 流下为 39.1/38.5Gbps。",
    "Snap/Pony 在 200 流下为 12.4Gbps。",
    "Linux TCP 在 200 流下为 1.15Gbps。",
    "Linux TCP 在 200 流下为 12.4GBps。",
    "Snap/Pony 在 200 流下为 67.5Gbps。",
    "Snap/Pony 在 200 流 5kB MTU 时达 67.5Gbps。",
])
def test_other_cells_or_similar_numbers_elsewhere_cannot_fix_a_wrong_stream_binding(claim):
    unrelated = "Elsewhere 12.4Gbps, 39.1Gbps, 1.15Gbps, 67Gbps and 38.5Gbps."
    assert check(claim, TABLE + unrelated)["mismatch_count"] > 0


def test_unseen_header_is_not_inferred_from_a_partial_window_or_a_bare_figure():
    claim = "Linux TCP 在 200 流下为 12.4Gbps。"
    assert check(claim, TABLE, shorten=True)["mismatch_count"] == 1
    assert check(claim, TABLE.replace("Gbps", "unknown"))["mismatch_count"] == 1
    assert check(claim, TABLE.replace("1.15\n", ""))["mismatch_count"] == 1


def test_escaped_percent_range_stays_one_observation_and_cannot_borrow_endpoints():
    claim = "吞吐降至带宽的 1-10%。"
    source = r"Throughput as low as 1-10\% of bandwidth."
    result = check(claim, source, "A separate 1% reading.")
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 2
    assert check(claim, "A 1% decrease.", "An unrelated 10% change.")["verified_tuples"] == 0
    assert check(claim, source.replace("1-10", "2-10"), "Another 1%.")["verified_tuples"] == 0
    assert check("吞吐为带宽的 10%。", source)["mismatch_count"] == 1
    assert check(claim, r"1-10\% of bandwidth.", shorten=True)["mismatch_count"] == 2


@pytest.mark.parametrize("text", [
    "队列占用降 3 倍。",
    "| 方案 | 仿真 | 队列占用降 3 倍 |",
    "遥测使队列占用降 3 倍，处理容量提升 10-15 倍。",
])
def test_factor_words_are_ratios_in_the_anchored_observation(text):
    result = check(text, "decreases queue occupancy by a factor of three, with load held constant.",
                   "Improved processing capacity by 10-15 times.")
    expected = 3 if "10-15" in text else 1
    assert result["verified_tuples"] == result["total_numeric_tuples"] == expected


@pytest.mark.parametrize("source", [
    "increases queue occupancy by a factor of three.",
    "decreases queue occupancy by a factor of three hundred.",
    "decreases queue occupancy by a factor of three to five.",
    "decreases queue occupancy by a factor of three percent.",
    "decreases queue occupancy by a factor of four.",
    "decreases queue occupancy by a factor of three-and-a-half.",
    "decreases queue occupancy by a factor of three quarters.",
    "Repeated the test three times.",
])
def test_reversed_factor_or_ambiguous_qualifier_cannot_support_the_decrease(source):
    assert check("队列占用降 3 倍。", source)["mismatch_count"] == 1


OVERHEAD = """Metadata Overhead (Bytes) FCT Reduction (%) Utilization Gain (%)
32 B
22%
12%
64 B
28%
17%
96 B
30%
20%
"""
METRICS = "元数据开销随 32、64、96 字节分别对应流完成时间降 22%、28%、30% 与利用率升 12%、17%、20%。"


def test_metadata_comparison_checks_every_size_and_observation_in_its_column():
    result = check(METRICS, OVERHEAD)
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 9
    assert check(METRICS, OVERHEAD, shorten=True)["verified_tuples"] == 0


@pytest.mark.parametrize(("correct", "wrong"), [
    ("32、64", "64、32"), ("32、64", "32、48"), ("32、64、96", "32、96"),
    ("22%、28%", "28%、22%"), ("12%、17%", "17%、12%"), ("12%、17%", "22%、28%"),
])
def test_lists_of_correct_figures_cannot_be_reassigned_to_other_workloads_or_metrics(correct, wrong):
    unrelated = "Another test measured 32 bytes, 48 bytes, 64 bytes and 96 bytes."
    assert check(METRICS.replace(correct, wrong), OVERHEAD, unrelated)["mismatch_count"]


def test_wrong_mtu_cannot_use_the_default_table_measurement():
    result = check("Snap/Pony 在 200 流 10kB MTU 时达 39.1Gbps。", TABLE + "Other tests: 10kB MTU.")
    assert result["mismatch_count"] == 1


def test_missing_grid_cannot_fall_back_to_unordered_numbers_in_prose():
    source = ("32 bytes FCT 22% gain 12%. 64 bytes FCT 28% gain 17%. "
              "96 bytes FCT 30% gain 20%.")
    swapped = METRICS.replace("22%、28%", "28%、22%")
    assert check(swapped, source)["verified_tuples"] == 0


def test_nearby_grid_values_cannot_be_swapped_within_rounding_tolerance():
    grid = OVERHEAD.replace("22%", "89%").replace("28%", "90%")
    assert check(METRICS.replace("22%、28%", "90%、89%"), grid)["mismatch_count"] == 2
    assert check(METRICS.replace("22%、28%", "89%、90%"), grid)["mismatch_count"] == 0


@pytest.mark.parametrize("claim", [
    "Snap/Pony without TSO 1 stream achieved 67.5Gbps.",
    "Snap/Pony 未启用 TSO 单流时达 67.5Gbps。",
    "Snap/Pony with TSOv2 1 stream achieved 38.5Gbps.",
    "Snap/Pony 在 1 流 15kB MTU 时达 67.5Gbps。",
    "Snap/Pony 在 5kB MTU 下，200 流时达 39.1Gbps。",
])
def test_stream_options_are_explicit_and_cannot_be_negated_or_silently_dropped(claim):
    source = TABLE.replace("5kB MTU", "TSO") if "TSO" in claim else TABLE
    assert check(claim, source + "Another run used 15kB MTU.")["mismatch_count"] == 1


def test_complete_option_allows_equivalent_bits_and_bytes_rates():
    source = TABLE.replace("5kB MTU", "TSO")
    converted = "Snap/Pony with TSO 1 stream achieved 8.4375 GBps."
    assert check(converted, source)["verified_tuples"] == 1
    assert check(converted.replace("GBps", "Gbps"), source)["mismatch_count"] == 1


@pytest.mark.parametrize("separate", [False, True])
def test_paired_stream_rates_cannot_be_composed_from_two_experiments(separate):
    alternate = TABLE.replace("38.5", "30.0").replace("39.1", "44.2")
    evidence = [TABLE, alternate] if separate else [TABLE + alternate]
    assert check("Snap/Pony 在 1 流/200 流下为 38.5/44.2Gbps。", *evidence)["mismatch_count"]
    assert check("Snap/Pony 在 1 流/200 流下为 30.0/44.2Gbps。", *evidence)["mismatch_count"] == 0


def test_stream_rounded_result_must_not_be_an_exact_different_row():
    table = TABLE.replace("38.5", "38.6")
    assert check("Snap/Pony 在 1 流/200 流下为 39.1/38.6Gbps。", table)["mismatch_count"] == 2


@pytest.mark.parametrize(("claim", "source"), [
    ("延迟降低 3 倍。", "It did not reduce latency by a factor of three."),
    ("延迟降低 3 倍。", "It failed to reduce latency by a factor of three."),
    ("延迟上升 3 倍。", "It improved latency by a factor of three."),
    ("吞吐量和带宽提高 3 倍。", "It increased throughput by a factor of three."),
])
def test_factor_words_cannot_invent_a_direction_or_an_extra_metric(claim, source):
    assert check(claim, source)["mismatch_count"] == 1


@pytest.mark.parametrize("reading", [
    r"35\%–55%", r"35%-55\%", r"35\%-55\%", r"35∼55\%", r"35\%至55％",
])
def test_mixed_pdf_percent_range_needs_both_endpoints_in_the_same_observation(reading):
    source = f"Range {reading} of bandwidth."
    claim = "吞吐量达到链路带宽的 35%–55%。"
    assert check(claim, source)["verified_tuples"] == 2
    assert check(claim, source, shorten=True)["mismatch_count"] == 2
    for value in (35, 55):
        assert check(f"吞吐量达到链路带宽的 {value}%。", source)["mismatch_count"] == 1


def test_escaped_report_percentages_cannot_be_abstained_or_assembled_from_multiple_sources():
    claim = r"吞吐量达到链路带宽的 35\%–55\%。"
    assert check(claim, r"Range 35\%–45%.", r"Range 45%-55\%.")["mismatch_count"] == 2
    assert check(claim, "35% independently.", "55% independently.")["mismatch_count"] == 2
    assert check(claim, "Range 35–55%.")["verified_tuples"] == 2


@pytest.mark.parametrize("reading", [r"35\%–55%", "35%–55%", "35–55%"])
def test_two_clipped_quotes_cannot_be_reassembled_into_an_unseen_range(reading):
    source = f"Throughput {reading} of capacity."
    evidence = Evidence(evidence_id="page", collected_by="browser", content=source,
                        acquisition={"coverage": "full_text"})
    pivot = source.index("–")
    quotes = [dict(quote_valid=True, evidence_id="page", quote_start=a, quote_end=b, source_quote=source[a:b])
              for a, b in ((0, pivot), (pivot, len(source)))]
    for value in ("35%–55%", "35%", "55%"):
        row = dict(text=f"吞吐为 {value}。", claim_id="claim:1", citation_ids=[1], source_checks=quotes)
        result = verify_numeric_claims_deterministic([row], [evidence])
        assert result["verified_tuples"] == 0 and result["mismatch_count"] > 0


def test_grouped_percent_digits_cannot_leave_a_fixed_endpoint():
    source = r"Increased by 1,200–1,500\%."
    assert check("增长 1500%。", source)["mismatch_count"] == 1
    assert check("增长 1200–1500%。", source)["verified_tuples"] == 2
