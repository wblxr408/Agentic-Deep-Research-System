"""Duplicate prose must never cause another paid whole-report request."""
import json
from types import SimpleNamespace as NS

import pytest

from app.agents.report import ReportContractError
from app.claim_verification import extract_claims
from app.graph.state import Evidence
from app.llm_budget import BudgetedClient, ModelTokenBudget, TokenBudgetExceeded
from app.long_report import write_long_report


def para(text, *ids):
    return {"text": text, "citations": list(ids)}


LEAD = para("The probe recorded a delay.", 1)
OTHER = para("The third trial measured throughput.", 3)
SAME = para("The probe recorded a delay.", 2)


class Trials:
    def __init__(self, *sections, edit=None, counter=False, size=4):
        self.sections = sections
        self.counter = counter
        self.size = size
        self.edit = edit
        self.payloads = []
        self.manifest = {}
        self.budget = ModelTokenBudget(None)

    def create(self, **request):
        data = json.loads(request["messages"][-1]["content"].splitlines()[1])
        finish = "stop"
        if "sources" in data:
            result = {"notes": [
                {"citation": source["citation_id"], "quote": 1, "finding": "Analyst opinion",
                 "condition": "lab", "role": "counter" if self.counter and source["citation_id"] == 2
                 else "excluded" if source["citation_id"] > 177 else "support"}
                for source in data["sources"]]}
        elif "allowed_citations" in data:
            self.payloads.append(data)
            assert len(self.payloads) == 1, "editor rewrote a whole report for a local duplicate"
            result = {"title": "Experimental measurements", "lead": LEAD, "sections": [
                {"heading": f"Setting {i}", "paragraphs": paragraphs}
                for i, paragraphs in enumerate(self.sections)]}
        elif "candidates" in data:
            result = {"additions": [], "skipped": [n["citation"] for n in data["candidates"]]}
        elif "targets" in data:
            self.payloads.append(data)
            result = self.edit(data)
            if result == "truncated":
                finish, result = "length", {}
        else:
            assert self.counter and [n["citation"] for n in data["notes"]] == [2]
            result = {"paragraphs": [SAME]}
        return NS(choices=[NS(message=NS(content=json.dumps(result)), finish_reason=finish)],
                  usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150})

    def write(self):
        originals = [
            Evidence(evidence_id=f"lab-{i}", source_url=f"https://lab{i % 87}.org/study/{i}",
                     source_title=f"Lab {i}", collected_by="browser",
                     content=f"Lab {i} measured throughput and recorded a delay at peak load. " * 10,
                     acquisition={"coverage": "full_text"})
            for i in range(1, self.size + 1)
        ]
        raw = NS(chat=NS(completions=NS(create=self.create)), route_info={
            "route_id": "test", "provider": "agnes", "model": "agnes-3.0-pro",
            "context_tokens": 1000000, "data_class": "internal"})
        text = write_long_report(
            question="Compare performance under load.", analysis="Private unrelated analysis.", evidence=originals,
            system="", client=BudgetedClient(raw, self.budget, "report"), model="agnes-3.0-pro",
            budget=self.budget, located_spans={}, retained={}, on_section=lambda *_: None,
            manifest=self.manifest, editor_context={}, scope_contract={"tier": "deep_web", "target_fetched_pages": 240})
        return text, extract_claims(text)

    def operations(self):
        return [call["operation"] for call in self.budget.usage()["model_requests"]]


def test_canonical_duplicates_keep_one_copy_and_a_nonempty_section_without_rebilling():
    first = para("The probe ran\nat peak load [2].", 2)
    copy = para("The probe ran at peak load [citation:2].", 2)
    trials = Trials([first, OTHER, LEAD], [copy])
    text, claims = trials.write()
    assert [c["citation_ids"] for c in claims] == [[1], [3], [2]]
    assert "## Setting 1" in text and text.count("The probe ran") == 1
    assert trials.operations() == ["long_reading", "long_editing"]
    assert trials.manifest["paragraph_repair"]["removed"] == 2


