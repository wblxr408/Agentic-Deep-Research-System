"""Exercise the long-report writer through the consumer's actual claim parser."""
import json

from app import long_report
from app.claim_verification import extract_claims, mentions_source_role
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget


def write(monkeypatch, paragraphs, *, comparisons=(), visuals=(), is_zh=True, counter=False):
    sources = [
        ("industry_reporting", "The tool tracks latency and supports sampling at 1.5 ms."),
        ("community", "We observed lower throughput under load with the new software."),
        ("conference_paper", "In our controlled trial, the single stream reduced latency by 8%."),
    ]
    originals = [
        Evidence(evidence_id=f"test-{n}", source_url=f"https://site{n}.org/article",
                 source_title="Community forum media reports", content=text * 15, collected_by="browser",
                 acquisition={"source_kind": kind, "coverage": "full_text"})
        for n, (kind, text) in enumerate(sources, 1)
    ]
    requests = {}

    def respond(client, model, budget, messages, operation, *args, **kwargs):
        data = json.loads(messages[1]["content"].splitlines()[1])
        requests[operation] = data
        if operation == "long_reading":
            result = {"notes": [
                {"citation": s["citation_id"], "quote": 1, "finding": "Observation",
                 "condition": "trial", "role": "counter" if counter and s["citation_id"] == 2 else "support"}
                for s in data["sources"]
            ]}
        elif operation == "long_counter_reading":
            result = {"paragraphs": [{"text": "高负载下吞吐降低。", "citations": [2]}]}
        else:
            result = {"title": "测试", "lead": {"text": "新工具支持时延跟踪。" if is_zh else "The tool tracks latency.",
                                               "citations": [1]},
                      "sections": [{"heading": "敏感性", "paragraphs": [
                          {"text": text, "citations": ids} for text, ids in paragraphs],
                          "comparisons": list(comparisons), "visuals": list(visuals)}]}
        return json.dumps(result, ensure_ascii=False)

    monkeypatch.setattr(long_report, "_response", respond)
    manifest = {}
    text = long_report.write_long_report(
        question="比较新工具的负载敏感性" if is_zh else "Compare the tools under load",
        analysis="Tests", evidence=originals, system="", client=object(), model="agnes-3.0-pro",
        budget=ModelTokenBudget(None), located_spans={}, retained={}, on_section=lambda *_: None,
        manifest=manifest, editor_context={}, scope_contract={"tier": "deep_web"},
    )
    assert manifest["selected_sources"] == 3
    return text, extract_claims(text), requests


def test_individual_sentences_and_counterexample_carry_their_own_source_role(monkeypatch):
    text, rows, requests = write(monkeypatch, [
        ("这款新工具可以在同一链路上跟踪并计算请求的端到端时延。采样间隔在这次测试中设为 1.5 ms。", [1]),
        ("单流实测延迟降低 8%。", [3]),
    ], counter=True)
    assert len(rows) == 5
    for row in rows:
        if row["citation_ids"] == [1]:
            assert mentions_source_role(row["text"], "industry_reporting")
        if row["citation_ids"] == [2]:
            assert mentions_source_role(row["text"], "community")
            assert "官方" not in row["text"]
    assert "单流实测延迟降低 8%。 [citation:3]" in text
    assert "1.5 ms" in text
    assert [row["citation_ids"] for row in rows] == [[1], [1], [1], [3], [2]]
    assert requests["long_counter_reading"]["notes"][0]["source_kind"] == "community"


def test_editor_receives_only_the_collected_roles_for_available_originals(monkeypatch):
    _, rows, requests = write(monkeypatch, [("单流实测延迟降低 8%。", [3])], counter=True)
    editor = requests["long_editing"]
    assert editor["required_attributions"] == [
        {"citation_id": 1, "source_kind": "industry_reporting"},
        {"citation_id": 2, "source_kind": "community"},
    ]
    assert requests["long_counter_reading"]["notes"][0]["source_kind"] == "community"
    assert rows[-1]["citation_ids"] == [2]


