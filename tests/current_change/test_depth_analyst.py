"""Evidence for challenging a judgment survives the analyst-to-review handoff."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agents import analyst
from app.agents.reflection import ReflectionAgent
from app.graph.compiler import reflection_node
from app.graph.state import Evidence, VerificationResult


QUESTION = "Which switch treatment reduces latency on bursty links?"
OBSERVATIONS = [
    ("A reduces average latency during steady traffic.", "support"),
    ("B reports lower tail latency for the bursty traffic.", "support"),
    ("B increased tail latency when buffers were shared.", "counter"),
    ("The alternate test used only dedicated buffers.", "limit"),
    ("An unrelated traffic forecast for the next quarter.", "excluded"),
]


def analyze(monkeypatch, retry=False):
    pages = [
        Evidence(evidence_id=f"experiment-{n}", source_url=f"https://lab{n}.org/traffic",
                 content=sentence, source_title=f"Switch test {n}", collected_by="browser",
                 acquisition={"coverage": "full_text"})
        for n, (sentence, _) in enumerate(OBSERVATIONS, 1)
    ]
    requests = []

    def complete(*args, messages, **kwargs):
        data = json.loads(next(s for s in messages[1]["content"].splitlines() if s.startswith("{")))
        if "sources" in data:
            requests.extend(src["citation_id"] for src in data["sources"])
            result = {"notes": [
                {"citation": n, "quote": 1, "finding": OBSERVATIONS[n-1][0],
                 "condition": "lab equipment", "role": OBSERVATIONS[n-1][1]}
                for n in (src["citation_id"] for src in data["sources"])
            ]}
        else:
            requests.append("synthesize")
            result = {"items": [{
                "text": "Only B measures the requested tail,\nso its test is closer to the decision.",
                "citation_ids": [1, 5] if retry and requests.count("synthesize") == 1 else [1, 2, 2],
            }]}
        response = SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(result)), finish_reason="stop")], usage=None)
        return response, "local", False

    monkeypatch.setattr(analyst, "call_chat_with_fallback", complete)
    agent = analyst.AnalystAgent()
    agent._client = object()
    agent.routed_fallback = None
    analysis = agent.analyze(QUESTION, pages, scope_contract={"tier": "deep_web", "target_fetched_pages": 240})
    return {
        "user_query": QUESTION, "analysis": analysis, "analysis_workflow": agent.last_workflow,
        "organization_result": {"analyst_context": agent.last_context_manifest},
        "collected_evidence": [e.model_dump(mode="json") for e in pages],
        "budget_state": {"unlimited": True}, "session": {}, "agent_trace": [],
    }, requests


def review(monkeypatch, state):
    seen = []

    def reflect(self, *args, research_findings, **kwargs):
        seen.extend(research_findings["analyst_context"].get("competing_readings", ()))
        self.last_context_manifest = {"status": "response_error"}
        return VerificationResult(needs_revision=False)

    monkeypatch.setattr(ReflectionAgent, "reflect", reflect)
    delivered = asyncio.run(reflection_node(state))
    assert all("quote" not in item for item in
               delivered["organization_result"]["analyst_context"].get("competing_readings", ()))
    return seen


@pytest.mark.parametrize("retry", [False, True])
def test_review_can_challenge_a_synthesis_even_after_the_analyst_omitted_the_adverse_result(monkeypatch, retry):
    state, calls = analyze(monkeypatch, retry)
    assert review(monkeypatch, state) == [
        {"citation_id": n, "evidence_id": f"experiment-{n}", "role": OBSERVATIONS[n-1][1],
         "quote": OBSERVATIONS[n-1][0]} for n in (3, 4)]
    assert state["analysis"] == ("Only B measures the requested tail, so its test is closer to the decision. "
                                 "[citation:1][citation:2]")
    assert sorted(c for c in calls if isinstance(c, int)) == [1, 2, 3, 4, 5]
    assert calls[5:] == ["synthesize"] * (2 if retry else 1)


def test_changed_source_invalidates_only_its_own_counterevidence(monkeypatch):
    state, _ = analyze(monkeypatch)
    state["collected_evidence"][2]["content"] += " Retraction of these data."
    assert [r["citation_id"] for r in review(monkeypatch, state)] == [4]
