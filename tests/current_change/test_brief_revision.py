"""Exercise the contest CLI's collection and two full audits without a model or web service."""
import json
from types import SimpleNamespace as NS

import pytest

from app import claim_verification as checks
from app import openminion_research as cli


@pytest.fixture
def contest(monkeypatch):
    import openminion

    original = "实验在室内测量了数据传输。"
    correction = "实验仅在室内的短链路上测量数据传输。"
    supported = "在该负载下，可以采用较短的数据包。"
    stronger = "在所有负载下，必须采用较短的数据包。"
    url = "https://www.usenix.org/presentation/measurement"
    guessed = "https://www.usenix.org/guessed-name.pdf"
    pages, packets, reviews = [], [], []

    def read(target, **kwargs):
        pages.append(target)
        return NS(url=target, status=200, headers={"content-type": "text/html"},
                  body=f"<main>{correction} {supported}</main>".encode())

    class Agent:
        def __init__(self, **kwargs):
            self.tools = kwargs["tools"]
            self.schema = kwargs.get("output_type")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def run(self, message, **kwargs):
            if self.tools:
                search, fetch = self.tools
                packets.extend([json.loads(search("wireless")), json.loads(fetch(url)),
                                json.loads(fetch(guessed))])
                return NS(text="draft", run_state="finished", run_id="demo", stats={})
            if self.schema is cli._ResearchBrief:
                findings = [dict(organization="Lab", work="Measurements", facet=facet,
                                 statement=statement, citation_ids=[1])
                            for facet, statement in zip(("affiliation", "problem", "method", "result", "result"),
                                ("论文列出的作者隶属于这家实验室。", "研究探讨数据传输存在的性能问题。",
                                 "作者按照固定测量流程记录吞吐量。",
                                 correction if reviews else original, stronger if reviews else supported))]
                output = self.schema(findings=findings, questions=["是否适用于室外条件？"])
            else:
                output = self.schema(corrections=[
                    dict(finding_number=4, statement=correction, citation_ids=[1]),
                    dict(finding_number=5, statement=stronger, citation_ids=[1]),
                ])
            return NS(output=output, run_id="demo", stats={})

    def audit(body, *args, **kwargs):
        rows = checks.extract_claims(body)
        reviews.append(body)
        for row in rows:
            failed = original in row["text"] or stronger in row["text"]
            row.update(status="unverifiable" if failed else "supported", reason="conditions", excerpts=[])
        count = sum(row["status"] == "supported" for row in rows)
        return {"claims": rows, "supported_claims": count, "needs_review": count != len(rows)}

    monkeypatch.setattr(openminion, "Agent", Agent)
    monkeypatch.setattr(openminion, "tool", lambda **kwargs: lambda fn: fn)
    monkeypatch.setattr(openminion.APIRuntime, "from_manager", lambda *a, **kw: NS(close=lambda: None))
    monkeypatch.setattr(checks, "audit_report", audit)
    monkeypatch.setattr(checks, "audit_markdown", lambda audit: "")
    request = cli.OrganizationResearchRequest(
        organizations=[{"name": "Lab", "type": "laboratory"}], topic="wireless measurement",
        start_year=2024, end_year=2025, max_tool_calls=3,
    )
    result = cli.run_research(
        request, model_config={"provider": "openai", "model": "fixture", "api_key": "fixture"},
        search=lambda *a, **kw: [NS(url=url, title="Measurement", snippet="Lab")], reader=NS(read=read))
    assert not result["errors"], result.get("error_locations")
    return NS(**locals())


def test_final_audit_preserves_the_supported_claim_even_when_revision_changes_it(contest):
    assert len(contest.reviews) == 2
    assert contest.correction in contest.reviews[1]
    assert contest.supported in contest.reviews[1] and contest.stronger not in contest.reviews[1]
    assert contest.result["audit"]["supported_claims"] == 5


def test_guessed_pdf_is_not_fetched_and_collector_can_see_remaining_calls(contest):
    assert contest.pages == [contest.url]
    assert [p["remaining_tool_calls"] for p in contest.packets] == [2, 1, 0]
    assert contest.packets[-1]["error"] == "undiscovered_pdf"
