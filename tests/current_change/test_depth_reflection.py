"""New behavior for adverse experimental results omitted by wide synthesis."""

import json
from types import SimpleNamespace

from app.agents.reflection import ReflectionAgent, _wide_review_context
from app.graph.state import Evidence


def source(n, body, coverage="full_text"):
    return Evidence(evidence_id=f"experiment-{n}", source_title=f"Trial {n}", content=body,
                    collected_by="browser", source_url=f"https://lab{n}.example/results",
                    acquisition={"format": "wide_web_page", "coverage": coverage})


def reading(n, quote, role="counter"):
    return {"citation_id": n, "evidence_id": f"experiment-{n}", "role": role, "quote": quote,
            "condition": "This analyst label must not substitute for the original."}


def test_uncited_adverse_condition_reaches_gap_review_with_its_real_offsets():
    baseline = "Batching reduced average waiting time under steady load."
    counter = "Under sudden bursts, batching increased tail waiting time."
    limit = "The burst experiment used a smaller sample than the steady one."
    evidence = [source(1, baseline), source(2, "Results. " + counter + " End."),
                source(3, limit), source(4, "only an index entry", "discovery_only"),
                source(5, "Only a cached abstract", "snippet_only"),
                source(6, "An unrelated test."), source(7, "An excluded test."),
                source(8, "An obsolete test."), source(9, "A table of contents", "metadata_only")]
    readings = [reading(2, counter), reading(3, limit, "limit"), reading(2, counter),
                reading(4, evidence[3].content), reading(5, evidence[4].content),
                reading(6, "A result that is no longer in the original."), reading(7, evidence[6].content, "excluded"),
                dict(reading(8, evidence[7].content), evidence_id="experiment-other"),
                reading(9, evidence[8].content), reading(999, counter), {"citation_id": True}]
    received = []
    focus = "Find a matched trial of batching with steady and burst traffic reporting both mean and tail waits."

    def complete(*, messages, **kwargs):
        packet = messages[1]["content"].split("Evidence Sources:\n")[1].splitlines()[1:]
        records = [json.loads(line) for line in packet if line.startswith("{")]
        received.append(records)
        ids = [r["citation_id"] for r in records]
        response = {"judgments": [{"claim": "Can the mean improvement be generalized to tails?",
                                   "status": "unassessed", "citation_ids": ids,
                                   "reason": "Different statistics require a matched trial."}],
                    "overall_confidence": 0.5, "conflicts": [], "needs_revision": True, "revision_focus": focus}
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",
                               message=SimpleNamespace(content=json.dumps(response)))], usage=None)

    agent = ReflectionAgent()
    agent.routed_fallback = None
    agent._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    result = agent.reflect("Does batching reduce waiting times?", baseline + " [citation:1]", evidence,
                           research_findings={"analyst_context": {"competing_readings": readings}})
    assert len(received) == 1
    assert sorted(record["citation_id"] for record in received[0]) == [1, 2, 3]
    assert result.needs_revision and result.revision_focus == focus and result.verified_claims == 0
    assert not result.hallucinated_claims and not result.conflicts
    for record in received[0]:
        n = record["citation_id"]
        assert "condition" not in record
        for excerpt in record["excerpts"]:
            assert excerpt["quote"] == evidence[n-1].content[excerpt["start"]:excerpt["end"]]
        if n != 1:
            assert [e["quote"] for e in record["excerpts"]] == [{2: counter, 3: limit}[n]]
    selection = agent.last_context_manifest["evidence_selection"]
    assert set(selection["competing_citation_ids"]) == {2, 3}
    assert not selection["omitted_citation_ids"]


def test_small_review_preserves_cited_text_and_fits_only_whole_extra_passages():
    claim = "Queues improve at low load."
    evidence = [source(1, claim)]
    readings = []
    for n in range(2, 65):
        passage = f"Trial {n} with a different workload. " + "Changed assumptions. " * 9
        evidence.append(source(n, passage))
        readings.append(reading(n, passage, "counter" if n == 64 else "limit"))
    packet, selected = _wide_review_context(claim + " [citation:1]", evidence, 2400, readings)
    assert len(packet) <= 2400
    records = [json.loads(line) for line in packet.splitlines()]
    assert {1, 64} <= set(selected["included_citation_ids"])
    assert {r["citation_id"] for r in records} == set(selected["included_citation_ids"])
    assert selected["omitted_competing_citation_ids"]
    for record in records:
        assert record["excerpts"][0]["quote"] == evidence[record["citation_id"]-1].content


def test_dense_citations_leave_actual_unused_space_for_counterexample():
    evidence = [source(n, f"Trial {n} measured the mean delay reduction.") for n in range(1, 7)]
    analysis = "Repeated trials reduced mean delay. " + "".join(f"[citation:{n}]" for n in range(1, 7))
    counter = "A replication under variable load found higher delay."
    evidence.append(source(7, counter))
    packet, selected = _wide_review_context(analysis, evidence, 4400, [reading(7, counter)])
    assert len(packet) <= 4400
    assert not selected["omitted_citation_ids"]
    assert selected["competing_citation_ids"] == [7]
