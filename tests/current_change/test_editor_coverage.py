"""Large-report editing receives a varied first pass over grounded readings."""
from types import SimpleNamespace as NS

import pytest

from test_wide_report_recovery import QUESTION, ModelTokenBudget, Reader, articles, payload, reply, write_long_report


class CoverageReader(Reader):
    def __init__(self, *, mixed=False):
        super().__init__()
        self.mixed = mixed

    def with_operation(self, operation, **kwargs):
        def generate(**request):
            bundle = payload(request["messages"])
            if operation.startswith("long_reading"):
                self.reads.append([s["citation_id"] for s in bundle["sources"]])
                notes = []
                for source in bundle["sources"]:
                    n = source["citation_id"]
                    # One publisher submits several findings for each experiment.
                    roles = ["support", "limit", "context"] if n <= 16 else ["support"]
                    if self.mixed:
                        if n == 17:
                            roles = ["counter"]
                        elif n == 33:
                            roles = ["excluded"]
                        elif n >= 113:
                            roles = ["context"]
                    notes.extend({"citation": n, "quote": 1, "finding": f"Link {n} latency",
                                  "condition": "measured links", "role": role} for role in roles)
                return reply({"notes": notes})
            assert operation.startswith("long_editing")
            self.edit = bundle
            # A reader considering just the first eight findings should see all eight sites.
            chosen = [row["citation"] for row in bundle["notes"][:8]] if not self.mixed else [17, 34]
            return reply({"title": "Measured links", "lead": {"text": "Link experiment", "citations": chosen[:1]},
                          "sections": [{"heading": "Comparison", "paragraphs": [
                              {"text": "The other measured links", "citations": chosen[1:]}]}]})

        return NS(chat=NS(completions=NS(create=generate)))

    def compose(self, pages, question=QUESTION):
        return write_long_report(
            question=question, analysis="", evidence=pages, system="Analyze", client=self, model="sample",
            budget=ModelTokenBudget(None), located_spans={}, retained=self.saved, on_section=self.checkpoint,
            manifest=self.manifest, editor_context={"review_window": {"start_date": "2024", "end_date": "2025"}},
            scope_contract={"tier": "deep_web", "target_fetched_pages": 128, "max_per_domain": 16},
        )


def labs():
    pages = articles(128)
    for index, page in enumerate(pages):
        page.source_url = f"https://dept{index}.lab{index // 16}.ac.uk/secret-path"
    return pages


@pytest.mark.parametrize("coverage", ["discovery_only", "snippet_only"])
def test_underfilled_corpus_does_not_assign_unread_leads_to_the_writer(coverage):
    from uuid import uuid4
    pages = labs() + articles(131)
    leads = {0, 72, *range(123, 259)}
    for page in pages:
        page.evidence_id = str(uuid4())
    for i in leads:
        pages[i].acquisition = {"format": "search_snippet", "coverage": coverage}
        pages[i].content = "An index heading with no original text."
    reader = CoverageReader()
    reader.compose(pages)
    expected = {i + 1 for i in range(len(pages)) if i not in leads}
    assert {n for batch in reader.reads for n in batch} == expected
    assert set(reader.edit["allowed_citations"]) == expected
    assert all(n in expected for n in reader.manifest["cited_sources"])
    assert reader.manifest["selected_sources"] == len(expected)
    assert set(reader.manifest["omitted_evidence_ids"]) == {pages[i].evidence_id for i in leads}


def test_failed_batch_preparation_keeps_already_dispatched_readings(monkeypatch):
    from app import long_report
    from app.llm_budget import TokenBudgetExceeded

    pack = long_report.evidence_context
    preparations = []

    def stop_third(*args, **kwargs):
        preparations.append(kwargs["allowed_ids"])
        if len(preparations) == 3:
            raise TokenBudgetExceeded("section_evidence_bundle_exceeds_context")
        return pack(*args, **kwargs)

    monkeypatch.setattr(long_report, "evidence_context", stop_third)
    reader = CoverageReader()
    pages = labs()[:32]
    with pytest.raises(TokenBudgetExceeded):
        reader.compose(pages)
    assert len(reader.saved) == len(reader.reads) == 2
    assert reader.manifest["completed_batches"] == 2
    reader.compose(pages)
    assert reader.manifest["reused_batches"] == 2
    assert sorted(n for batch in reader.reads for n in batch) == list(range(1, 33))


