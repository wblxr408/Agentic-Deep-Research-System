"""Observable long-form analysis, supplied with deterministic author responses."""
import json
import sys
from collections import Counter
from types import SimpleNamespace

import pytest

from app.agents.report import ReportContractError
from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.long_report import write_long_report


FOCUS = "A measures the mean while B tests tail risk"
ANALYSIS = (FOCUS + " [citation:1][citation:2]\n\n"
            "Excluded speculation [citation:2][citation:4]\n\n"
            "A reprint must not count twice [citation:1][citation:3]")
JUDGMENT = "Because A measures the mean but B measures the tail, B is more informative for long waits unless the target switches to typical delay."
LINK = {"relation": "different_conditions", "text": JUDGMENT, "citations": [1, 2]}


def source(i):
    original = {3: 1}.get(i, i)
    text = {1: "A measured mean waiting time at noon under the old timetable.",
            2: "B measured wait at the 99th percentile on the busy evening route.",
            4: "An unrelated museum exhibition in the old station."}.get(i, f"Route {i} has a different operator.")
    return Evidence(evidence_id=f"route-{i}", source_title=f"Transport data for route {original}",
                    source_url={1: "https://arxiv.org/abs/2410.01234v1",
                                3: "https://arxiv.org/pdf/2410.01234v2.pdf"}.get(i, f"https://s{i}.org/report"),
                    content=(text + " ") * 25, collected_by="browser", acquisition={"coverage": "full_text"})


class Author:
    def __init__(self, initial=None, repair=LINK, pair=(1, 2)):
        self.initial, self.repair, self.pair = initial, repair, pair
        self.calls, self.manifest = Counter(), {}

    def with_operation(self, operation, **kwargs):
        def create(messages, **_):
            data = json.loads(next(s for s in messages[1]["content"].splitlines() if s.startswith("{")))
            self.calls[operation] += 1
            if operation == "long_reading":
                out = {"notes": [{"citation": n, "quote": 1, "finding": "Transit service", "condition": "Scheduled",
                                  "role": {1: "support", 2: "limit", 3: "support", **getattr(self, "other_roles", {})}.get(n, "excluded")}
                                 for n in (s["citation_id"] for s in data["sources"])]}
            elif operation == "long_editing":
                self.data = data
                section = {"heading": "Delays", "paragraphs": [
                    {"text": "A observed the midday mean.", "citations": [self.pair[0]]},
                    {"text": "B examined evening waits.", "citations": [self.pair[1]]}]}
                if self.initial is not None:
                    section["synthesis"] = self.initial
                if getattr(self, "other_roles", {}):
                    section["paragraphs"].append({"text": "Operators differ across routes.", "citations": [5]})
                out = {"title": "Public transport", "lead": {"text": "Timetable results vary.", "citations": [1]},
                       "sections": [section]}
                if getattr(self, "another_topic", False):
                    out["sections"].append({"heading": "Reporting periods", "paragraphs": [
                        {"text": "A ran at noon.", "citations": [1]}, {"text": "B ran at dusk.", "citations": [2]}]})
                if getattr(self, "split", False):
                    section["paragraphs"] = section["paragraphs"][:1]
                    out["sections"].extend([
                        {"heading": "Evening", "paragraphs": [{"text": "Busy service.", "citations": [2]}]},
                        {"heading": "Other routes", "paragraphs": [
                            {"text": "Single operator.", "citations": [5]}, {"text": "Several operators.", "citations": [6]}],
                         "synthesis": {"text": "Operator diversity matters for service resilience under disruptions.",
                                       "relation": "complementary", "citations": [5, 6]}}])
            else:
                self.repair_data = data
                out = {"syntheses": [{"section": 1, **self.repair}]}
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",
                                   message=SimpleNamespace(content=json.dumps(out)))])
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    def report(self, n=4, analysis=ANALYSIS):
        return write_long_report(question="Which timetable evidence speaks to long waits?", analysis=analysis,
                                 evidence=[source(i) for i in range(1, n+1)], system="Research", client=self, model="sample",
                                 budget=ModelTokenBudget(None), located_spans={}, retained={}, on_section=lambda *_: None,
                                 manifest=self.manifest, editor_context={},
                                 scope_contract={"tier": "deep_web", "target_fetched_pages": n, "max_per_domain": 5})