@pytest.mark.parametrize("empty", [True, False])
def test_only_the_duplicate_with_its_own_quote_is_rewritten(empty):
    def change(data):
        assert set(data) == {"question", "review_window", "targets", "notes"}
        assert [n["citation"] for n in data["notes"]] == [2]
        assert "Lab 2" in data["notes"][0]["quote"] and "finding" not in data["notes"][0]
        assert "Lab 3" not in json.dumps(data)
        return {"edits": [{"id": data["targets"][0]["id"], "text": "Lab 2 recorded a delay at peak load."}]}

    trials = Trials([OTHER], [SAME] if empty else [SAME, para("Other observations.", 4)],
                    edit=change, counter=True, size=240)
    _, claims = trials.write()
    assert [c["citation_ids"] for c in claims][:3] == [[1], [3], [2]]
    assert claims[2]["text"].startswith("Lab 2 recorded")
    assert trials.operations() == ["long_reading"] * 30 + [
        "long_editing", "long_paragraph_repair", "long_evidence_comparison"]
    assert trials.budget.spent == 33 * 150
    assert trials.manifest["completed_batches"] == 30
    assert trials.manifest["paragraph_repair"]["rewritten"] == 1


def test_preserve_the_only_explanation_even_when_identical_to_lead():
    trials = Trials([LEAD], edit=lambda data: {"edits": [
        {"id": data["targets"][0]["id"], "text": "Lab 1 recorded the delay at peak load."}]})
    _, claims = trials.write()
    assert [c["citation_ids"] for c in claims] == [[1], [1]]
    assert claims[-1]["text"].startswith("Lab 1 recorded")


def test_automatic_counterexample_gets_local_repair_before_final_assembly():
    trials = Trials([OTHER], counter=True, edit=lambda data: {"edits": [
        {"id": data["targets"][0]["id"], "text": "Lab 2 reported delay under load."}]})
    _, claims = trials.write()
    assert [c["citation_ids"] for c in claims] == [[1], [3], [2]]
    assert trials.operations()[-2:] == ["long_counter_reading", "long_paragraph_repair"]


def test_shrink_to_only_unresolved_items_without_replaying_a_valid_edit():
    def change(data):
        target = data["targets"][0]
        n, = target["citations"]
        return {"edits": [{"id": target["id"], "text": f"Lab {n} recorded a delay under load."}]}

    trials = Trials([SAME, para(LEAD["text"], 3)], edit=change)
    _, claims = trials.write()
    assert [len(data["targets"]) for data in trials.payloads[1:]] == [2, 1]
    assert [n["citation"] for n in trials.payloads[-1]["notes"]] == [3]
    assert [c["citation_ids"] for c in claims] == [[1], [2], [3]]


@pytest.mark.parametrize("response", [
    {}, {"edits": []}, {"edits": [{"id": 99, "text": "Other paragraph."}]},
    {"edits": [{"id": 1, "text": "Invented.", "citations": [3]}]},
    {"edits": [{"id": 1, "text": "Changed [citation:3]."}]},
    {"edits": [{"id": 1, "text": "## Unsafe heading"}]},
    {"edits": [{"id": 1, "text": LEAD["text"]}]},
    {"edits": [{"id": 1, "text": "New."}, {"id": 1, "text": "Another."}]},
])
def test_bad_patch_cannot_change_sources_or_rewrite_the_whole_report(response):
    trials = Trials([SAME], edit=lambda _: response)
    with pytest.raises(ReportContractError):
        trials.write()
    assert trials.operations() == ["long_reading", "long_editing", "long_paragraph_repair"]
    assert not trials.manifest.get("editor_identity")


def test_provider_truncation_keeps_its_budget_stop_and_never_replays_the_editor():
    trials = Trials([SAME], edit=lambda _: "truncated")
    with pytest.raises(TokenBudgetExceeded) as error:
        trials.write()
    assert error.value.reason == "model_output_limit"
    assert trials.operations().count("long_editing") == 1
    assert "long_editing_repair" not in trials.operations()


@pytest.mark.parametrize("text", [
    "Trials [3] and [2] measured a delay.",
    "Trial [2] measured a delay.\nTrial [3] disagreed.",
])
def test_inline_repair_must_preserve_order_and_one_paragraph(text):
    repeated = para("The paired trials [2] and [3] disagreed.", 2, 3)
    trials = Trials([repeated], [repeated], edit=lambda _: {"edits": [{"id": 1, "text": text}]})
    with pytest.raises(ReportContractError):
        trials.write()
    assert trials.manifest["editor_error"] == "long_report_duplicate_repair_invalid"
    assert trials.operations()[-1] == "long_paragraph_repair"