@pytest.mark.parametrize("question", [QUESTION, "测量链路上的交换机时延如何变化？"])
def test_editor_first_eight_findings_cover_eight_sites_and_keep_every_quote(question):
    pages = labs()
    reader = CoverageReader()
    text = reader.compose(pages, question)
    assert len({(n - 1) // 16 for n in reader.manifest["cited_sources"]}) == 8
    notes = reader.edit["notes"]
    assert len({(n["citation"] - 1) // 16 for n in notes[-8:]}) >= 4
    assert len(notes) == 160 and all(row["quote"] in pages[row["citation"] - 1].content for row in notes)
    assert {row["citation"] for row in notes} == set(range(1, 129))
    assert "secret-path" not in str(reader.edit)
    reader.reads.clear()
    assert reader.compose(pages, question) == text
    assert not reader.reads


def test_optional_comparisons_keep_dates_separate_and_never_force_citations():
    pages = labs()
    for n, page in enumerate(pages, 1):
        if n <= 16:
            page.acquisition["indexed_date"] = "2023"
        elif 33 <= n <= 48:
            page.acquisition["indexed_date"] = "2024" if n in (33, 34) else "2023"
        elif 49 <= n <= 64:
            page.acquisition["source_kind"] = "industry_reporting"
        elif 65 <= n <= 80:
            page.acquisition["indexed_date"] = "2026"
        elif 97 <= n <= 112:
            page.acquisition["source_kind"] = "community"
    reader = CoverageReader(mixed=True)
    reader.compose(pages)
    options = reader.edit.get("complementary_citations", {})
    assert options.get("overlap") == [34]
    assert len(options["before"]) == 1 and 1 <= options["before"][0] <= 16
    assert len(options["unknown"]) == 1 and 81 <= options["unknown"][0] <= 96
    assert reader.edit["required_counter_citations"] == [17]
    assert set(reader.edit["allowed_citations"]) == set(range(1, 129)) - {33}
    assert set(reader.manifest["cited_sources"]) == {17, 34}


@pytest.mark.parametrize("choice", ["grounded", "unknown", "same_site", "inline", "irrelevant", "outside",
                                    "bad_neighbor", "also_skipped", "repeat_draft", "truncated"])
def test_final_sections_can_gain_independent_evidence_only_from_the_reading_pool(choice):
    class Compare(CoverageReader):
        examined = None

        def with_operation(self, operation, **kwargs):
            if operation != "long_evidence_comparison":
                return super().with_operation(operation, **kwargs)

            def compare(**request):
                self.examined = payload(request["messages"])
                addition = {"section": 1, "text": "Lab A observed delay under shared load.",
                            "citations": [self.examined["candidates"][0]["citation"]]}
                if choice == "unknown":
                    addition["citations"] = [999]
                if choice == "same_site":
                    addition["citations"] = [1]
                if choice == "inline":
                    addition["text"] += " [citation:5]"
                if choice == "outside":
                    addition["section"] = 2
                if choice == "truncated":
                    result = reply({"additions": [addition]})
                    result.choices[0].finish_reason = "length"
                    return result
                if choice == "repeat_draft":
                    # A model that repeats a visible first-draft source must
                    # not be able to crowd out a fresh independent account.
                    anchors = self.examined["sections"][0].get("anchors", [])
                    if anchors:
                        addition["citations"] = [anchors[0]["citation"]]
                if choice == "bad_neighbor":
                    return reply({"additions": [{"section": 2, "text": "No reference"}, addition]})
                if choice == "also_skipped":
                    return reply({"additions": [addition], "skipped": addition["citations"]})
                return reply({"additions": [] if choice == "irrelevant" else [addition]})
            return NS(chat=NS(completions=NS(create=compare)))

    pages = articles(128)
    for i, page in enumerate(pages):
        page.source_url = f"https://dept.lab{i // 2}.org/record/{i}"
        if i >= 100:
            page.acquisition["source_kind"] = "community"
    reader = Compare()
    text = reader.compose(pages)
    assert reader.examined
    options = reader.examined["candidates"]
    assert 1 <= len(options) <= 36
    assert all(x["citation"] <= 100 and x["quote"] in pages[x["citation"] - 1].content for x in options)
    first = {row["citation"] for row in reader.edit["notes"][:8]}
    assert len({(n - 1) // 2 for n in first | {x["citation"] for x in options}}) == len(first) + len(options)
    accept = choice in {"grounded", "bad_neighbor", "repeat_draft"}
    expected = first | ({options[0]["citation"]} if accept else set())
    assert set(reader.manifest["cited_sources"]) == expected
    assert ("Lab A observed" in text) == accept


def test_background_evidence_gets_a_separate_decision_without_becoming_deployment_proof():
    class Historical(CoverageReader):
        def with_operation(self, operation, **kwargs):
            if operation != "long_evidence_comparison":
                return super().with_operation(operation, **kwargs)

            def compare(**request):
                entries = payload(request["messages"])["candidates"]
                historical = [item for item in entries if item["role"] == "context"]
                assert historical and all(item["date_hint"]["scope"] == "before" for item in historical)
                number = historical[0]["citation"]
                return reply({"additions": [{"section": 1, "text": "An earlier baseline measured delay.",
                                              "citations": [number]}],
                              "skipped": [x["citation"] for x in entries if x["citation"] != number]})
            return NS(chat=NS(completions=NS(create=compare)))

    pages = labs()
    for i in range(112, 128):
        pages[i].source_url = f"https://institution{i}.org/testing"
        pages[i].acquisition["indexed_date"] = "2019"
    reader = Historical(mixed=True)
    text = reader.compose(pages)
    assert "An earlier baseline" in text
    assert len([x for x in reader.manifest["cited_sources"] if x > 112]) == 1


def test_a_single_chapter_cannot_be_flooded_by_background_additions():
    class Overeager(CoverageReader):
        def with_operation(self, operation, **kwargs):
            if operation != "long_evidence_comparison":
                return super().with_operation(operation, **kwargs)

            def compare(**request):
                opts = payload(request["messages"])["candidates"]
                assert len(opts) > 10
                return reply({"additions": [
                    {"section": 1, "text": f"Measurement by lab {i}.", "citations": [row["citation"]]}
                    for i, row in enumerate(opts)]})
            return NS(chat=NS(completions=NS(create=compare)))

    pages = articles(128)
    for i, page in enumerate(pages):
        page.source_url = f"https://lab{i}.org/record"
    reader = Overeager()
    text = reader.compose(pages)
    assert text.count("Measurement by lab") == 3
    assert len(reader.manifest["cited_sources"]) == 11
