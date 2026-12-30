"""One editorial request and one optional comparison, with no live provider."""
from types import SimpleNamespace as NS

from test_wide_report_recovery import ModelTokenBudget, articles, payload, reply, write_long_report


class Selection:
    def __init__(self, stage):
        self.stage = stage
        self.calls = []
        self.manifest = {}

    def with_operation(self, operation, **kwargs):
        def generate(**request):
            packet = payload(request["messages"])
            self.calls.append(operation)
            if operation.startswith("long_reading"):
                def role(n):
                    if n > 22:
                        return "excluded"
                    if n in {4, 5, 6, 7, 8}:
                        return "context"
                    return "support"
                return reply({"notes": [
                    {"citation": s["citation_id"], "quote": 1, "role": role(s["citation_id"]),
                     "finding": "Guessed improvement of 85% over the baseline.",
                     "condition": "Production network"} for s in packet["sources"]]})
            if operation == "long_editing":
                self.edit = packet
                comparisons = packet.get("baseline_candidates", {})
                optional = [n for numbers in comparisons.values() for n in numbers]
                paragraphs = [{"text": "Current evidence tracks the links.", "citations": [2]}]
                if self.stage == "first" and 5 in optional:
                    paragraphs.append({"text": "In an earlier lab test the latency was 8 ms.", "citations": [5]})
                return reply({"title": "Link controls",
                              "lead": {"text": "Measure each link in context.", "citations": [1]},
                              "sections": [{"heading": "Baselines", "paragraphs": paragraphs}]})
            if operation == "long_argument_review":
                return reply({"duplicates": []})
            assert operation == "long_evidence_comparison"
            self.comparison = packet
            offered = {x["citation"] for x in packet["candidates"]}
            additions = []
            if self.stage == "second" and 4 in offered:
                additions = [
                    {"section": 1, "text": "A controlled switch test measured 11 ms.", "citations": [4]},
                    {"section": 1, "text": "The same site also reported a link.", "citations": [3]},
                ]
            if 9 in offered:
                additions.append({"section": 1, "text": "A mirror is a second replication.", "citations": [9]})
            return reply({"additions": additions})
        return NS(chat=NS(completions=NS(create=generate)))

    def report(self):
        evidence = articles(121)
        for n, page in enumerate(evidence, 1):
            page.source_url = f"https://lab{n if n != 4 else 3}.org/data/{n}"
        for n, value, year in [(4, 11, "2025"), (5, 8, "2018"), (6, 17, "2026"), (7, 16, "2025")]:
            page = evidence[n-1]
            page.content = f"Under shared load the lab measured switch latency at {value} ms. " * 14
            page.acquisition["indexed_date"] = year
        evidence[6].acquisition["source_kind"] = "industry_reporting"
        evidence[8].content = evidence[0].content
        return write_long_report(
            question="Compare switch latency under load in 2024–2025.", analysis="", evidence=evidence,
            system="Write", client=self, model="fixture", budget=ModelTokenBudget(None),
            located_spans={}, retained={}, on_section=lambda *_: None, manifest=self.manifest,
            editor_context={"review_window": {"start_date": "2024", "end_date": "2025"}},
            scope_contract={"tier": "deep_web", "target_fetched_pages": 121})


def test_first_pass_can_find_a_measured_context_only_baseline_without_promoting_a_guess():
    reader = Selection("first")
    report = reader.report()
    assert "earlier lab test" in report and "[citation:5]" in report
    assert reader.edit["baseline_candidates"] == {"before": [5]}
    assert "85%" not in report and reader.calls.count("long_editing") == 1


def test_second_pass_can_use_an_alternative_without_adding_a_mirror_or_stacking_one_site():
    reader = Selection("second")
    report = reader.report()
    assert "test measured 11 ms" in report and "[citation:4]" in report
    assert "[citation:3]" not in report and "[citation:9]" not in report
    candidates = reader.comparison["candidates"]
    assert {3, 4} <= {row["citation"] for row in candidates}
    assert not {1, 2, 6, 7, 9}.intersection(row["citation"] for row in candidates)
    assert reader.calls.count("long_evidence_comparison") == 1
    assert reader.manifest["evidence_comparison"]["added_sources"] == [4]


def test_reordered_per_baseline_figures_merge_only_when_meaning_and_conditions_agree():
    retained = "大流平均延迟较 HPCC 降 19%、TIMELY 降 59%。"
    repeat = "大流平均延迟较 TIMELY 降 59%、HPCC 降 19%。"
    paired = "大流平均延迟较 TIMELY、HPCC 分别降 59%、19%。"
    changed = [repeat.replace("59%、HPCC 降 19", "19%、HPCC 降 59"),
               retained.replace("降 19%", "升 19%"), paired.replace("分别降", "分别升"),
               paired.replace("59%、19%", "19%、59%"),
               "仅在模拟中，" + repeat, "在高负载场景中，" + retained, retained.replace("大流", "短流")]

    class Writer(Selection):
        def with_operation(self, operation, **kwargs):
            if operation not in {"long_editing", "long_argument_review"}:
                return super().with_operation(operation, **kwargs)

            def respond(**request):
                if operation == "long_editing":
                    return reply({"title": "Latency", "lead": {"text": "Compare baselines.", "citations": [1]},
                                  "sections": [{"heading": "Control", "paragraphs": [
                                      {"text": text, "citations": [2]} for text in [retained, repeat, paired, *changed]]}]})
                ids = {row["text"]: row["id"] for row in payload(request["messages"])["passages"]}
                return reply({"duplicates": [{"remove": ids[text], "retain": ids[retained], "reason": "same"}
                                             for text in [repeat, paired, *changed]]})
            return NS(chat=NS(completions=NS(create=respond)))

    reader = Writer("different")
    report = reader.report()
    assert repeat + " [citation:2]" not in report.split("\n\n")
    assert paired + " [citation:2]" not in report.split("\n\n")
    assert all(text + " [citation:2]" in report.split("\n\n") for text in [retained, *changed])
    assert reader.manifest["argument_review"]["removed"] == 2
