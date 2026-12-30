"""A publisher's abstract and PDF cannot corroborate their own experiment."""
import pytest

from app.graph.state import Evidence
from app.report_synthesis import prepare_synthesis


TITLE = "Methods for Predicting Behavior of Elephant Flows in Data Center Networks"
ROOT = "https://infocommunications.hu"
PDF = ROOT + "/documents/169298/4620852/InfocomJ_2019_3_6_Alawadi.pdf"
LANDING = ROOT + "/hu/2019_3_6"
AUTHOR = "Aymen Hasan Alawadi, Maiass Zaher and Sándor Molnár"
BYLINE = AUTHOR + "\n" + TITLE + "\nSeveral Traffic Engineering techniques were assessed."
PDF_TEXT = "[Page 1]\nMethods for Predicting Behavior of Elephant Flows \nin Data Center Networks\nSEPTEMBER 2019"


def comparisons(*, url=LANDING, body=BYLINE, pdf_text=PDF_TEXT, pdf_url=PDF, page_title=None, reverse=False):
    evidence = [
        Evidence(evidence_id="pdf", source_title=TITLE, source_url=pdf_url, content=pdf_text, collected_by="browser"),
        Evidence(evidence_id="abstract", source_title=page_title or "2019_3_6 - Infocommunications - HTE site",
                 source_url=url, content=body, collected_by="browser"),
        Evidence(evidence_id="lab", source_title="A separate traffic experiment", source_url="https://lab.org/results",
                 content="A hardware test under comparable load.", collected_by="browser"),
    ]
    records = [{"citation": n, "role": "support", "quote": source.content[-31:]}
               for n, source in enumerate(evidence, 1)]
    payload = {"notes": list(reversed(records)) if reverse else records}
    prepare_synthesis(payload, evidence, {}, "Two replications [citation:1][citation:2]\n"
                                          "Simulation and hardware [citation:2][citation:3]")
    return payload


@pytest.mark.parametrize("reverse", [False, True])
def test_article_record_cannot_be_used_as_an_independent_confirmation(reverse):
    payload = comparisons(reverse=reverse)
    assert [row["citations"] for row in payload["comparison_leads"]] == [[2, 3]]
    assert payload["same_work"] == [[1, 2]]


@pytest.mark.parametrize("changed", [
    {"url": "https://unrelated.org/hu/2019_3_6"},
    {"url": ROOT + "/hu/2019_3_7", "page_title": "2019_3_7 - Infocommunications"},
    {"url": ROOT + "/contents/2019_3_6"},
    {"body": "References\n" + BYLINE},
    {"body": "Other paper and commentary\n" * 1000 + BYLINE},
    {"body": BYLINE.replace("Alawadi", "Wilson")},
    {"body": BYLINE.replace("Data Center Networks", "Data Center Networks under overload")},
    {"page_title": "2019_3_6 - Table of Contents"},
    {"pdf_text": "[Page 1]\nCollected abstracts\n" + PDF_TEXT},
    {"pdf_url": ROOT + "/pdf/2019_3_6.pdf"},
])
def test_related_mentions_and_issue_indexes_are_not_paper_mirrors(changed):
    payload = comparisons(**changed)
    assert "same_work" not in payload
    assert [row["citations"] for row in payload["comparison_leads"]] == [[1, 2], [2, 3]]
