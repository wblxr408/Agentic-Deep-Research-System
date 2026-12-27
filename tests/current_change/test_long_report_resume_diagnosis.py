"""Long-report recovery actions as seen by the result API consumer."""
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.api import research
from app.long_report import POLICY


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", ["ready", "attempt_used", "pending_approval", "stale", "blocked"])
async def test_unbound_note_exposes_only_an_available_report_continuation(monkeypatch, condition):
    execution = str(uuid4())
    task = str(uuid4())
    review = {
        "reason": "report_contract_invalid", "last_error_category": "report_contract_invalid",
        "recovery_reason": "long_report_unbound_note", "retryable": True,
        "output_stage": "report", "report_payload_kind": "partial_response",
        "runtime_status": "retryable_failed", "budget_state": {"unlimited": True},
        "pending_approval_count": int(condition == "pending_approval"),
        "report_binding": {"execution_id": execution if condition != "stale" else str(uuid4()),
                           "plan_version": "p", "retained_evidence_version": "retained"},
        "plan_manifest": {"plan_version": "p"},
        "organization_result": {"report_context": {
            "version": POLICY, "completed_batches": 5, "total_batches": 15,
            "selected_sources": 40, "total_sources": 120, "reused_batches": 0,
        }},
    }
    if condition == "blocked":
        review["budget_state"] = {"max_total_tokens": 200, "used_total_tokens": 200}
    root = {"execution_id": execution, "report_resume_attempts": int(condition == "attempt_used")}
    row = {"id": task, "execution_id": execution, "status": "failed", "user_query": "Compare publications",
           "analysis_workflow": {"status": "completed", "schema_version": "adrs-analysis-questions-v2"},
           "report_resume_attempts": root["report_resume_attempts"], "root_session": root,
           "review_status": review, "created_at": datetime.now(UTC), "completed_at": None,
           "final_report": "", "agent_trace": [], "citations": []}

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(transaction=transaction, fetchrow=AsyncMock(return_value=row), fetch=AsyncMock(return_value=[]))

    monkeypatch.setattr(research, "get_db_pool", AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    monkeypatch.setattr("app.research_jobs.reconcile", AsyncMock())
    result = await research.get_research_result(task, SimpleNamespace(id=str(uuid4())))
    expected = condition == "ready"
    assert result["report_recovery_available"] is expected
    continuation = result["pause_diagnosis"]["continuation"]
    assert continuation["resumable"] is expected
    assert continuation["endpoint"] == ("/report/resume" if expected else None)
    assert result["long_report_progress"]["completed_batches"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", [
    "ready", "missing_sections", "wrong_input", "stale_sources", "stale_report", "attempt_used",
    "module", "not_reviewed", "incomplete", "unauthorized", "pending", "active", "budget",
])
async def test_final_revision_offers_only_bound_long_report_rewrite(monkeypatch, condition):
    from app.db.report_delivery import candidate_input_binding, report_binding
    from app.research_delivery import report_digest

    execution, task, owner = (str(uuid4()) for _ in range(3))
    root = {"owner_id": owner, "session_id": task, "execution_id": execution,
            "report_resume_attempts": int(condition == "attempt_used")}
    workflow = {"status": "completed", "schema_version": "adrs-analysis-questions-v2", "binding": "analysis"}
    progress = {"version": POLICY, "completed_batches": 1, "total_batches": 1, "selected_sources": 5,
                "total_sources": 5, "reused_batches": 0}
    organization = {"report_context": progress}
    state = {"task_id": task, "session": root, "plan_manifest": {"plan_version": "plan"},
             "user_query": "Compare RDMA latency", "analysis_workflow": workflow, "analysis": "Effects varied",
             "organization_result": organization, "status": "paused", "runtime_status": "report_paused",
             "collected_evidence": [{"content": "The baseline was 7 ms."}], "skill_context": {},
             "final_report": "Effects varied under different loads [citation:1]."}
    binding = report_binding(state)
    section = {"stage": "writing_section:long-reading-1", "binding": binding, "execution_id": execution,
               "input_binding": candidate_input_binding(state), "report_context": {"section_input_id": "part"},
               "raw_model_response": '{"notes":[]}'}
    organization["report_section_drafts"] = {"long-reading-1": section} if condition != "missing_sections" else {}
    audit = {"needs_review": condition != "not_reviewed", "audit_incomplete": condition == "incomplete",
             "budget_incomplete": False, "report_sha256": report_digest(state["final_report"]),
             "revision_requests": [{"text": "Effects varied", "reason": "Check workload"}]}
    budget = {"unlimited": True} if condition != "budget" else {"max_total_tokens": 10, "used_total_tokens": 10}
    review = {"reason": "final_report_needs_revision", "runtime_status": "report_paused",
              "last_error_category": "report_quality", "output_stage": "report", "report_payload_kind": "report",
              "organization_result": organization, "report_binding": binding, "plan_manifest": state["plan_manifest"],
              "pending_approval_count": int(condition == "pending"), "budget_state": budget, "final_report_audit": audit}
    state["review_status"] = review
    if condition == "wrong_input":
        state["analysis"] = "Updated analysis"
    if condition == "stale_sources":
        state["collected_evidence"][0]["content"] = "This material changed."
    if condition == "stale_report":
        state["final_report"] = "Owner edit"
    if condition == "module":
        organization["module_report"] = {"reading_structure": True}
    if condition == "unauthorized":
        root["owner_id"] = str(uuid4())
    row = {"id": task, "execution_id": execution, "status": "paused", "user_query": state["user_query"],
           "analysis_workflow": workflow, "report_resume_attempts": root["report_resume_attempts"],
           "root_session": root, "review_status": review, "report_revision_state": state,
           "created_at": datetime.now(UTC), "completed_at": None, "durable_execution_active": condition == "active",
           "final_report": state["final_report"], "agent_trace": [], "citations": [], "skill_context": {}}

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(transaction=transaction, fetchrow=AsyncMock(return_value=row), fetch=AsyncMock(return_value=[]))

    monkeypatch.setattr(research, "get_db_pool", AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    monkeypatch.setattr("app.research_jobs.reconcile", AsyncMock())
    result = await research.get_research_result(task, research.Principal(owner, "owner", "session"))
    ready = condition == "ready"
    assert result["report_recovery_available"] is ready
    assert result["pause_diagnosis"]["continuation"]["endpoint"] == ("/report/resume" if ready else None)
    assert result["pause_diagnosis"]["revision_count"] == 1
    assert not result["audit_recovery_available"]
