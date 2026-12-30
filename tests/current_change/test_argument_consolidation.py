"""Only semantically redundant arguments may leave the reader's report."""
import json
from types import SimpleNamespace as NS

import pytest

from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded
from app.long_report import write_long_report


LEAD = "两家医院的人群不同，门诊等待时间下降 17% 与 28% 不能直接比较。"
REPEAT = "不能按 17% 和 28% 的门诊降幅给两家医院排名，因为患者群体不同。"
BOUND = "门诊患者的年龄结构不同，两个院区的等待时间降幅不能外推到急诊。"
EXTRA = "夜间对照中，等候时间只缩短了 3 分钟。"
INFERENCE = "老年门诊以甲院为先验更合适，因为乙院只收集了儿童门诊数据。"
PARAPHRASE = "考虑到乙院仅纳入儿童门诊，评估老年门诊时甲院的数据更有参考价值。"
CONTROL = "若两院按年龄和时段重新分层后差异消失，应改变判断。"
OPPOSITE = "两家医院的门诊降幅可以直接排名。"


class Writer:
    def __init__(self, *, wrong=None, distinct=False):
        self.wrong = wrong
        self.distinct = distinct
        self.calls = []
        self.manifest = {}

    def with_operation(self, operation, **kwargs):
        def generate(messages, **_):
            data = json.loads(next(s for s in messages[1]["content"].splitlines() if s.startswith("{")))
            self.calls.append(operation)
            if operation == "long_reading":
                obj = {"notes": [{"citation": i, "quote": 1, "role": "support",
                                  "condition": "outpatient", "finding": "Waits fell"}
                                 for i in [1, 2, 3]]}
            elif operation == "long_editing":
                def p(text, refs):
                    return {"text": text, "citations": refs}
                obj = {"title": "院区排队", "lead": p(LEAD, [1, 2]),
                       "sections": [{"heading": "结果", "paragraphs": [p(REPEAT, [2, 1]), p(BOUND, [1, 2])],
                                     "comparisons": [{"subject": name, "condition": "门诊",
                                                      "outcome": n, "citations": [i]}
                                                     for i, name, n in [(1, "甲院", "17%"), (2, "乙院", "28%")]],
                                     "synthesis": {**p(INFERENCE, [1, 2]), "relation": "different_conditions"}},
                                    {"heading": "情景", "paragraphs": [
                                        p(PARAPHRASE, [1, 2]), p(EXTRA, [1, 2]), p(OPPOSITE, [1, 2]),
                                        p(CONTROL, [1, 2]), p("丙院对照尚未完成。", [3])]}]}
                if self.distinct:
                    obj["sections"] = [{"heading": "人群", "paragraphs": [
                        p("甲院老年患者夜间等候时间缩短。", [1]), p("乙院仅覆盖儿童等待时间。", [2])]}]
            elif operation == "long_argument_review":
                if self.wrong == "truncated":
                    raise TokenBudgetExceeded("model_output_limit")
                refs = {r["text"]: r["id"] for r in data["passages"]}
                assert all(k in refs for k in (LEAD, REPEAT, PARAPHRASE, INFERENCE))
                pairs = [(REPEAT, LEAD), (PARAPHRASE, INFERENCE)]
                if self.wrong == "cycle":
                    pairs = [(REPEAT, PARAPHRASE), (PARAPHRASE, REPEAT)]
                if self.wrong == "overreach":
                    pairs += [(EXTRA, LEAD), (CONTROL, LEAD), (OPPOSITE, LEAD), (LEAD, REPEAT),
                              (BOUND, LEAD), (INFERENCE, LEAD)]
                obj = {"duplicates": [{"remove": refs[a], "retain": refs[b], "reason": "同一命题无新增条件"}
                                      for a, b in pairs if a in refs and b in refs]}
                if self.wrong == "malformed":
                    obj = {"duplicates": [{"remove": True, "retain": 4, "replacement": "untrusted"}]}
            else:
                raise AssertionError(operation)
            return NS(choices=[NS(finish_reason="stop", message=NS(content=json.dumps(obj)))])
        return NS(chat=NS(completions=NS(create=generate)))

    def report(self):
        return write_long_report(
            question="如何比较不同医院的排队等待时长？", analysis="", model="fixture", system="Write",
            evidence=[Evidence(evidence_id=f"ev-{i}", source_title=f"Hospital {i}", collected_by="browser",
                               content=(f"Hospital {i} experienced shorter waiting times for outpatients. " * 12),
                               acquisition={"coverage": "full_text"}) for i in (1, 2, 3)],
            client=self, budget=ModelTokenBudget(None), on_section=lambda *_: None, manifest=self.manifest,
            editor_context={}, located_spans={}, retained={}, scope_contract={"tier": "deep_web"})


def test_consolidate_across_sections_without_losing_facts_or_synthesis_bindings():
    writer = Writer()
    report = writer.report()
    assert REPEAT not in report and PARAPHRASE not in report
    assert all(text in report for text in (LEAD, BOUND, EXTRA, INFERENCE, CONTROL, OPPOSITE))
    assert "| 甲院 | 门诊 | 17% |" in report and "| 乙院 | 门诊 | 28% |" in report
    assert writer.manifest["cited_sources"] == [1, 2, 3]
    assert writer.manifest["argument_review"]["removed"] == 2
    bound, = writer.manifest["synthesis_requirements"]
    claim, = [c for c in extract_claims(report) if c["paragraph_id"] == bound["paragraph_id"]]
    assert INFERENCE in claim["text"] and claim["citation_ids"] == [1, 2]
    assert writer.calls == ["long_reading", "long_editing", "long_argument_review"]


