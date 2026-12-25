from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app.api import research
from app.db.report_delivery import candidate_input_binding, report_binding
from app.query_understanding import identity


def checkpoint(monkeypatch, *, stopped, late_receipt=None):
    owner, session, execution = (str(uuid4()) for _ in range(3))
    old_raw, new_raw = 'original structured draft', 'edited structured draft'
    round_record = {'round': 2, 'status': 'running', 'input_report_id': identity(old_raw),
                    'input_review_binding': 'original review', 'failed_checks': ['depth']}
    original = {'raw_model_response': old_raw, 'reading_structure': {'main_markdown': 'Original', 'appendix_markdown': ''},
                'reader_repair_rounds': [round_record]}
    edited = {'raw_model_response': new_raw, 'reading_structure': {'main_markdown': 'Edited', 'appendix_markdown': ''},
              'reader_repair_rounds': [{**round_record, 'status': 'awaiting_review',
                                        'candidate_report_id': identity(new_raw)}]}
    created = datetime.now(timezone.utc)
    state = {'task_id': session, 'user_query': 'research question', 'analysis': 'retained analysis',
             'created_at': created.isoformat(), 'status': 'paused', 'runtime_status': 'report_paused',
             'session': {'session_id': session, 'owner_id': owner, 'execution_id': execution,
                         'reader_revision_attempts': 0 if stopped else 3},
             'analysis_workflow': {'status': 'completed', 'schema_version': 'adrs-analysis-questions-v2'},
             'organization_research': {'reader_repair_progress_policy': 'adrs-reader-reviewed-progress-v1'},
             'final_report': 'Original', 'citations': [], 'collected_evidence': [], 'skill_context': {},
             'organization_result': {'module_report': original},
             'budget_state': {'max_total_tokens': 100000, 'max_wall_clock_seconds': 3600}}
    state['review_status'] = {'reason': 'reader_quality_needs_revision', 'report_binding': report_binding(state),
                              'final_report_audit': {'needs_review': False, 'audit_model': 'test-model',
                                                     'module_contract': original}}
    if stopped:
        round_record.update(status='reviewed', stop_reason='reader_revision_no_progress')
    else:
        state['organization_result']['report_candidate_draft'] = {
            'binding': report_binding(state), 'input_binding': candidate_input_binding(state),
            'execution_id': execution, 'review_status': 'not_reviewed', 'model': 'test-model',
            'module_report': edited, 'raw_model_response': new_raw, 'citations': [],
            'content': 'Edited', 'stage': 'structural_revision_before_audit'}
    row = {'status': 'paused', 'execution_id': execution, 'state_snapshot_json': state,
           'user_query': state['user_query'], 'skill_context': None, 'created_at': created,
           'checkpoint_seq': 11}
    conn = AsyncMock()
    conn.fetchrow.return_value = row
    conn.fetch.side_effect = lambda query, *args: (
        [{'payload': late_receipt}] if late_receipt and 'research_model_receipts' in query else [])

    @asynccontextmanager
    async def acquire():
        yield conn

    conn.transaction = acquire
    monkeypatch.setattr(research, 'get_db_pool', AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state', AsyncMock(return_value=state))
    monkeypatch.setattr('app.research_context.analysis_input_matches', lambda *args: True)
    monkeypatch.setattr('app.planning_control.rebind_checkpoint_plan', lambda *args: None)
    monkeypatch.setattr(research, 'get_sse_manager', lambda: SimpleNamespace(begin_run=AsyncMock()))
    enqueue = AsyncMock()
    monkeypatch.setattr('app.research_jobs.enqueue', enqueue)
    return session, SimpleNamespace(id=owner), enqueue


@pytest.mark.asyncio
async def test_clicking_reader_revision_after_no_progress_keeps_execution_stopped(monkeypatch):
    session, principal, enqueue = checkpoint(monkeypatch, stopped=True)
    with pytest.raises(HTTPException) as error:
        await research.revise_research_for_reader(session, None, principal)
    assert error.value.status_code == 409
    assert error.value.detail == 'reader_revision_no_progress'
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_interrupted_editor_resumes_latest_candidate_for_fact_review_after_prior_resumes(monkeypatch):
    session, principal, enqueue = checkpoint(monkeypatch, stopped=False)
    result = await research.revise_research_for_reader(session, None, principal)
    assert result['resumed']
    state = enqueue.await_args.kwargs['resume_state']
    assert state['final_report'] == 'Edited'
    assert state['organization_result']['module_report']['raw_model_response'] == 'edited structured draft'
    assert state['review_status']['final_report_audit'].get('needs_review', True)
    assert state['session']['reader_revision_mode'] is False


@pytest.mark.asyncio
async def test_reader_cannot_replace_execution_with_a_new_unsettled_charge(monkeypatch):
    session, principal, enqueue = checkpoint(monkeypatch, stopped=False, late_receipt={
        'call_id': 'editor-call', 'content_unit_id': 'reader-revision:paid-operation',
        'status': 'inflight', 'reserved_tokens': 4096})
    with pytest.raises(HTTPException) as error:
        await research.revise_research_for_reader(session, None, principal)
    assert error.value.detail == 'reader_receipts_pending'
    enqueue.assert_not_awaited()
