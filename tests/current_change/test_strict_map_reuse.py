"""Observe provider calls, new synthesis and original anchors on a second research pass."""
import json
from types import SimpleNamespace as NS

import pytest

from app.agents import analyst
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.query_understanding import identity


def pages(count=21):
    return [Evidence(
        evidence_id=f"ev-{i}", source_title=f"Trial {i:02}", collected_by="browser",
        source_url=f"https://lab-{i}.org/study", collected_at="2025-04-03T00:00:00Z",
        acquisition={"format": "wide_web_page", "coverage": "full_text", "facet": "research",
                     "source_content_version": "v1"},
        content=f"Trial {i:02} observed changing queue delays. " * 11,
    ) for i in range(1, count + 1)]


def lead():
    return Evidence(evidence_id="lead", content="Only a search result.", collected_by="search",
                    source_url="https://catalog.example.org/",
                    acquisition={"coverage": "discovery_only"})


@pytest.fixture
def analyze(monkeypatch):
    monkeypatch.setattr(analyst, "get_settings", lambda: NS(llm=NS(model="reader")))

    def run(evidence, previous=None, *, question="Which delays were measured?", view="first",
            authority="owner-task-execution-policy", instruction="Focus on latency",
            conflict="Earlier conflict", primary="primary", fallback="backup",
            version="strategy-v1", model="reader", skill=None, endpoint="original", progress=None,
            with_backup=True):
        reads, reductions = [], []
        first = next(i for i, item in enumerate(evidence, 1) if item.acquisition["coverage"] == "full_text")

        def complete(**request):
            wire = request["messages"][-1]["content"].splitlines()
            payload = json.loads(next(line for line in wire if line.startswith("{")))
            if "sources" in payload:
                ids = [s["citation_id"] for s in payload["sources"]]
                reads.append(ids)
                answer = {"notes": [{"citation": n, "quote": 1, "finding": f"Measured delay {n}",
                                      "condition": "lab", "role": "excluded" if n == 21 else "support"}
                                     for n in ids]}
            else:
                reductions.append(payload)
                cited = min(i for group in payload["facet_digests"] for i in group["citation_ids"])
                answer = {"analysis_text": f"{view} observation [citation:{cited}]"}
            return NS(choices=[NS(message=NS(content=json.dumps(answer)), finish_reason="stop")],
                      usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150})

        def route(name):
            return NS(route_info={"route_id": name, "provider": "fixture", "model": model,
                                  "context_tokens": 128000, "data_class": "internal"},
                      chat=NS(completions=NS(create=complete)))

        agent = analyst.AnalystAgent()
        agent._client = route(primary)
        agent.model = model
        agent.model_routing = {"endpoint_identity": endpoint}
        agent.routed_fallback = (route(fallback), model) if with_backup else None
        agent.request_budget = ModelTokenBudget(None)
        agent.research_strategy = {"version": version}
        agent.analysis_binding_hints = [instruction]
        full = question + " " + view
        if authority:
            agent.wide_reading_context = (full, question, authority)
        result = agent.analyze(full, evidence, skill_prompt=skill, analyst_hints=[instruction, conflict],
                               scope_contract={"tier": "deep_web", "target_fetched_pages": 240},
                               resume_state=previous, on_progress=progress)
        assert result == f"{view} observation [citation:{first}]"
        assert len(reductions) == 1
        assert agent.request_budget.spent == (len(reads) + 1) * 150
        return reads, reductions[0], json.loads(json.dumps(agent.last_workflow))

    return run


@pytest.mark.parametrize("change", ["new_lead", "conflict_only"])
@pytest.mark.parametrize("with_backup", [False, True])
def test_unchanged_readings_reach_fresh_synthesis_without_rebilling(analyze, change, with_backup):
    evidence = pages()
    first, _, saved = analyze(evidence, with_backup=with_backup)
    assert len(first) == 3 and sorted(n for group in first for n in group) == list(range(1, 22))
    if change == "new_lead":
        evidence.append(lead())
    conflict = "Updated comparison" if change == "conflict_only" else "Earlier conflict"
    reads, synthesis, current = analyze(evidence, saved, view="revised", conflict=conflict,
                                        with_backup=with_backup)
    assert not reads
    assert "revised" in synthesis["question"] and conflict in synthesis["analyst_hints"]
    assert sorted(n for group in synthesis["facet_digests"] for n in group["citation_ids"]) == list(range(1, 21))
    assert sum(len(batch["findings"]) for batch in current["map_results"].values()) == 21
    assert current["binding"] != saved["binding"]


