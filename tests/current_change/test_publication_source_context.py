"""Target the byline, measurement and attribution failures in a deep-web draft."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import extract_claims, include_reading_spans, mentions_source_role
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget
from app.long_report import Article, _assemble, write_long_report
from app.publication_revision import _review_period_edit


def assemble(text, kinds, *, zh=True):
    article = Article.model_validate({
        "title": "Transport", "lead": {"text": text, "citations": [1, 2]},
        "sections": [{"heading": "Results", "paragraphs": [
            {"text": "A separate control was measured.", "citations": [3]}]}]})
    content, _ = _assemble(article, [NS(citation=i, role="support") for i in (1, 2, 3)],
                           secondary=kinds, is_zh=zh)
    claim = extract_claims(content)[0]
    assert claim["citation_ids"] == [1, 2]
    return claim["text"]


@pytest.mark.parametrize("kind,text,zh", [
    ("industry_reporting", "该规范支持多路径传输。", True),
    ("industry_reporting", "The specification supports multipath transport.", False),
    ("community", "两种设备都需要更新固件。", True),
])
def test_shared_account_type_visible_to_auditor(kind, text, zh):
    claim = assemble(text, {1: kind, 2: kind}, zh=zh)
    assert mentions_source_role(claim, kind) and text in claim


@pytest.mark.parametrize("kinds,text", [
    ({1: "community", 2: "industry_reporting"}, "该规范提供多路径功能。"),
    ({1: "industry_reporting"}, "该规范提供多路径功能。"),
    ({1: "community", 2: "community"}, "官方确认设备兼容。"),
    ({1: "industry_reporting", 2: "industry_reporting"}, "因此建议先测量多路径性能。"),
])
def test_no_attribution_invented_for_mixed_sources_or_writer(kinds, text):
    assert assemble(text, kinds).startswith(text)


@pytest.mark.parametrize("sentence", [
    "不能参与 2024–2025 当期比较", "不能与 2024–2025 年混部结果混合排名",
    "不能作为 2024–2025 当期混部实绩的证据",
])
def test_exclusion_preserves_actual_date_but_does_not_assert_review_years(sentence):
    source = "该工作发表于 2011 年，属于窗口外背景，" + sentence + "。 [citation:7]"
    proposal = _review_period_edit("# 分析（研究时段 2024–2025）\n\n" + source,
                                   dict(model_verdict="supported", text=source,
                                        unverified_quantities=["2024", "2025"]))
    assert proposal and "2011" in proposal and "2024" not in proposal and "2025" not in proposal
    assert "不能" in proposal and "时段" in proposal
    assert extract_claims(proposal)[0]["citation_ids"] == [7]


@pytest.mark.parametrize("sentence", [
    "该团队在 2024–2025 年取得实测结果。", "不能参与 2022–2023 当期比较。",
    "该产品在 2024–2025 年部署，不能参与 2024–2025 当期比较。",
])
def test_do_not_relabel_factual_dates_or_a_different_window(sentence):
    assert not _review_period_edit("# 研究时段 2024–2025", dict(
        model_verdict="supported", text=sentence, unverified_quantities=["2024", "2025"]))


def test_editor_gets_verifiable_byline_and_distinct_conditions_without_a_second_model_read():
    header = "[Page 1]\nPacket processing at scale\nA. Example and H. Author, Example University\nAbstract\n"
    first = "For the web workload we observed 14.81 Mpps per core at 100 microseconds."
    second = "For the cache workload we observed 34.11 Mpps per core at 100 microseconds."
    content = header + ("We study the observed packet rate in a network. " * 11) + "\n" + first + "\n" + (
        "We compare the same sampling process across traffic classes. " * 6) + "\n" + second
    source = Evidence(evidence_id="a", source_title="Packet processing at scale",
                      source_url="https://lab.example/paper.pdf", content=content, collected_by="browser",
                      acquisition={"coverage": "full_text"})
    calls = []

    def create(**request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        calls.append(data)
        if "sources" in data:
            passages = data["sources"][0]["excerpts"]
            selected = next(x for x in passages if "14.81" in x["quote"])
            result = {"notes": [{"citation": 1, "quote": selected["quote_id"], "finding": "untrusted summary",
                                 "condition": "web", "role": "support"}]}
        else:
            received = json.dumps(data["notes"], ensure_ascii=False)
            result = {"title": "Packet processing", "lead": {
                "text": "Example University tested packet rates." if "Example University" in received
                else "The study tested packet rates.", "citations": [1]},
                "sections": [{"heading": "Workloads", "paragraphs": [
                    {"text": second if "34.11" in received else first, "citations": [1]}]}]}
        return NS(choices=[NS(message=NS(content=json.dumps(result)), finish_reason="stop")],
                  usage={"prompt_tokens": 2000, "completion_tokens": 300, "total_tokens": 2300})

    budget, spans = ModelTokenBudget(None), {}
    client = NS(chat=NS(completions=NS(create=create)), route_info={
        "provider": "agnes", "data_class": "internal", "model": "agnes-3.0-pro"})
    text = write_long_report(
        question="Compare packet performance by workload and identify the authors and affiliations.",
        analysis="", evidence=[source], system="", client=BudgetedClient(client, budget, "report"),
        model="agnes-3.0-pro", budget=budget, located_spans=spans, retained={}, on_section=lambda *_: None,
        manifest={}, editor_context={}, scope_contract={"tier": "deep_web", "target_fetched_pages": 240})
    assert len(calls) == 2
    assert "Example University" in text and second in text
    passages = include_reading_spans([], [source], [1], spans)
    for value in ("Example University", "14.81", "34.11"):
        assert any(value in x["quote"] and x["quote"] == content[x["start"]:x["end"]] for x in passages)
