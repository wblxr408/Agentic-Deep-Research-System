"""Wide-web incident. Model completions hit 1,800 and 4,096 tokens mid-JSON."""
import json
from types import SimpleNamespace

import pytest

from app.agents import analyst
from app.graph.state import Evidence


def _response(data, reason="stop"):
    content = json.dumps(data) if isinstance(data, dict) else data
    choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=reason)
    return SimpleNamespace(choices=[choice], usage=None), "test-model", False


def _run(monkeypatch, completion):
    agent = analyst.AnalystAgent()
    agent._client = object()
    agent.routed_fallback = None
    monkeypatch.setattr(analyst, "call_chat_with_fallback", completion)
    evidence = [Evidence(
        source_url="https://example.org/transport", source_title="RDMA",
        content="Measured throughput was 5 Gbps. " * 25,
        acquisition={"coverage": "full_text"}, collected_by="browser",
    )]
    text = agent.analyze("RDMA throughput", evidence, scope_contract={"tier": "deep_web"})
    return text, agent.last_context_manifest


_MAP = {"findings": [
    {"claim": "Measured 5 Gbps", "citation_ids": [1], "verbatim_quote": "5 Gbps"},
    {"claim": "Bad quote", "citation_ids": [1], "verbatim_quote": "8 Gbps"},
    {"claim": "Wrong source", "citation_ids": [99], "verbatim_quote": "5 Gbps"},
]}
_SYNTHESIS = {"analysis_text": "Measured throughput was 5 Gbps [citation:1]"}


@pytest.mark.parametrize("json_mode", [True, False])
def test_large_completions_reach_synthesis_with_only_grounded_quotes(monkeypatch, json_mode):
    calls = []

    def complete(*args, **kwargs):
        if not json_mode and "response_format" in kwargs:
            raise ValueError("unsupported response_format")
        calls.append(kwargs)
        # Replay the response boundary of a provider with a long reasoning trace.
        needed, data = [(2200, _MAP), (4800, _SYNTHESIS)][len(calls) - 1]
        if kwargs["max_tokens"] < needed:
            return _response(json.dumps(data)[:-9], "length")
        return _response(data)

    text, manifest = _run(monkeypatch, complete)
    assert manifest["fallback_batches"] == 0
    assert manifest["reduce_status"] == "completed"
    assert manifest["distilled_counts"]["findings"] == 1
    assert text == _SYNTHESIS["analysis_text"]


def test_incomplete_but_parseable_map_never_supplies_new_citations(monkeypatch):
    def complete(*args, **kwargs):
        return _response({"findings": [{"claim": "partial", "citation_ids": [1]}],
                          "analysis_text": "partial [citation:1]"}, "length")

    text, manifest = _run(monkeypatch, complete)
    assert manifest["fallback_batches"] == 1
    assert "partial" not in text
    assert "5 Gbps" in text and "[citation:1]" in text


def test_truncated_map_and_reduce_can_regenerate_once_from_original_sources(monkeypatch):
    responses = iter([
        _response('{"findings":[', "length"), _response(_MAP),
        _response('{"analysis_text":"', "length"), _response(_SYNTHESIS),
    ])
    text, manifest = _run(monkeypatch, lambda *a, **kw: next(responses))
    assert text == _SYNTHESIS["analysis_text"]
    assert manifest["fallback_batches"] == 0
    assert manifest["reduce_status"] == "completed"


@pytest.mark.parametrize("first", ["empty", "long"])
def test_provider_format_in_large_synthesis_can_finish_without_losing_maps(monkeypatch, first):
    requests = []

    def complete(*args, **kw):
        requests.append(kw)
        # The upstream JSON endpoint rejects requests without an explicit format instruction.
        if kw.get("response_format") and not any("json" in msg["content"].lower() for msg in kw["messages"]):
            raise ValueError("response_format requires json")
        if len(requests) == 1:
            return _response(_MAP)
        if first == "empty" and len(requests) == 2:
            return _response("   ")
        if first == "long" and kw["max_tokens"] <= 8192:
            return _response('{"analysis_text":"incomplete', "length")
        return _response(_SYNTHESIS)

    text, manifest = _run(monkeypatch, complete)
    assert text == _SYNTHESIS["analysis_text"]
    assert manifest["reduce_status"] == "completed"
    assert len(requests) <= 3
    assert all(r.get("response_format") == {"type": "json_object"} for r in requests)
