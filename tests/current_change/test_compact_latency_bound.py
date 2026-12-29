from app.claim_verification import extract_quantitative_tuples


def test_compact_mixed_latency_units_keep_positive_upper_endpoint_and_signed_offsets():
    bounds = extract_quantitative_tuples("Latency: 15ns-2 µs. Offset: -2 µs.")
    assert [row["value"] for row in bounds] == [15, 2, -2]
    assert [row["value"] for row in extract_quantitative_tuples("Latency: 15ns--2 µs.")] == [15, -2]
