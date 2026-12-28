"""Reflection annotations are later than the completed analytical input."""
import pytest

from app.graph.compiler import _synthesis_question
from app.graph.state import Evidence
from app.research_context import (
    CONTEXT_PACKING_VERSION, QUESTION_SEED_VERSION, analysis_binding, analysis_input_matches,
)
from app.research_perspectives import ingest_curation


@pytest.mark.parametrize("change", ["annotation", "topic", "perspective", "material", "skill", "admission", "gap"])
def test_continue_report_from_exact_inputs_after_reflection(change):
    source = Evidence(evidence_id="paper", content="The test was performed over a shared queue.",
                      collected_by="browser", acquisition={"coverage": "full_text"})
    state = {
        "task_id": "study", "session": {"owner_id": "owner"}, "user_query": "Compare measurements",
        "collected_evidence": [source.model_dump(mode="json")],
        "plan_manifest": {"plan_version": "version", "perspectives": [
            {"perspective_id": "p", "node_ids": ["experiment"], "question": "Which conditions?"}]},
        "accepted_tool_operations": {"op": {"status": "accepted", "plan_version": "version",
                                               "node_id": "experiment", "evidence_ids": ["paper"]}},
    }
    before = _synthesis_question(state)
    state["analysis_workflow"] = {
        "status": "completed", "completed": {"wide_web_map_completed": {"batches": 1}},
        "question_seed_version": QUESTION_SEED_VERSION, "context_packing_version": CONTEXT_PACKING_VERSION,
        "binding": analysis_binding(before, None, None, [], [source]),
    }
    state["verification"] = {"response_status": "valid"}
    state.update(ingest_curation(state, [{"perspective_id": "p", "summary": "Shared queue.",
                                         "evidence_ids": ["paper"]}]))
    assert before != _synthesis_question(state)
    if change == "topic":
        state["user_query"] = "Compare architectures"
    if change == "perspective":
        state["plan_manifest"]["perspectives"][0]["question"] = "Which vendors?"
    if change == "admission":
        state["accepted_tool_operations"].clear()
    if change == "material":
        source.content = "The test was performed on an isolated switch."
        state["collected_evidence"] = [source.model_dump(mode="json")]
    if change == "gap":
        state["evidence_access_gaps"] = ["revoked"]
    current = _synthesis_question(state)
    assert analysis_input_matches(state, current, "new" if change == "skill" else None, [], [source]) == (
        change == "annotation")
    assert not analysis_input_matches(state, "Changed", None, [], [source])
