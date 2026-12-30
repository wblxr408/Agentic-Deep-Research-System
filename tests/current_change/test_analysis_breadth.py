"""A single section can answer more than one independently evidenced question."""
import json
from types import SimpleNamespace

import pytest

from app.agents.report import ReportContractError
from app.agents.analyst import _checked_synthesis
from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.long_report import write_long_report


PAIRS = [
    ("Journey duration", "The coastal route is better for rush-hour arrivals because the ridge study covers only midday.", [1, 2]),
    ("Wheelchair access", "For a wheelchair user the step-free link is more relevant than seated journey time.", [3, 4]),
    ("Weather disruption", "During storms the ridge route is the safer fallback given the coastal closure observations.", [1, 2]),
]


def analysis(items):
    return _checked_synthesis(json.dumps({"items": [
        {"question": topic, "text": claim, "citation_ids": ids} for topic, claim, ids in items
    ]}), set(range(1, 41)))


def test_distinct_decisions_are_visible_before_writing_even_when_the_papers_overlap():
    draft = analysis(PAIRS)
    assert all(topic in draft and text in draft for topic, text, _ in PAIRS)
    assert [row["citation_ids"] for row in extract_claims(draft)] == [pair[2] for pair in PAIRS]


class Reader:
    def __init__(self, items, initial, papers=4):
        self.items = items
        self.initial = initial
        self.papers = papers
        self.manifest, self.repairs, self.editors = {}, [], []
        self.retained, self.saved = {}, {}
        self.reject = lambda tasks: False
        self.mixed = False

    def with_operation(self, operation, **kwargs):
        def create(**request):
            data = json.loads(next(s for s in request["messages"][1]["content"].splitlines() if s.startswith("{")))
            if operation == "long_reading":
                result = {"notes": [{"citation": s["citation_id"], "finding": "Route observations",
                                     "condition": "City network",
                                     "role": "limit" if self.mixed and s["citation_id"] == 8 else "support", "quote": 1}
                                    for s in data["sources"]]}
            elif operation == "long_editing":
                self.editors.append(data)
                result = {"title": "Transport", "lead": {"text": "Service varies.", "citations": [1]}, "sections": [
                    {"heading": "Who can use these routes?", "paragraphs": [
                        {"text": f"Observation about route {n}.", "citations": [n]} for n in range(1, self.papers + 1)],
                     "synthesis": self.initial}]}
            elif operation == "long_argument_review":
                result = {"duplicates": []}
            else:
                self.repairs.append(data)
                if self.mixed:
                    task, = data["sections"]
                    ids = task.get("citations") or [task["challenge"][0], task["support"][0]]
                    row = dict(section=task["section"], target=task["target"], citations=ids,
                               relation="different_conditions", text="Prefer peak estimates over uncongested tests.")
                    return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
                        content=json.dumps({"syntheses": [row]})))])
                result = {"syntheses": [
                    {"section": row["section"], **({"target": row["target"]} if "target" in row else {}),
                     "relation": "complementary", "text": text, "citations": ids}
                    for row in data["sections"] for topic, text, ids in self.items
                    if set(row["citations"]) == set(ids)
                    and (row.get("question") == topic or row.get("hypothesis") == text
                         or not (row.get("question") or row.get("hypothesis")))]}
                if self.reject(data["sections"]):
                    result = {"syntheses": [{**row, "citations": [1, 99]} for row in result["syntheses"]]}
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)), finish_reason="stop")])
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    def write(self):
        evidence = [Evidence(evidence_id=f"item-{n}", collected_by="browser",
                             source_title=f"Route survey {n}", source_url=f"https://lab{n}.org/survey",
                             acquisition={"coverage": "full_text"},
                             content=(f"Test {n} of coastal or ridge access, journey time and closures. " * 11))
                    for n in range(1, self.papers + 1)]
        def save(raw, key, context):
            self.saved[key] = {"model": "sample", "raw_model_response": raw, "report_context": context}

        return write_long_report(question="Compare commute options.", analysis=analysis(self.items), evidence=evidence,
                                 system="Write grounded research", client=self, model="sample", budget=ModelTokenBudget(None),
                                 located_spans={}, retained=self.retained, on_section=save, manifest=self.manifest,
                                 editor_context={}, scope_contract={"tier": "deep_web", "target_fetched_pages": self.papers})


def synthesis(pair):
    return {"text": pair[1], "citations": pair[2], "relation": "different_conditions"}


def test_many_possible_controls_do_not_become_mandatory_references_for_one_claim():
    reader = Reader([("Walking", "Walkers were studied.", [1])], None, papers=8)
    reader.mixed = True
    report = reader.write()
    assert "Prefer peak estimates over uncongested tests." in report
    bound, = reader.manifest["synthesis_requirements"]
    assert set(bound["citation_ids"]) == {1, 8}
    assert len(reader.repairs[0]["notes"]) == 8