def test_large_editor_gets_grounded_analysis_and_never_loses_original_excerpts():
    client = Author()
    client.report(121)
    assert [row["citations"] for row in client.data.get("comparison_leads", [])] == [[1, 2]]
    assert FOCUS in client.data["comparison_leads"][0]["hypothesis"]
    assert len(client.data["notes"]) == 3
    assert all(note["quote"] in source(note["citation"]).content for note in client.data["notes"])


def test_listing_prompts_only_a_local_cross_check_bound_to_verified_originals():
    author = Author()
    report = author.report()
    claims = [c for c in extract_claims(report) if JUDGMENT in c["text"]]
    assert len(claims) == 1 and claims[0]["citation_ids"] == [1, 2]
    assert author.manifest["synthesis_requirements"] == [
        {"paragraph_id": claims[0]["paragraph_id"], "relation": "different_conditions", "citation_ids": [1, 2]}]
    assert author.calls == {"long_reading": 1, "long_editing": 1, "long_evidence_comparison": 1}
    assert {n["citation"] for n in author.repair_data["notes"]} == {1, 2}
    assert all(n["quote"] in source(n["citation"]).content for n in author.repair_data["notes"])


def test_editor_can_synthesize_in_one_pass():
    author = Author(initial=LINK)
    report = author.report()
    assert JUDGMENT in report
    assert author.calls == {"long_reading": 1, "long_editing": 1}


@pytest.mark.parametrize("invalid", [{"citations": [1, 3]}, {"citations": [2, 4]}, {"citations": [2, 2]},
                                     {"text": "Mean and tail are different. A new claim."}, {"citations": [1, 7]}])
def test_bad_editor_judgment_is_locally_replaced_without_rewriting_facts(invalid):
    author = Author(initial={**LINK, **invalid})
    report = author.report()
    assert JUDGMENT in report and author.calls["long_editing"] == 1
    assert author.calls["long_evidence_comparison"] == 1
    assert "A observed the midday mean." in report


def test_failed_local_comparison_never_releases_an_inventory_as_analysis():
    author = Author(repair={**LINK, "citations": [2, 4]})
    with pytest.raises(ReportContractError, match="synthesis"):
        author.report()


def test_duplicates_alone_do_not_force_a_spurious_independent_confirmation():
    author = Author(pair=(1, 3))
    report = author.report(3, analysis="Same paper [citation:1][citation:3]")
    assert not author.manifest.get("synthesis_requirements")
    assert JUDGMENT not in report and author.calls == {"long_reading": 1, "long_editing": 1}


def test_same_comparison_repeated_in_several_sections_does_not_trigger_redundant_rewrite():
    author = Author(initial=LINK)
    author.another_topic = True
    report = author.report()
    assert report.count(JUDGMENT) == 1
    assert author.calls == {"long_reading": 1, "long_editing": 1}


def test_author_cannot_swap_background_for_the_challenging_observation():
    weak = {"text": "Different operators may favor different schedules.", "relation": "complementary", "citations": [1, 5]}
    author = Author(initial=weak)
    author.other_roles = {5: "context"}
    report = author.report(5)
    assert JUDGMENT in report and weak["text"] not in report
    assert "Operators differ across routes." in report
    assert author.manifest["synthesis_requirements"][0]["citation_ids"] == [1, 2]


def test_a_secondary_comparison_cannot_hide_the_main_cross_section_decision():
    author = Author(initial=LINK)
    author.other_roles = {5: "support", 6: "limit"}
    author.split = True
    report = author.report(6, analysis=ANALYSIS + "\nDifferent operators [citation:5][citation:6]")
    assert JUDGMENT in report
    assert "Operator diversity" in report
    assert len(author.manifest["synthesis_requirements"]) == 2


def test_long_background_does_not_displace_the_final_decisive_contrast():
    author = Author()
    report = author.report(analysis=("Background on public transport. " * 312) + "\n\n" + ANALYSIS)
    assert JUDGMENT in report
    assert [row["citations"] for row in author.data["comparison_leads"]] == [[1, 2]]


def test_opposing_evidence_is_compared_even_if_the_analyst_only_listed_results():
    author = Author()
    report = author.report(analysis="A at midday [citation:1]\n\nEvening limits [citation:2]")
    assert JUDGMENT in report


def test_bibliographic_record_cannot_become_independent_measurement(monkeypatch):
    original = source

    def pages(n):
        page = original(n)
        if n == 2:
            page.acquisition["coverage_kind"] = "metadata_only"
        return page

    monkeypatch.setattr(sys.modules[__name__], "source", pages)
    author = Author(initial=LINK)
    assert JUDGMENT not in author.report()
    assert not author.manifest.get("synthesis_requirements")
