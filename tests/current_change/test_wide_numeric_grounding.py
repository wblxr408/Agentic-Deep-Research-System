"""Cross-language data-center measurements must retain the original quantity and unit."""
import pytest

from app.claim_verification import verify_numeric_claims_deterministic
from app.graph.state import Evidence


@pytest.mark.parametrize("claim,original,wrong", [
    ("时延从 2.44 µs 升至 5.31 µs。", "Latency 2.44 us and 5.31 μs.", "时延为 2.44 ms。"),
    ("训练中断 15 分钟。", "15-minute training interruptions.", "训练中断 15 秒。"),
    ("可收集 100M INT 报告。", "collect 100𝑀INT reports per second.", "可收集 100 亿报告。"),
    ("遥测负载为 16 B。", "telemetry payloads of 16𝐵or larger.", "遥测负载为 16 KB。"),
    ("针对 256 B 时延敏感流。", "256B Msg.", "该模型有 256 billion parameters."),
    ("Samples total 16B.", "16 billion observations.", "The packet payload is 16 B."),
    ("4 字节队列深度报告", "4𝐵queue-depth reports", "4 亿条队列深度报告"),
    ("4 字节报文", "A 4-byte packet", "4 KB 报文"),
    ("产生超 2 万 PAUSE 帧", "over 20,000 PAUSE\nframes", "生成超 2 亿 PAUSE 帧"),
])
def test_bilingual_quantity_keeps_scale_and_dimension(claim, original, wrong):
    evidence = [Evidence(evidence_id="measurement", content=original, collected_by="browser")]
    result = verify_numeric_claims_deterministic(claim + " [citation:1]", evidence)
    assert result["checked_claims"] == 1 and result["verified_tuples"] > 0
    assert result["mismatch_count"] == 0
    bad = verify_numeric_claims_deterministic(wrong + " [citation:1]", evidence)
    assert bad["mismatch_count"] == 1


def test_memory_range_requires_both_endpoints_on_a_unit_labelled_axis():
    ticks = "0.5\n1\n1.5\n2\n"

    def check(interval, axis):
        evidence = [Evidence(evidence_id="axis", content=ticks + axis, collected_by="browser")]
        return verify_numeric_claims_deterministic(f"突发大小 {interval} [citation:1]", evidence)

    assert check("0.5–2MB", "RDMA Burst Size (MB)\n0\n5")["verified_tuples"] == 2
    assert check("0.25–2MB", "RDMA Burst Size (MB)")["mismatch_count"] == 1
    assert check("0.5–2MB", "RDMA Burst Size (GB)")["mismatch_count"] == 2
    assert check("0.5–2MB", "Queue depth\nRDMA Burst Size (MB)")["mismatch_count"] == 2


def test_queue_pair_size_and_data_rates_are_all_checked_against_the_original_table():
    source = Evidence(
        evidence_id="table", collected_by="browser",
        content="BW-Hungry QP\n(64KB Msg.)\nTh.-Sensitive\n(4KB Msg.)\n88.30 Gbps\n33.25 Gbps\n"
                "57.64 Gbps\nLat-Sensitive\n(256B Msg.)\n2.44 us\n5.31 us\n90.57 Gbps",
    )
    report = ("| SCR | 64KB 带宽饥饿 QP 与 4KB 吞吐敏感 QP、256B 时延敏感 QP 竞争 | "
              "吞吐敏感 QP 由独立 88.30Gbps 降至 33.25Gbps，时延敏感 QP 时延由 2.44µs 升至 5.31µs | [citation:1] |")
    result = verify_numeric_claims_deterministic(report, [source])
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 7
    for wrong in ("33.25GB/s", "33.25GB", "33.25Mbps", "38.25Gbps"):
        bad = verify_numeric_claims_deterministic(report.replace("33.25Gbps", wrong), [source])
        assert bad["mismatch_count"] == 1
    non_bytes = verify_numeric_claims_deterministic("为时延敏感 QP 加载 256B 参数模型 [citation:1]", [source])
    assert non_bytes["mismatch_count"] == 1


def test_rate_units_and_pdf_characters_preserve_bandwidth_dimension():
    source = Evidence(evidence_id="network", collected_by="browser",
                      content="100𝐺𝑏𝑝𝑠line rate. 6.4Tbps switches. 3.3 Gb/s share. 48.972 GB/s.")
    report = "线速 100Gbps，交换机 6.4 Tb/s，均分 3.3Gbps，吞吐约 49GB/s。 [citation:1]"
    result = verify_numeric_claims_deterministic(report, [source])
    assert result["verified_tuples"] == result["total_numeric_tuples"] == 4
    assert verify_numeric_claims_deterministic("吞吐量 49Gbps [citation:1]", [source])["mismatch_count"] == 1