def test_interruption_after_partial_success_resumes_only_unfinished_comparisons():
    reader = Reader(PAIRS[:2], None)
    def partial(tasks):
        if len(tasks) == 1:
            return tasks[0]["citations"] == [3,4]
        return True
    reader.reject = partial
    with pytest.raises(ReportContractError):
        reader.write()
    reader.retained = {k: dict(v, validated_root_input=True) for k, v in reader.saved.items()}
    reader.reject = lambda tasks: False
    reader.repairs.clear()
    report = reader.write()
    assert [task["citations"] for call in reader.repairs for task in call["sections"]] == [[3,4]]
    assert all(report.count(text) == 1 for _, text, _ in PAIRS[:2])
    assert len(reader.manifest["synthesis_requirements"]) == 2


def test_no_progress_on_group_rechecks_each_decision_with_only_its_own_sources():
    reader = Reader(PAIRS[:2], None)
    reader.reject = lambda tasks: len(tasks) > 1
    report = reader.write()
    assert [set(n["citation"] for n in call["notes"]) for call in reader.repairs] == [{1,2,3,4}, {1,2}, {3,4}]
    assert all(report.count(item[1]) == 1 for item in PAIRS[:2])
    assert len(reader.editors) == 1 and "[citation:99]" not in report


def test_unresolved_comparison_blocks_output_but_keeps_the_validated_draft():
    reader = Reader(PAIRS[:2], None)
    reader.reject = lambda tasks: True
    with pytest.raises(ReportContractError, match="long_report_synthesis_incomplete"):
        reader.write()
    reader.retained = {key: dict(value, validated_root_input=True) for key, value in reader.saved.items()}
    reader.reject = lambda tasks: False
    report = reader.write()
    assert len(reader.editors) == 1
    assert all(report.count(item[1]) == 1 for item in PAIRS[:2])
    reader.items = [("Transfers", "A line change limits the available choices.", [1, 2])]
    updated = reader.write()
    assert len(reader.editors) == 2 and reader.items[0][1] in updated


def test_one_report_section_keeps_distinct_issues_and_each_has_an_audited_line():
    reader = Reader(PAIRS, [synthesis(item) for item in PAIRS])
    report = reader.write()
    assert all(report.count(text) == 1 for _, text, _ in PAIRS)
    assertions = {claim["paragraph_id"]: claim for claim in extract_claims(report)}
    bindings = reader.manifest["synthesis_requirements"]
    assert [assertions[b["paragraph_id"]]["citation_ids"] for b in bindings] == [pair[2] for pair in PAIRS]
    assert not reader.repairs


def test_one_valid_comparison_cannot_hide_the_other_missing_decision():
    reader = Reader(PAIRS[:2], synthesis(PAIRS[0]))
    report = reader.write()
    assert PAIRS[1][1] in report and PAIRS[0][1] in report
    assert len(reader.editors) == len(reader.repairs) == 1
    assert {n["citation"] for n in reader.repairs[0]["notes"]} == {3, 4}


def test_shared_sources_only_repair_the_unanswered_first_question():
    first, second = PAIRS[0], PAIRS[2]
    reader = Reader([first, second], [{**synthesis(second), "lead_id": 2}], papers=2)
    report = reader.write()
    requested = [row["question"] for call in reader.repairs for row in call["sections"]]
    assert requested == [first[0]]
    bindings = reader.manifest["synthesis_requirements"]
    assert len(bindings) == 2
    claims = {claim["paragraph_id"]: claim for claim in extract_claims(report)}
    for _, text, ids in (first, second):
        assert report.count(text) == 1
        binding, = [b for b in bindings if text in claims[b["paragraph_id"]]["text"]]
        claim = claims[binding["paragraph_id"]]
        assert claim["citation_scope"] == "sentence"
        assert claim["citation_ids"] == binding["citation_ids"] == ids


def test_later_research_question_is_not_lost_to_the_first_twelve_comparisons():
    items = [("Travel time", f"Observed contrast for routes {n} and {n + 1}.", [n, n + 1]) for n in range(1, 25, 2)]
    items.append(("Weather disruption", "Ferries become unreliable in winter storms.", [25, 26]))
    reader = Reader(items, synthesis(items[0]), 26)
    report = reader.write()
    assert items[-1][1] in report
    assert items[-1][2] in [row["citations"] for row in reader.editors[0]["comparison_leads"]]
    assert len(reader.manifest["synthesis_requirements"]) == len(items)