def test_mixed_citations_use_local_roles_and_leave_an_ambiguous_pair_unassigned(monkeypatch):
    text, rows, _ = write(monkeypatch, [
        ("试验记录显示单流时延降低 8%[3]。高负载下吞吐降低[2]。可跟踪时延[1]。", [3, 2, 1]),
        ("两项材料的试验条件不同。", [1, 3]),
        ("据行业媒体报道，该工具可配置采样间隔。", [1]),
        ("论坛回复者称，升级后吞吐下降。", [2]),
    ])
    assert [row["citation_ids"] for row in rows[1:4]] == [[3], [2], [1]]
    assert not mentions_source_role(rows[1]["text"], "industry_reporting")
    assert mentions_source_role(rows[2]["text"], "community")
    assert not mentions_source_role(rows[2]["text"], "industry_reporting")
    assert mentions_source_role(rows[3]["text"], "industry_reporting")
    assert rows[4]["text"] == "两项材料的试验条件不同。 [citation:1][citation:3]"
    assert rows[5]["text"] == "据行业媒体报道，该工具可配置采样间隔。 [citation:1]"
    assert rows[6]["text"] == "论坛回复者称，升级后吞吐下降。 [citation:2]"


def test_table_shapes_captions_and_primary_results_are_preserved(monkeypatch):
    table = [
        {"subject": "New kit", "condition": "At 1.5 ms", "outcome": "Sampling enabled", "citations": [1]},
        {"subject": "Trial", "condition": "Peak load", "outcome": "Throughput fell", "citations": [2]},
        {"subject": "Baseline", "condition": "Single stream", "outcome": "Latency fell 8%", "citations": [3]},
    ]
    visual = {"kind": "diagram", "spec": {"title": "Sampling"}, "caption": "Throughput fell under load.",
              "citations": [2]}
    text, rows, _ = write(monkeypatch, [("The trial measured the baseline.", [3])],
                          comparisons=table, visuals=[visual], is_zh=False)
    assert all(row["text"].count("|") == 5 for row in rows[-3:])
    assert rows[-3]["text"].startswith("| New kit | At 1.5 ms |")
    assert mentions_source_role(rows[-3]["text"], "industry_reporting")
    assert mentions_source_role(rows[-2]["text"], "community")
    assert rows[-1]["text"] == "| Baseline | Single stream | Latency fell 8% | [citation:3] |"
    assert mentions_source_role(rows[-4]["text"], "community")
    assert "Throughput fell under load." in text


def test_never_turn_writer_inference_or_unverified_employment_into_an_account(monkeypatch):
    _, rows, _ = write(monkeypatch, [
        ("本报告建议团队先测试负载敏感性。", [1]),
        ("厂商支持人员在社区答复中确认兼容。", [2]),
        ("由此推断，实验的条件不同。", [1]),
        ("厂商技术人员确认新系统支持该配置。", [2]),
        ("该结果不代表所有配置都能实现同样的效果。", [1]),
    ])
    assert rows[1]["text"] == "本报告建议团队先测试负载敏感性。 [citation:1]"
    assert rows[2]["text"] == "厂商支持人员在社区答复中确认兼容。 [citation:2]"
    assert rows[3]["text"] == "由此推断，实验的条件不同。 [citation:1]"
    assert rows[4]["text"] == "厂商技术人员确认新系统支持该配置。 [citation:2]"
    assert rows[5]["text"] == "该结果不代表所有配置都能实现同样的效果。 [citation:1]"


def test_citation_after_punctuation_stays_with_previous_sentence(monkeypatch):
    _, rows, _ = write(monkeypatch, [
        ("跟踪时延。[1] 高负载下吞吐降低。[2] 试验对照条件为单流。[3]", [1, 2, 3]),
    ])
    assert [row["citation_ids"] for row in rows] == [[1], [1], [2], [3]]
    assert mentions_source_role(rows[1]["text"], "industry_reporting")
    assert mentions_source_role(rows[2]["text"], "community")
    assert not mentions_source_role(rows[3]["text"], "community")
