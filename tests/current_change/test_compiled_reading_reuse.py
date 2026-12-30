"""Exercise repeated analyst nodes with real compiled stage skills and a local model double."""
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app import model_routing
from app.agents import analyst
from app.governance.runtime import RuntimePersistence
from app.graph import compiler
from app.graph.state import Evidence, create_initial_state
from app.observability import sse_manager, trace
from app.skills.stages import compile_stage_skills


def skills(revision=1, instruction="Compare evidence in the original setting"):
    refs = [{"skill_id": f"method-{i}", "version": "v1", "stages": ["analyst"],
             "prompt_sections": {"prompt": f"{instruction} (dimension {i})."}} for i in range(4)]
    selection = {"resolved_skills": refs, "registry_revision": revision}
    selection["stage_compilation"] = compile_stage_skills(
        selection, task_tools={"search", "browser"}, disciplines=[], template="general", char_budget=16000)
    return selection


def task(pages=12):
    state = create_initial_state("Which experiments measured queue delay?", task_id="local-test")
    state["session"].update(owner_id="first-owner", execution_id="first-execution")
    state.update(skill_context=skills(), budget_state={"unlimited": True},
                 model_routing={"data_class": "internal", "primary_model": "local-model"},
                 iteration_control={"crag_supplement_rounds": 1},
                 query_understanding={"scope_contract": {"tier": "deep_web", "target_fetched_pages": 240},
                                      "research_strategy": {"version": "v1"}})
    state["collected_evidence"] = [Evidence(
        evidence_id=f"page-{i}", source_title=f"Trial {i:02}", collected_by="browser",
        source_url=f"https://lab-{i}.org/paper", source_channel="web", source_backend="wide_web:fixture:http_fast",
        acquisition={"format": "wide_web_page", "coverage": "full_text", "facet": "research"},
        content=f"Trial {i:02} recorded queue delay while varying load. " * 10,
    ).model_dump(mode="json") for i in range(1, pages + 1)]
    return state


@pytest.fixture
def analyze(monkeypatch):
    # Replace only external I/O. The graph builds the skill packet, checks
    # the permitted evidence, dispatches the analyst and reconciles usage.
    monkeypatch.setattr(analyst, "get_settings", lambda: NS(llm=NS(model="local-model")))
    monkeypatch.setattr(compiler, "_research_budget", lambda state: {"max_retries_per_tool": 0})
    monkeypatch.setattr(RuntimePersistence, "persist_analysis_checkpoint", AsyncMock(return_value=1))
    monkeypatch.setattr(trace, "publish_live_event", lambda *a, **kw: None)
    monkeypatch.setattr(sse_manager, "get_sse_manager", lambda: NS(publish=AsyncMock()))
    calls, syntheses, completed = [], [], []

    def complete(**request):
        wire = request["messages"][-1]["content"]
        payload = json.loads(next(line for line in reversed(wire.splitlines()) if line.startswith("{")))
        if "sources" in payload:
            ids = [s["citation_id"] for s in payload["sources"]]
            calls.append(ids)
            if run.before_read:
                run.before_read(ids)
            completed.append(ids)
            answer = {"notes": [{"citation": n, "quote": 1, "finding": f"Observed delay {n}",
                                 "condition": "under load", "role": "support"} for n in ids]}
        else:
            syntheses.append(wire)
            answer = {"analysis_text": "Delay increased under load [citation:1]"}
        return NS(choices=[NS(finish_reason="stop", message=NS(content=json.dumps(answer)))],
                  usage={"prompt_tokens": 120, "completion_tokens": 50, "total_tokens": 170})

    def route(stage, snapshot, **kwargs):
        info = {"provider": "local", "route_id": "configured-primary", "stage": stage,
                "model": snapshot["primary_model"], "data_class": snapshot["data_class"]}
        return NS(route_info=info, chat=NS(completions=NS(create=complete))), info["model"], None

    monkeypatch.setattr(model_routing, "routed_binding", route)

    async def run(state):
        calls.clear()
        completed.clear()
        syntheses.clear()
        spent = state["budget_state"].get("used_total_tokens", 0)
        result = await compiler.analyst_node(state)
        if result.get("runtime_status") == "analysis_paused":
            state.update(result)
            return sorted(calls), None
        assert result["analysis"] == "Delay increased under load [citation:1]"
        assert len(syntheses) == 1
        assert result["budget_state"]["used_total_tokens"] - spent == (1 + len(completed)) * 170
        state.update(result)
        state["analysis_workflow"] = json.loads(json.dumps(result["analysis_workflow"]))
        return sorted(calls), syntheses[0]

    run.before_read = None
    return run


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [True, False])
async def test_upstream_500_keeps_successful_peers_and_spreads_existing_attempts(analyze, monkeypatch, persistent):
    import httpx
    import openai
    import time
    from app import llm_budget

    state = task(pages=60)
    delayed = []
    now = time.monotonic()

    def upstream(ids):
        nonlocal now
        if 1 in ids and (persistent or not delayed):
            now += 9
            response = httpx.Response(500, request=httpx.Request("POST", "https://example.org/"))
            raise openai.InternalServerError("upstream unavailable", response=response, body=None)

    monkeypatch.setattr(llm_budget, "time", NS(monotonic=lambda: now, sleep=delayed.append, time=time.time))
    analyze.before_read = upstream
    calls, synthesis = await analyze(state)
    assert len(delayed) == (2 if persistent else 1)
    assert 4 <= delayed[0] <= 15
    assert sum(1 in group for group in calls) == (3 if persistent else 2)
    assert sum(1 not in group for group in calls) == 5
    if not persistent:
        assert synthesis and state["analysis_workflow"]["batches"] == 6
        return
    assert synthesis is None and state["review_status"]["reason"] == "analysis_provider_unavailable"
    workflow = state["analysis_workflow"]
    assert workflow["status"] == "paused" and workflow["batches"] == 5
    assert workflow["map_reuse"]["failed_batches"] == 1
    assert "upstream unavailable" not in json.dumps(workflow)
    # Only an explicit next entry after outage can consume the checkpoint.
    analyze.before_read = None
    retry, synthesis = await analyze(state)
    assert synthesis and retry == [next(group for group in calls if 1 in group)]
    assert state["analysis_workflow"]["reused_map_batches"] == 5


