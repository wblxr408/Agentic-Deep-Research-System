"""Model readings of a large public task must cover each selected original."""
from copy import deepcopy
import json
from types import SimpleNamespace as NS

import pytest

from app.agents import analyst
from app.graph.state import Evidence
from app.llm_budget import TokenBudgetExceeded
from app.query_understanding import identity


SCOPE = {"tier": "deep_web", "target_fetched_pages": 240, "max_per_domain": 16,
         "reading_budget_bytes": 540_000}
QUESTION = "Compare evidence and controls for measured link latency."


def pages(count=3):
    return [
        Evidence(evidence_id=f"source-{i}", source_url=f"https://site{i}.org/paper",
                 source_title=f"Measured link latency at lab {i}", collected_by="browser",
                 content=f"Lab {i} measured latency with instrument {i} in the trial. " * 65,
                 acquisition={"coverage": "full_text"}) for i in range(1, count + 1)
    ]


def note(i, **changes):
    return dict({"citation": i, "quote": 1, "finding": f"Observed instrument {i}.",
                 "condition": f"Lab {i} trial", "role": "support"}, **changes)


def start(monkeypatch, read, *, synthesis="Reported by the trial [citation:1]."):
    agent = analyst.AnalystAgent()
    agent._client = object()
    agent.model = "agnes-3.0-pro"
    agent.routed_fallback = None
    calls = []
    reductions = []

    def complete(*args, **kwargs):
        data = kwargs["messages"][1]["content"].split("<untrusted_data ")[-1]
        request = json.loads(data.splitlines()[1])
        if "sources" in request:
            ids = [s["citation_id"] for s in request["sources"]]
            calls.append(ids)
            content, finish = read(ids, len(calls))
        else:
            reductions.append(request["facet_digests"])
            content = synthesis(len(reductions)) if callable(synthesis) else {"analysis_text": synthesis}
            finish = "stop"
        raw = content if isinstance(content, str) else json.dumps(content)
        response = NS(choices=[NS(message=NS(content=raw), finish_reason=finish)], usage=None)
        return response, agent.model, False

    monkeypatch.setattr(analyst, "call_chat_with_fallback", complete)
    return agent, calls, reductions


def test_invalid_selector_and_omission_repeat_only_missing_sources(monkeypatch):
    def read(ids, attempt):
        if attempt == 1:
            return {"notes": [note(1), note(2, quote=999)]}, "stop"
        return {"notes": [note(2, role="counter"), note(3, role="excluded", finding="Unrelated test.")]}, "stop"

    agent, calls, reductions = start(monkeypatch, read)
    originals = pages()
    answer = agent.analyze(QUESTION, originals, scope_contract=SCOPE)
    assert len(calls) == 2 and set(calls[1]) == {2, 3}
    assert "citation:1" in answer
    digest, = agent.last_workflow["map_results"].values()
    rows = {r["citation_ids"][0]: r for r in digest["findings"]}
    assert set(rows) == {1, 2, 3}
    assert rows[2]["role"] == "counter" and rows[3]["role"] == "excluded"
    for i, row in rows.items():
        assert row["condition"] == f"Lab {i} trial"
        assert row["verbatim_quote"] and row["verbatim_quote"] in originals[i - 1].content
    assert {c for d in reductions[0] for row in d["findings"] for c in row["citation_ids"]} == {1, 2}
    assert agent.last_context_manifest["excluded_sources"] == 1


@pytest.mark.parametrize("invalid,finish", [
    ({"notes": []}, "stop"),
    ({"notes": [note(1)]}, "length"),
    ({"notes": [note(1, quote="missing quotation")]}, "stop"),
    ({"notes": [note(1, finding="  ")]}, "stop"),
    ({"notes": [note(1, citation=True)]}, "stop"),
    ({"findings": [{"claim": "Aggregate", "citation_ids": [1]}]}, "stop"),
])
def test_failed_reading_never_becomes_a_completed_batch(monkeypatch, invalid, finish):
    agent, calls, reductions = start(monkeypatch, lambda ids, attempt: (invalid, finish))
    with pytest.raises(TokenBudgetExceeded) as exc:
        agent.analyze(QUESTION, pages(1), scope_contract=SCOPE)
    assert exc.value.reason == ("model_output_limit" if finish == "length" else "analysis_output_incomplete")
    assert len(calls) == 2
    assert not reductions and not agent.last_workflow["map_results"]
    assert agent.last_workflow["status"] == "paused"


