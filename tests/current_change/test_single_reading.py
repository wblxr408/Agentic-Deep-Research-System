"""One-source recovery must still bind every note to an authorized passage."""
from types import SimpleNamespace as NS

import pytest

from app.agents.report import ReportContractError
from test_wide_report_recovery import Reader, articles, payload, reply


class ManyFindings(Reader):
    def __init__(self, decision):
        super().__init__()
        self.decision = decision

    def with_operation(self, operation, **kwargs):
        if not operation.startswith("long_reading"):
            return super().with_operation(operation, **kwargs)

        def generate(**request):
            sources = payload(request["messages"])["sources"]
            ids = [s["citation_id"] for s in sources]
            self.reads.append(ids)
            record = dict(citation=2, quote=1, finding="Measured switch latency", condition="test links", role="support")
            if len(self.reads) < 3:
                return reply({"notes": [dict(record, citation=n) for n in ids
                                        for _ in range(8 if n == 2 else 1)]})
            return reply(self.decision(record))

        return NS(chat=NS(completions=NS(create=generate)))


def test_many_observations_are_reread_as_a_single_bound_finding():
    pages = articles(4)
    reader = ManyFindings(lambda note: note)
    reader.write(pages)
    assert reader.reads == [[1, 2, 3, 4], [2], [2]]
    assert sorted(n["citation"] for n in reader.notes) == [1, 2, 3, 4]
    assert all(n["quote"] in pages[n["citation"] - 1].content for n in reader.notes)
    reader.write(pages)
    assert len(reader.reads) == 3


@pytest.mark.parametrize("invalid", [
    lambda n: dict(n, citation=3),
    lambda n: dict(n, quote=999),
    lambda n: dict(n, quote="an unsupported sentence"),
    lambda n: {"notes": [n, dict(n, citation=90)]},
    lambda n: {"notes": [n] * 8},
])
def test_bad_isolated_reply_cannot_replace_a_source(invalid):
    reader = ManyFindings(invalid)
    with pytest.raises(ReportContractError):
        reader.write(articles(4))
    assert not reader.saved and not reader.notes


def test_quote_id_is_never_an_unverified_literal_even_if_a_number_occurs_in_the_text():
    reader = ManyFindings(lambda note: {"notes": [
        {**{k: v for k, v in note.items() if k != "quote"}, "quote_id": "-1"}]})
    pages = articles(4)
    pages[1].content = "Measured -1 ms. " + pages[1].content
    with pytest.raises(ReportContractError):
        reader.write(pages)
    assert not reader.saved


def test_foreign_identifier_requires_a_clean_reply_before_saving():
    class Extra(Reader):
        def with_operation(self, operation, **kwargs):
            if not operation.startswith("long_reading"):
                return super().with_operation(operation, **kwargs)

            def generate(**request):
                ids = [s["citation_id"] for s in payload(request["messages"])["sources"]]
                self.reads.append(ids)
                if len(self.reads) == 1:
                    ids = ids + [98]
                return reply({"notes": [dict(citation=n, quote=1, finding="first" if len(self.reads) == 1 else "clean",
                                              condition="test links", role="support") for n in ids]})

            return NS(chat=NS(completions=NS(create=generate)))

    reader = Extra()
    reader.write(articles(4))
    assert reader.reads == [[1, 2, 3, 4]] * 2
    assert all(n["finding"] == "clean" for n in reader.notes)


def test_editor_can_choose_equally_supported_work_from_distinct_sites_without_seeing_urls():
    from test_wide_report_recovery import QUESTION, write_long_report, ModelTokenBudget

    class EvidenceReader(Reader):
        def with_operation(self, operation, **kwargs):
            if operation.startswith("long_reading"):
                return super().with_operation(operation, **kwargs)

            def choose(**request):
                bundle = payload(request["messages"])
                self.notes = bundle["notes"]
                groups = bundle.get("site_groups", [])
                assert sorted(num for group in groups for num in group) == sorted(bundle["allowed_citations"])
                assert not any(isinstance(num, str) for group in groups for num in group)
                candidates = [1, 2, 3]
                used = next(group for group in groups if 1 in group)
                second = next(n for n in candidates if n not in used)
                return reply({"title": "Observed latency",
                              "lead": {"text": "First link stable", "citations": [1]},
                              "sections": [{"heading": "Conditions", "paragraphs": [
                                  {"text": "Another measured link.", "citations": [second]}]}]})
            return NS(chat=NS(completions=NS(create=choose)))

    pages = articles(124)
    pages[0].source_url = "https://pub.university.ac.uk/article"
    pages[1].source_url = "https://dept.university.ac.uk/other"
    pages[2].source_url = "https://pub.other.ac.uk/article"
    reader = EvidenceReader()
    write_long_report(question=QUESTION, analysis="", evidence=pages, system="Analyze",
                      client=reader, model="sample", budget=ModelTokenBudget(None), located_spans={}, retained={},
                      on_section=reader.checkpoint, manifest=reader.manifest, editor_context={},
                      scope_contract={"tier": "deep_web", "target_fetched_pages": 240, "max_per_domain": 16})
    assert reader.manifest["cited_sources"] == [1, 3]
    assert {n["citation"] for n in reader.notes} == set(range(1, 125))
