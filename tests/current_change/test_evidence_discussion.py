"""Consumer behavior for unresolved findings at the ordinary report gate."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.db.report_delivery import candidate_input_binding, report_binding
from app.graph.compiler import _model_budget_pause
from app.graph.state import Evidence
from app.llm_budget import TokenBudgetExceeded
from app.long_report import POLICY
from app.research_delivery import report_digest


def finish_review(*, incomplete=False):
    execution = str(uuid4())
    content = "Only one switch was tested."
    report = "All switches were faster [citation:1]."
    source = Evidence(evidence_id="e1", source_title="Results", source_url="https://example.com/test",
                      content=content, collected_by="browser").model_dump()
    ctx = {"version": POLICY, "completed_batches": 1, "total_batches": 1, "selected_sources": 1,
           "total_sources": 1, "editor_length": len(report), "reused_batches": 0}
    state = {"task_id": "task", "session": {"owner_id": "owner", "execution_id": execution, "session_id": "task",
             "report_resume_attempts": 1}, "status": "running", "runtime_status": "running",
             "budget_state": {"unlimited": True}, "analysis": "Tests", "plan_manifest": {"plan_version": "v"},
             "analysis_workflow": {"schema_version": "adrs-analysis-questions-v2", "status": "completed"},
             "organization_result": {"report_context": ctx}, "collected_evidence": [source]}
    state["organization_result"]["report_section_drafts"] = {"long-reading-1": {
        "stage": "writing_section:long-reading-1", "binding": report_binding(state), "execution_id": execution,
        "input_binding": candidate_input_binding(state), "report_context": {"section_input_id": "part"},
        "raw_model_response": '{"notes": []}'}}
    excerpt = dict(citation_id=1, evidence_id="e1", start=0, end=len(content), quote=content)
    claim = dict(claim_id="claim:1", status="unverifiable", text=report, citation_ids=[1],
                 reason="The comparison was not tested.", excerpts=[dict(excerpt, quote="Not an original."), excerpt])
    audit = {"needs_review": True, "audit_incomplete": incomplete, "budget_incomplete": False,
             "report_sha256": report_digest(report), "body_sha256": report_digest(report), "claims": [claim]}
    agent = SimpleNamespace(last_audit=audit, last_context_manifest=ctx, last_usage=None, last_module_report=None)
    error = TokenBudgetExceeded("final_audit_incomplete" if incomplete else "final_report_needs_revision")
    return {**state, **_model_budget_pause(state, agent, "report", error, report=report, citations=[])}


def test_unresolved_claim_asks_owner_and_accepts_only_current_question():
    state = finish_review()
    view = state["review_status"]["pause_diagnosis"]
    assert view["action"] == "discuss"
    question = view["discussion"]
    assert "narrow" in question["actions"] and question["question"].endswith("？")
    assert question["items"][0]["passages"] == [{"citation_id": 1, "quote": "Only one switch was tested."}]
    assert state["agent_trace"][-1]["event_type"] == "user_input_required"
    from app.evidence_discussion import validate_discussion
    execution = state["session"]["execution_id"]
    assert validate_discussion(state, question["id"], execution)["id"] == question["id"]
    for key in ("execution", "report", "evidence", "question"):
        stale = deepcopy(state)
        if key == "report":
            stale["final_report"] += "Wrong."
        elif key == "evidence":
            stale["collected_evidence"][0]["content"] = "Altered."
        with pytest.raises(ValueError):
            validate_discussion(stale, "stale" if key == "question" else question["id"],
                                str(uuid4()) if key == "execution" else execution)


def test_model_failure_is_not_a_request_to_supply_evidence():
    assert "discussion" not in finish_review(incomplete=True)["review_status"]["pause_diagnosis"]


@pytest.mark.asyncio
async def test_owner_must_answer_the_bound_question_before_dispatch(monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from pydantic import ValidationError
    from app.api import research

    state = finish_review()
    question = state["review_status"]["evidence_discussion"]
    current = state["session"]["execution_id"]
    owner = research.Principal("owner", "reader", "session")
    record = dict(state_snapshot_json=state, status="paused", execution_id=current)

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(fetchrow=AsyncMock(return_value=record))

    monkeypatch.setattr(research, "get_db_pool", AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    for fields, reason in [
        ({}, "evidence_answer_required"),
        (dict(execution_id=uuid4(), discussion_id=question["id"], reply="Focus on labs"), "evidence_question_changed"),
        (dict(execution_id=current, discussion_id="old", reply="Focus on labs"), "evidence_question_changed"),
    ]:
        with pytest.raises(HTTPException) as err:
            await research.resume_research_report("task", None, owner, research.EvidenceReply(**fields))
        assert err.value.status_code == 409 and err.value.detail == reason
    for reply in ["  ", "x" * 1001]:
        with pytest.raises(ValidationError):
            research.EvidenceReply(execution_id=current, discussion_id=question["id"], reply=reply)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["report", "question", "none"])
async def test_answer_dispatch_is_fenced_against_parallel_edits(monkeypatch, change):
    from contextlib import asynccontextmanager
    from datetime import datetime, UTC
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from app.api import research

    state = finish_review()
    now = datetime.now(UTC)
    state.update(skill_context={}, user_query="Which switches?", created_at=now.isoformat())
    state["organization_result"]["report_section_drafts"]["long-reading-1"]["input_binding"] = candidate_input_binding(state)
    question = state["review_status"]["evidence_discussion"]
    current = state["session"]["execution_id"]
    record = dict(state_snapshot_json=state, execution_id=current, created_at=now, checkpoint_seq=3,
                  user_query=state["user_query"], skill_context={}, status="paused")
    locked = dict(record, final_report="Edited" if change == "report" else state["final_report"],
                  discussion_id="changed" if change == "question" else question["id"])

    @asynccontextmanager
    async def transaction():
        yield

    conn = SimpleNamespace(transaction=transaction, fetchrow=AsyncMock(side_effect=[record, locked]),
                           execute=AsyncMock(), fetch=AsyncMock(return_value=[]))

    @asynccontextmanager
    async def acquire():
        yield conn

    monkeypatch.setattr(research, "get_db_pool", AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    monkeypatch.setattr("app.source_lifecycle.current_synthesis_state", AsyncMock(side_effect=lambda s:s))
    monkeypatch.setattr("app.research_context.analysis_input_matches", lambda *a,**kw:True)
    monkeypatch.setattr("app.planning_control.rebind_checkpoint_plan", lambda *a,**kw:None)
    enqueue = AsyncMock()
    monkeypatch.setattr("app.research_jobs.enqueue", enqueue)
    monkeypatch.setattr(research, "get_sse_manager", lambda:SimpleNamespace(begin_run=AsyncMock()))
    payload = research.EvidenceReply(execution_id=current, discussion_id=question["id"], reply="Focus on one switch")
    request = research.resume_research_report("task", None, research.Principal("owner", "reader", "session"), payload)
    if change != "none":
        with pytest.raises(HTTPException) as error:
            await request
        assert error.value.status_code == 409 and error.value.detail == "evidence_question_changed"
        enqueue.assert_not_awaited()
    else:
        response = await request
        updated = enqueue.await_args.kwargs["resume_state"]
        assert response["execution_id"] != current
        assert updated["session"]["quality_revision_reply"] == payload.reply
        assert updated["session"]["evidence_dialogue"][-1]["claim_ids"] == ["claim:1"]
        assert updated["collected_evidence"] == state["collected_evidence"]
        assert "evidence_discussion" not in updated["review_status"]