@pytest.mark.asyncio
async def test_connection_loss_preserves_paid_sibling_batches_for_resume(analyze, monkeypatch):
    import httpx
    import openai
    from app import llm_budget

    state = task(pages=60)

    def disconnect(ids):
        if 1 in ids:
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://example.org/"))

    monkeypatch.setattr(llm_budget.time, "sleep", lambda seconds: None)
    analyze.before_read = disconnect
    requests, synthesis = await analyze(state)
    assert synthesis is None and state["review_status"]["reason"] == "analysis_provider_unavailable"
    assert state["analysis_workflow"]["batches"] == 5
    analyze.before_read = None
    retry, synthesis = await analyze(state)
    assert retry == [next(ids for ids in requests if 1 in ids)]
    assert synthesis and state["analysis"] == "Delay increased under load [citation:1]"
    assert state["analysis_workflow"]["reused_map_batches"] == 5


@pytest.mark.asyncio
async def test_second_compiled_analysis_pays_only_for_new_synthesis(analyze):
    state = task(pages=240)
    reads, first = await analyze(state)
    assert sorted(n for ids in reads for n in ids) == list(range(1, 241))
    again, second = await analyze(state)
    assert again == []
    assert first != second
    for prompt in (first, second):
        assert "source='skill_content' nonce=" in prompt
        assert all(f"dimension {i}" in prompt for i in range(4))
    assert state["analysis_workflow"]["reused_map_batches"] == len(reads)
    assert state["analysis_workflow"]["map_reuse"]["reason"] == "matched"
    assert state["analysis_workflow"]["map_reuse"]["planned_read_batches"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["registry_revision", "method", "instructions", "strategy",
                                    "model", "execution", "guardrail", "gap", "receipt"])
async def test_still_rejects_changed_authority_methods_or_receipts(analyze, change):
    state = task()
    initial, _ = await analyze(state)
    reason = "reading_context_changed"
    if change == "registry_revision":
        state["skill_context"] = skills(revision=2)
    elif change == "method":
        # The compilation and prompt stay identical, but the selected
        # methods' role in this stage changes.
        entries = state["skill_context"]["stage_compilation"]["profiles"]["analyst"]["entries"]
        entries[0]["content_scope"] = "constraints_only"
    elif change == "instructions":
        profile = state["skill_context"]["stage_compilation"]["profiles"]["analyst"]
        profile["prompt"] += " Recheck attribution."
    elif change == "strategy":
        state["query_understanding"]["research_strategy"]["version"] = "v2"
    elif change == "model":
        state["model_routing"]["primary_model"] = "replacement"
    elif change == "execution":
        state["session"]["execution_id"] = "another-execution"
    elif change == "guardrail":
        state["guardrail_decision"] = {"enabled_tools": ["search"]}
    elif change == "gap":
        state["evidence_access_gaps"] = [{"evidence_id": "prior-rejection"}]
        reason = "authority_unavailable"
    elif change == "receipt":
        state["analysis_workflow"]["map_results_id"] = "corrupt"
        reason = "invalid_results"
    reads, _ = await analyze(state)
    assert reads == initial
    diagnostic = state["analysis_workflow"]["map_reuse"]
    assert diagnostic["reason"] == reason
    assert diagnostic["compiled_methods"] == 4
    assert not any(text in json.dumps(diagnostic) for text in ("nonce", "Trial", "first-owner", "method-0"))


