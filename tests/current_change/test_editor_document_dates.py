"""Retained publication headers must be visible to the editor and verifiable in the original."""
import json

import pytest

from app import long_report
from app.agents.report import ReportAgent
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.research_delivery import review_date_hint, source_date_marker

WINDOW = {"start_date": "2024-01-01", "end_date": "2025-12-31"}
ARTICLE = "May 5, 2026\nEngineering\nEvaluation of network equipment\n"
DRAFT = ("Internet-Draft\nEquipment profiles\nJune 2026\nAuthors\nExpires 17 December 2026\n"
         "[Page]\nWorkgroup:\nexample\nInternet-Draft:\ndraft-study-00\nPublished:\n15 June 2026\n"
         "Intended Status:\nStandards Track\nExpires:\n17 December 2026\nAbstract\n")


def document(i, head, **meta):
    return Evidence(evidence_id=f"source-{i}", source_url=f"https://site{i}.org/paper",
                    source_title=f"Equipment evaluation {i}", collected_by="browser",
                    content=head + f"Experiment {i} compared two network devices under load. " * 20,
                    acquisition={"coverage": "full_text", **meta})


@pytest.mark.parametrize("head,kind,day", [
    (ARTICLE, None, "2026-05-05"),
    (DRAFT, "internet_draft", "2026-06-15"),
])
def test_publication_after_review_window_overrides_earlier_index_without_changing_old_binding(head, kind, day):
    page = document(1, head, source_kind=kind, indexed_date="2024")
    agent = ReportAgent.__new__(ReportAgent)
    old, = agent._build_citations([page], date_policy="publication-v1")
    assert old.locator["date_marker"] == {"basis": "index", "value": "2024"}
    current, = agent._build_citations([page])
    assert review_date_hint(current.locator["date_marker"], WINDOW) == {
        "basis": "publication", "scope": "after", "value": day,
    }


@pytest.mark.parametrize("head", [
    "Expires:\n15 June 2026\n",
    "Technical notes\nReferences\n[1] Other author\nPublished:\n15 June 2026\n",
    "A report about another paper published on May 5, 2026.\n",
    "Document body.\n© Example Corp.\nPublished:\n15 June 2026\n",
    "Internet-Draft\nAbstract\nA reference to another document.\nPublished:\n15 June 2026\n",
    "Internet-Draft\nPublished:\n31 June 2026\nExpires:\n30 July 2026\n",
    "May 5, 2026 is the expiration date of my access.\n",
    "February 30, 2026\n",
    "Title\nArticle content\nMay 5, 2026\n",
])
def test_expiry_body_reference_footer_and_invalid_dates_are_not_publication_evidence(head):
    page = document(1, head, source_kind="internet_draft" if head.startswith("Internet-Draft") else None)
    assert source_date_marker(page) is None


def test_complete_publication_field_below_the_document_title_can_end_a_retained_header():
    page = document(1, "")
    page.content = page.source_title + "\nPublished:\n15 June 2026"
    assert source_date_marker(page) == {"basis": "publication", "value": "2026-06-15"}


def test_saved_publication_policy_reconstructs_prior_dates_and_missing_markers_independently():
    pages = [document(1, ARTICLE), document(2, DRAFT, source_kind="internet_draft"),
             document(3, "Posted on April 16, 2025\n")]
    agent = ReportAgent.__new__(ReportAgent)
    old = agent._build_citations(pages, date_policy="publication-v1")
    assert [c.locator.get("date_marker") for c in old] == [
        None, None, {"basis": "publication", "value": "2025-04-16"},
    ]


def test_wide_editor_can_distinguish_retained_dates_from_index_only_hints(monkeypatch):
    pages = [document(1, ARTICLE), document(2, DRAFT, source_kind="internet_draft"),
             document(3, "Summary\n", indexed_date="2026")]
    pages.extend(document(i, "Evaluation\n") for i in range(4, 122))
    delivered = {}

    def respond(client, model, budget, messages, operation, *args, **kwargs):
        data = json.loads(messages[-1]["content"].splitlines()[1])
        if operation == "long_reading":
            return json.dumps({"notes": [
                {"citation": s["citation_id"], "quote": s["excerpts"][-1]["quote_id"],
                 "finding": "Device test", "condition": "under load", "role": "support"}
                for s in data["sources"]
            ]})
        delivered.update({n["citation"]: n for n in data["notes"]})
        return json.dumps({
            "title": "Device evidence", "lead": {"text": "The baseline used two devices.", "citations": [4]},
            "sections": [{"heading": "Later accounts", "paragraphs": [
                {"text": "Two later accounts describe experiments.", "citations": [1, 2]}
            ]}],
        })

    monkeypatch.setattr(long_report, "_response", respond)
    manifest = {}
    report = long_report.write_long_report(
        question="Compare the device tests.", analysis="", evidence=pages, system="", client=object(),
        model="sample", budget=ModelTokenBudget(1_000_000), located_spans={}, retained={},
        on_section=lambda *_: None, manifest=manifest, editor_context={"review_window": WINDOW},
        scope_contract={"tier": "deep_web", "target_fetched_pages": 121, "max_per_domain": 121,
                        "reading_budget_bytes": 540_000},
    )
    assert len(delivered) == 121 and "[citation:1][citation:2]" in report
    for i, value, literal in [(1, "2026-05-05", "May 5, 2026"), (2, "2026-06-15", "Published:\n15 June 2026")]:
        row = delivered[i]
        assert row["date_hint"] == {"basis": "publication", "scope": "after", "value": value}
        assert row["date_quote"] == literal and literal not in row["quote"]
        page = pages[i - 1]
        spans = manifest["review_spans"][page.evidence_id]
        assert any(page.content[start:end] == literal for _, start, end in spans)
        assert any(page.content[start:end] == row["quote"] for _, start, end in spans)
    assert delivered[3]["date_hint"] == {"scope": "after"}
    assert "date_quote" not in delivered[3]
