"""Inspect the actual editorial request: no index dates or secondary guesses as measurement data."""
from copy import deepcopy
import json
import pytest

from app.long_report import _editor_messages
from app.llm_budget import ModelTokenBudget


@pytest.mark.parametrize("scope", ["before", "overlap", "after", "unknown"])
def test_wide_editor_retains_exact_anchors_and_separates_retrieval_hints(scope):
    notes = [{"citation": n, "role": "counter" if n==1 else "support", "quote": f"Run {n}: up to 12% over B.",
              "finding": "Observed a steady gain of 22%.", "condition": "Commercial deployment in 2013.",
              "source_title": "Lab benchmark", "date_hint": {"kind": "index", "value": "2025-02", "scope": scope},
              "arxiv_identifier_month": "2024-11"} for n in range(1, 127)]
    notes[2]["source_kind"] = "industry_reporting"
    query = {"question":"Contrast laboratory data with deployment in 2024–2025",
             "analysis":"The system has already proved an unconditional 22% gain.",
             "notes":notes,"required_counter_citations":[1],"site_groups":[[i]for i in range(1,127)]}
    original = deepcopy(query)
    manifest = {"total_sources": 126}
    msg = _editor_messages("Editorial task",query,None,ModelTokenBudget(None),manifest)
    data = json.loads(msg[-1]["content"].splitlines()[1])
    assert data["question"] == query["question"] and query == original
    assert data["site_groups"] == query["site_groups"] and data["required_counter_citations"] == [1]
    assert [(x["citation"],x["quote"],x["role"])for x in data["notes"]] == [
        (x["citation"],x["quote"],x["role"])for x in notes]
    assert data["notes"][2]["source_kind"] == "industry_reporting"
    assert "analysis" not in data
    for x in data["notes"]:
        assert x["date_hint"] == {"scope":scope}
        assert "arxiv_identifier_month" not in x and "finding" not in x and "condition" not in x