@pytest.mark.asyncio
async def test_replans_keep_unmodified_readings_and_recheck_changed_originals(analyze):
    state = task()
    initial, _ = await analyze(state)
    assert state["analysis_workflow"]["map_reuse"]["reason"] == "no_checkpoint"
    state["plan_manifest"] = {"plan_version": "gap-supplement"}
    state["collected_evidence"].append(Evidence(
        evidence_id="new-lead", content="Only a discovery result", source_url="https://new.org/paper",
        collected_by="search", source_channel="web", source_backend="wide_web:fixture:snippet",
        acquisition={"format": "search_snippet", "coverage": "discovery_only"},
    ).model_dump(mode="json"))
    page = state["collected_evidence"][0]
    page["content"] = page["content"].replace("varying", "heavier")
    again, _ = await analyze(state)
    assert again == [ids for ids in initial if 1 in ids]
    assert state["analysis_workflow"]["map_reuse"]["reason"] == "batch_mismatch"
    assert state["analysis_workflow"]["reused_map_batches"] == 1
    assert state["analysis_workflow"]["map_reuse"]["planned_read_batches"] == 1


@pytest.mark.asyncio
async def test_new_ranking_invalidates_both_regrouped_batches(analyze):
    state = task()
    initial, _ = await analyze(state)
    state["collected_evidence"][0]["content"] = "Updated recording of trial 1. " * 12
    again, _ = await analyze(state)
    assert len(again) == 2 and all(group not in initial for group in again)
    assert sorted(n for ids in again for n in ids) == list(range(1, 13))
    assert state["analysis_workflow"]["reused_map_batches"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["new", "modified", "bad_result", "changed_method",
                                    "shifted_ids", "missing_source_bindings", "changed_execution"])
async def test_new_full_pages_reuse_only_identical_authenticated_observations(analyze, change):
    state = task(pages=19)
    more = task(pages=23)["collected_evidence"][19:]
    for item in more:
        item["content"] = "Queue delay measured during congestion experiments. " * 6
    initial, _ = await analyze(state)
    state["collected_evidence"].extend(more)
    expected = [20, 21, 22, 23]
    if change == "modified":
        # Same excerpt, changed source version. The prior read is not eligible.
        state["collected_evidence"][1]["acquisition"]["source_content_version"] = "reissued"
        expected += [2]
    elif change == "bad_result":
        from app.query_understanding import identity
        old = state["analysis_workflow"]
        digest = next(iter(old["map_results"].values()))
        digest["findings"][0]["claim"] = "Unverified insertion"
        old["map_results_id"] = identity(old["map_results"])
        expected += digest["citation_ids"]
    elif change == "changed_method":
        state["skill_context"] = skills(instruction="Evaluate separate experimental baselines")
        expected += [n for group in initial for n in group]
    elif change == "shifted_ids":
        state["collected_evidence"] = more + state["collected_evidence"][:19]
        expected = list(range(1, 24))
    elif change == "missing_source_bindings":
        del state["analysis_workflow"]["map_source_inputs"]
        expected = list(range(1, 24))
    elif change == "changed_execution":
        state["session"]["execution_id"] = "second-execution"
        expected = list(range(1, 24))
    reads, prompt = await analyze(state)
    assert sorted(n for group in reads for n in group) == sorted(expected)
    assert "Unverified insertion" not in prompt
    payload = json.loads(next(line for line in reversed(prompt.splitlines()) if line.startswith("{")))
    digests = payload["facet_digests"]
    assert sorted(i for d in digests for i in d["citation_ids"]) == list(range(1, 24))
    assert all(f["claim"] == f"Observed delay {f['citation_ids'][0]}" for d in digests for f in d["findings"])
    assert state["analysis_workflow"]["map_reuse"]["reused_sources"] == 23 - len(expected)
    # The combined checkpoint can itself resume, without repeating the supplemental reads.
    assert (await analyze(state))[0] == []