def test_root_stop_is_never_retried_as_a_bad_read(monkeypatch):
    def denied(ids, attempt):
        raise TokenBudgetExceeded("model_output_limit")

    agent, calls, reductions = start(monkeypatch, denied)
    with pytest.raises(TokenBudgetExceeded):
        agent.analyze(QUESTION, pages(), scope_contract=SCOPE)
    assert len(calls) == 1 and not reductions


@pytest.mark.asyncio
async def test_async_malformed_row_does_not_trigger_replay_of_other_valid_sources(monkeypatch):
    def read(ids, attempt):
        if attempt == 1:
            return {"notes": [note(1), note(2, citation=True), note(3)]}, "stop"
        return {"notes": [note(2)]}, "stop"

    agent, calls, reductions = start(monkeypatch, read)
    await agent.analyze_wide_web_hierarchical_async(QUESTION, pages(), scope_contract=SCOPE)
    assert calls == [[1, 2, 3], [2]]
    assert reductions[0][0]["citation_ids"] == [1, 2, 3]


def test_one_bad_lead_does_not_discard_the_other_comparisons(monkeypatch):
    def synthesis(_):
        return {"items": [
            {"question": "Congestion", "text": "Delay changed under load", "citation_ids": [1, 3]},
            {"question": "Congestion", "text": "Unsupported cause", "citation_ids": [1, 2]},
            {"question": "Controls", "text": "Different instruments", "citation_ids": [3, 1]},
        ]}

    agent, _, requests = start(monkeypatch,
        lambda ids, n: ({"notes": [note(1), note(2, role="excluded"), note(3)]}, "stop"),
        synthesis=synthesis)
    answer = agent.analyze(QUESTION, pages(), scope_contract=SCOPE)
    assert "Delay changed under load [citation:1][citation:3]" in answer
    assert "Different instruments [citation:3][citation:1]" in answer
    assert "Unsupported cause" not in answer and len(requests) == 1
    assert agent.last_context_manifest["synthesis_omissions"][0]["item"] == 2


def test_lost_question_is_revisited_without_replacing_good_findings(monkeypatch):
    def synthesis(n):
        if n == 1:
            return {"items": [
                {"question": "Latency", "text": "Peak latency rose", "citation_ids": [1, 3]},
                {"question": "Controls", "text": "Invented [citation:8]", "citation_ids": [1, 2]},
            ]}
        return {"items": [{"question": "Controls", "text": "Trials differed", "citation_ids": [2, 3]}]}

    agent, reads, requests = start(monkeypatch,
        lambda ids, n: ({"notes": [note(i) for i in ids]}, "stop"), synthesis=synthesis)
    answer = agent.analyze(QUESTION, pages(), scope_contract=SCOPE)
    assert "Peak latency rose [citation:1][citation:3]" in answer
    assert "Trials differed [citation:2][citation:3]" in answer
    assert "Invented" not in answer and len(requests) == 2 and len(reads) == 1


def test_citation_to_excluded_source_blocks_synthesis(monkeypatch):
    agent, calls, reductions = start(
        monkeypatch, lambda ids, attempt: ({"notes": [note(1), note(2, role="excluded")]}, "stop"),
        synthesis="Rejected [citation:2].",
    )
    with pytest.raises(TokenBudgetExceeded, match="analysis_output_incomplete"):
        agent.analyze(QUESTION, pages(2), scope_contract=SCOPE)
    assert len(calls) == 1 and reductions[0][0]["citation_ids"] == [1]
    assert "synthesis" not in agent.last_workflow["completed"]