@pytest.mark.parametrize("change", ["body", "locator", "id", "version"])
def test_revalidate_only_the_changed_source_batch(analyze, change):
    evidence = pages()
    initial, _, saved = analyze(evidence)
    changed, = [ids for ids in initial if 1 in ids]
    if change == "body":
        evidence[0].content = evidence[0].content.replace("changing", "variable")
    elif change == "locator":
        evidence[0].acquisition["returned_span"] = [55, 495]
    elif change == "id":
        evidence[0].evidence_id = "new-id"
    else:
        evidence[0].acquisition["source_content_version"] = "v2"
    reads, _, _ = analyze(evidence, saved)
    assert reads == [changed]


@pytest.mark.parametrize("change", [
    {"authority": "different-execution"}, {"instruction": "Change the research objective"},
    {"primary": "new-main"}, {"fallback": "new-backup"}, {"model": "new-model"},
    {"version": "strategy-v2"}, {"question": "Which endpoints?"}, {"skill": "Updated methodology"},
    {"endpoint": "changed"}, {"with_backup": False},
])
def test_permission_model_and_research_boundaries_prevent_reuse(analyze, change):
    evidence = pages()
    initial, _, saved = analyze(evidence)
    reads, _, _ = analyze(evidence, saved, **change)
    assert sorted(reads) == sorted(initial)


@pytest.mark.parametrize("field", ["claim", "verbatim_quote"])
def test_changed_saved_result_cannot_be_restored_with_its_original_quote_or_id(analyze, field):
    evidence = pages()
    _, _, saved = analyze(evidence)
    first = next(iter(saved["map_results"].values()))
    first["findings"][0][field] = "A substituted observation."
    saved["map_results_id"] = identity(saved["map_results"])
    reads, synthesis, _ = analyze(evidence, saved)
    assert reads == [first["citation_ids"]]
    assert "substituted" not in json.dumps(synthesis)


@pytest.mark.parametrize("missing", [{"authority": None}, {"primary": None}, {"fallback": None}])
def test_unscoped_discovery_change_cannot_reuse_individual_batches(analyze, missing):
    evidence = pages()
    first, _, saved = analyze(evidence, **missing)
    reads, _, _ = analyze(evidence + [lead()], saved, **missing)
    assert sorted(reads) == sorted(first)


@pytest.mark.parametrize("field", ["map_results_id", "map_batch_bindings"])
def test_missing_integrity_data_requires_new_observations(analyze, field):
    evidence = pages()
    initial, _, saved = analyze(evidence)
    del saved[field]
    calls, _, _ = analyze(evidence, saved)
    assert sorted(calls) == sorted(initial)


def test_shifted_global_citations_are_reread_even_for_the_same_originals(analyze):
    evidence = pages()
    first, _, saved = analyze(evidence)
    reads, _, _ = analyze([lead()] + evidence, saved)
    assert len(reads) == len(first)
    assert sorted(n for group in reads for n in group) == list(range(2, 23))


def test_resume_first_checkpoint_reads_only_the_outstanding_batch(analyze):
    evidence = pages(61)
    checkpoints = []
    initial, _, _ = analyze(evidence, progress=checkpoints.append)
    assert len(initial) == 7
    saved = json.loads(json.dumps(checkpoints[0]))
    completed = [d["citation_ids"] for d in saved["map_results"].values()]
    assert len(completed) == 6
    reads, synthesis, current = analyze(evidence + [lead()], saved)
    assert reads == [group for group in initial if group not in completed]
    assert current["reused_map_batches"] == 6
    assert sum(len(group["citation_ids"]) for group in synthesis["facet_digests"]) == 60
