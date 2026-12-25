"""Owner continuation of an audited, single-pass publication report."""

from contextlib import nullcontext
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api import research
from app.db.report_delivery import report_binding
from app.security.auth import Principal


@pytest.fixture
def retained(monkeypatch):
    owner = Principal(str(uuid4()), 'researcher', 'session')
    sid, execution_id = str(uuid4()), str(uuid4())
    now = datetime.now(UTC)
    budget = dict(unlimited=True, used_total_tokens=3200, used_cost_usd=0.4)
    url = 'https://example.org/paper'
    evidence = [
        dict(evidence_id='lead', source_backend='openalex', source_url=url, content='Paper',
             acquisition={'coverage': 'discovery_only'}),
        dict(evidence_id='paper', source_backend='pinned-http', source_url=url, content='Latency fell.',
             acquisition={'coverage': 'full_text', 'requested_url': url}),
    ]
    citations = [dict(citation_id=f'{sid}:{n}', source_url=url, locator={'evidence_id': e['evidence_id']})
                 for n, e in enumerate(evidence, 1)]
    root = dict(owner_id=owner.id, session_id=sid, execution_id=execution_id, output_length='medium')
    state = dict(task_id=sid, session=root, status='paused', runtime_status='report_paused',
                 user_query='东南大学的推理优化研究', output_length='medium', created_at=now.isoformat(),
                 budget_state=budget, skill_context={}, analysis='Latency fell.',
                 plan_manifest=dict(task_id=sid, execution_id=execution_id, plan_version='plan-a'),
                 final_report='Latency fell [2]. Cost fell.', citations=citations, collected_evidence=evidence)
    audit = dict(needs_review=True, audit_incomplete=False, budget_incomplete=False,
                 supported_claims=1, total_claims=2,
                 claims=[dict(status='supported', text='Latency fell.', citation_ids=[citations[1]['citation_id']]),
                         dict(status='missing_citation', text='Cost fell.')])
    state['review_status'] = dict(report_binding=report_binding(state), reason='final_report_needs_revision',
                                  output_stage='report', report_payload_kind='report', budget_state=budget,
                                  final_report_audit=audit, runtime_status='report_paused')
    row = dict(id=sid, execution_id=execution_id, status='paused', user_query=state['user_query'],
               skill_context={}, created_at=now, completed_at=None, final_report=state['final_report'],
               citations=deepcopy(citations), review_status=deepcopy(state['review_status']), agent_trace=[],
               state_snapshot_json=state, publication_state=state, root_session=root, checkpoint_seq=3,
               durable_execution_active=False)
    conn = SimpleNamespace(fetchrow=AsyncMock(return_value=row), fetch=AsyncMock(return_value=[]),
                           execute=AsyncMock(), transaction=nullcontext)
    pool = SimpleNamespace(acquire=lambda: nullcontext(conn))
    enqueue = AsyncMock()
    monkeypatch.setattr(research, 'get_db_pool', AsyncMock(return_value=pool))
    monkeypatch.setattr(research, 'get_sse_manager', lambda: SimpleNamespace(begin_run=AsyncMock()))
    monkeypatch.setattr('app.research_jobs.reconcile', AsyncMock())
    monkeypatch.setattr('app.research_jobs.enqueue', enqueue)
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state', AsyncMock(return_value=state))
    monkeypatch.setattr('app.graph.compiler._build_budget_state', lambda _: deepcopy(budget))
    monkeypatch.setattr('app.graph.compiler._stage_model_budget',
                        lambda *_: SimpleNamespace(available=lambda _: 5000, deadline=None))
    settlement = AsyncMock(return_value=deepcopy(budget))
    monkeypatch.setattr('app.db.execution_control.receipt_budget', settlement)
    return SimpleNamespace(owner=owner, sid=sid, state=state, row=row, enqueue=enqueue, conn=conn,
                           settlement=settlement)


@pytest.mark.asyncio
async def test_offer_bound_single_pass_report_and_resume_at_audit(retained):
    case = retained
    result = await research.get_research_result(case.sid, case.owner)
    assert result.get('publication_finalization_available') is True
    assert 'publication_state' not in result
    resumed = await research._resume_retained_synthesis(case.sid, None, case.owner, stage='supported')
    case.enqueue.assert_awaited_once()
    job = case.enqueue.await_args.kwargs
    checkpoint = job['resume_state']
    assert resumed['execution_id'] == job['execution_id'] != case.row['execution_id']
    assert job['resume_at'] == 'report_resume'
    assert checkpoint['session']['audit_resume_mode'] and checkpoint['session']['supported_finalization_mode']
    assert checkpoint['session']['supported_finalization_attempts'] == 1
    assert not checkpoint.get('analysis_workflow')
    for key in ('final_report', 'citations', 'analysis', 'collected_evidence'):
        assert checkpoint[key] == case.state[key]


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['report', 'evidence', 'attempt', 'lease', 'permissions', 'budget', 'checkpoint'])
async def test_unsafe_publication_continuation_never_dispatches(retained, change):
    case = retained
    if change == 'report':
        case.row['final_report'] = 'Updated report'
    elif change == 'evidence':
        case.state['collected_evidence'][1]['content'] = 'Different findings.'
    elif change == 'attempt':
        case.state['session']['supported_finalization_attempts'] = 1
    elif change == 'lease':
        case.row['durable_execution_active'] = True
    elif change == 'permissions':
        case.state['pending_approvals'] = [{'status': 'pending'}]
    elif change == 'budget':
        case.settlement.return_value.update(max_cost_usd=0.4)
    elif change == 'checkpoint':
        case.conn.fetchrow.side_effect = [case.row, {**case.row, 'checkpoint_seq': 4}]
    if change not in {'budget', 'checkpoint'}:
        result = await research.get_research_result(case.sid, case.owner)
        assert result.get('publication_finalization_available') is False
    with pytest.raises(HTTPException) as error:
        await research._resume_retained_synthesis(case.sid, None, case.owner, stage='supported')
    assert error.value.status_code == 409
    if change in {'budget', 'checkpoint'}:
        assert error.value.detail == ('supported_original_allowance_exhausted' if change == 'budget'
                                      else 'supported_checkpoint_changed')
    case.enqueue.assert_not_awaited()
    case.conn.execute.assert_not_awaited()