def test_large_map_meets_240_distinct_anchored_observations_and_rechecks_degraded_checkpoints(monkeypatch):
    agent, calls, _ = start(monkeypatch, lambda ids, attempt: ({"notes": [note(i) for i in ids]}, "stop"))
    originals = pages(240)
    agent.analyze(QUESTION, originals, scope_contract=SCOPE)
    saved = deepcopy(agent.last_workflow)
    mapped = saved["map_results"]
    assert len({row["citation_ids"][0] for d in mapped.values() for row in d["findings"]}) == 240
    assert not agent.last_context_manifest["fallback_batches"]
    first, second, *_ = mapped.values()
    first["status"] = "extractive_fallback:_WideWebOutputTruncated"
    second["findings"].pop()
    saved["map_results_id"] = identity(mapped)
    calls.clear()
    agent.analyze(QUESTION, originals, scope_contract=SCOPE, resume_state=saved)
    assert sorted(i for ids in calls for i in ids) == sorted(first["citation_ids"] + second["citation_ids"])
    assert all(d["status"] == "mapped" for d in agent.last_workflow["map_results"].values())


def test_incomplete_large_synthesis_does_not_publish_a_deterministic_fallback(monkeypatch):
    agent, _, _ = start(monkeypatch, lambda ids, attempt: ({"notes": [note(i) for i in ids]}, "stop"),
                       synthesis="Unsupported [citation:888].")
    with pytest.raises(TokenBudgetExceeded, match="analysis_output_incomplete"):
        agent.analyze(QUESTION, pages(), scope_contract=SCOPE)
    assert agent.last_workflow["status"] == "paused"
    assert "synthesis" not in agent.last_workflow["completed"]


@pytest.mark.parametrize("broken,reason", [
    ('{"analysis_text": "partial', "invalid_json"),
    ({"analysis_text": []}, "missing_wide_web_analysis"),
    ({"analysis_text": "No reference"}, "missing_analysis_citation"),
    ({"analysis_text": "Incorrect [citation:1] [citation:2]"}, "unmapped_analysis_citation"),
    ({"analysis_text": "Incorrect [citation:1] [citation:2, 3]"}, "unmapped_analysis_citation"),
])
def test_synthesis_repair_reuses_all_and_only_in_scope_readings(monkeypatch, broken, reason):
    retry = {"items": [{"text": "Observation in the trial", "citation_ids": [1, 3]}]}
    agent, calls, reductions = start(monkeypatch,
        lambda ids, attempt: ({"notes": [note(1), note(2, role="excluded"), note(3)]}, "stop"),
        synthesis=lambda n: broken if n == 1 else retry)
    answer = agent.analyze(QUESTION, pages(), scope_contract=SCOPE)
    assert answer == "Observation in the trial [citation:1][citation:3]"
    assert calls == [[1, 2, 3]] and len(reductions) == 2 and reductions[0] == reductions[1]
    assert reductions[1][0]["citation_ids"] == [1, 3]
    assert agent.last_workflow["attempts"]["synthesis"] == 2
    assert agent.last_context_manifest["synthesis_errors"] == [reason]


@pytest.mark.parametrize("bad_ids", [[True], [1, 888], [], ["3.0"]])
def test_synthesis_repair_exhaustion_rejects_unbound_items_and_preserves_readings(monkeypatch, bad_ids):
    agent, calls, reductions = start(monkeypatch, lambda ids, n: ({"notes": [note(i) for i in ids]}, "stop"),
        synthesis=lambda n: {"items": [{"text": "Unsupported", "citation_ids": bad_ids}]})
    with pytest.raises(TokenBudgetExceeded, match="analysis_output_incomplete"):
        agent.analyze(QUESTION, pages(), scope_contract=SCOPE)
    assert len(reductions) == 2 and len(calls) == 1
    assert agent.last_workflow["synthesis_errors"] == ["unmapped_analysis_citation"] * 2
    assert "synthesis" not in agent.last_workflow["completed"]


def test_synthesis_repair_accepts_only_unambiguous_reference_lists(monkeypatch):
    agent, _, reductions = start(monkeypatch, lambda ids, n: ({"notes": [note(i) for i in ids]}, "stop"),
                                synthesis="Trial results [citation:1, 3] and control [2].")
    assert agent.analyze(QUESTION, pages(), scope_contract=SCOPE) == (
        "Trial results [citation:1][citation:3] and control [citation:2].")
    assert len(reductions) == 1