def test_untrusted_deletions_cannot_drop_explicit_conditions_figures_or_sources():
    writer = Writer(wrong="overreach")
    report = writer.report()
    assert all(text in report for text in (LEAD, BOUND, EXTRA, INFERENCE, CONTROL, OPPOSITE, "丙院对照尚未完成。"))
    assert REPEAT not in report


@pytest.mark.parametrize("wrong", ["cycle", "malformed", "truncated"])
def test_ambiguous_or_broken_review_keeps_the_report(wrong):
    writer = Writer(wrong=wrong)
    report = writer.report()
    assert REPEAT in report and PARAPHRASE in report and "untrusted" not in report
    assert writer.calls.count("long_editing") == 1


def test_related_topic_alone_does_not_trigger_an_extra_call():
    writer = Writer(distinct=True)
    report = writer.report()
    assert "甲院老年患者" in report and "乙院仅覆盖" in report
    assert writer.calls == ["long_reading", "long_editing"]


@pytest.mark.parametrize("layout", ["figures", "prose"])
def test_same_section_single_source_retains_visuals_and_distinct_explanations(layout):
    caption = ("数据来自 FACC 论文（Rate-adaptive RDMA congestion control for AI clusters）："
               "大流平均流完成时间较 DCQCN 降 62.3%、TIMELY 降 59.5%、HPCC 降 19.0%、"
               "DCQCN+TCD 降 44.1%、ACC 降 18.9%、PACC 降 60.6%；选段未给出工作负载与拓扑，仅在该论文内部可比。")
    repeat = ("面向 AI 集群的 FACC 以速率自适应为核心，报告大流平均流完成时间较 DCQCN、TIMELY、HPCC、"
              "DCQCN+TCD、ACC、PACC 分别降 62.3%、59.5%、19.0%、44.1%、18.9%、60.6%；"
              "选段未给出其工作负载与拓扑，这些数字只能在该论文内部比较。")
    result = "FACC 在短流测试中较 HPCC 降 5%。"
    unique = ["FACC 通过监测队列增长来调整发送速率。", "仅在高负载条件下，短流较 HPCC 降 5%。",
              "短流较 HPCC 未能降 5%。", "短流较 HPCC 降 7%。",
              repeat.replace("62.3%、59.5%", "59.5%、62.3%"), repeat.replace("DCQCN、TIMELY", "TIMELY、DCQCN")]
    chart = {"title": "FACC", "labels": ["DCQCN", "TIMELY"], "values": [62.3, 59.5]}

    class LocalWriter(Writer):
        def with_operation(self, operation, **kwargs):
            if operation not in {"long_editing", "long_argument_review"}:
                return super().with_operation(operation, **kwargs)

            def generate(messages, **_):
                self.calls.append(operation)
                if operation == "long_editing":
                    texts = [repeat, *unique, result] if layout == "figures" else [repeat, caption, *unique]
                    section = {"heading": "基线对照", "paragraphs": [{"text": t, "citations": [1]} for t in texts]}
                    if layout == "figures":
                        section["visuals"] = [{"kind": "chart", "spec": chart, "caption": caption, "citations": [1]}]
                        section["comparisons"] = [
                            {"subject": "FACC", "condition": "短流测试对比 HPCC", "outcome": "降 5%", "citations": [1]},
                            {"subject": "FACC", "condition": "大流测试对比 HPCC", "outcome": "降 19.0%", "citations": [1]}]
                    obj = {"title": "拥塞控制", "lead": {"text": "按基线比较。", "citations": [2]}, "sections": [section]}
                else:
                    data = json.loads(next(s for s in messages[1]["content"].splitlines() if s.startswith("{")))
                    refs = {r["text"]: r for r in data["passages"]}
                    pairs = [(repeat, caption), (unique[-1], caption), (unique[-2], caption)]
                    if layout == "figures":
                        row = next(text for text in refs if "短流测试对比 HPCC" in text)
                        assert not refs[row]["removable"] and not refs[caption]["removable"]
                        pairs += [(result, row), (row, caption), (caption, row), *((t, row) for t in unique[:4])]
                    obj = {"duplicates": [{"remove": refs[a]["id"], "retain": refs[b]["id"], "reason": "同组证据"}
                                          for a, b in pairs]}
                return NS(choices=[NS(finish_reason="stop", message=NS(content=json.dumps(obj)))])
            return NS(chat=NS(completions=NS(create=generate)))

    writer = LocalWriter()
    report = writer.report()
    assert repeat not in report
    assert caption + " [citation:1]" in report
    assert all(text + " [citation:1]" in report for text in unique)
    if layout == "figures":
        assert result not in report
        assert json.loads(report.split("```chart\n")[1].split("\n```")[0]) == chart
        assert "| FACC | 短流测试对比 HPCC | 降 5% | [citation:1] |" in report
        assert "| FACC | 大流测试对比 HPCC | 降 19.0% | [citation:1] |" in report
    assert writer.calls.count("long_argument_review") == 1
