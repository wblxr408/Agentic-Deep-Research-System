"""An owner's response to a retained report question must schedule real, bounded acquisition."""
from copy import deepcopy
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import research
from app.data_governance import freeze_policy
from app.db.report_delivery import candidate_input_binding, report_binding
from app.discovery_handoff import TRANSPORT_VERSION
from app.evidence_discussion import evidence_question
from app.graph import compiler
from app.graph.state import DAGDefinition, PlanNode, StepStatus, deserialize_dag, serialize_dag
from app.long_report import POLICY
from app.research_delivery import report_digest
from app.security.auth import Principal

QUERY = 'switch buffer queue depth measurements'
EXTRA = 'switch buffer queue depth measurements comparison'
URL = 'https://example.org/measurements'


def evidence(key, *, lead=False):
    return dict(evidence_id=key, source_url=f'https://example.org/{key}', source_title=EXTRA,
                content=(EXTRA + ' ') * 10, source_type='web', source_channel='web',
                collected_by='search', source_backend='duckduckgo' if lead else 'pinned-http',
                acquisition=dict(format='search_snippet' if lead else 'wide_web_page',
                                 coverage='discovery_only' if lead else 'full_text'))


@pytest.fixture
def checkpoint(monkeypatch):
    owner, task, execution = map(str, (uuid4(), uuid4(), uuid4()))
    previous = PlanNode(node_id='first', node_type='search', query=QUERY, status=StepStatus.DONE)
    dag = DAGDefinition(dag_name='retained', nodes=[previous])
    started = datetime.now(UTC).replace(tzinfo=None)
    budget = dict(unlimited=True, used_total_tokens=3456, used_cost_usd=0, used_tool_calls=0)
    review = dict(reason='final_report_needs_revision', budget_state=budget, report_version_id='old-version',
                  output_stage='report', report_payload_kind='report',
                  pause_diagnosis={'action': 'discuss'}, final_report_audit={'needs_review': True})
    state = dict(task_id=task, user_query=QUERY, created_at=started.isoformat(), status='paused',
                 runtime_status='report_paused', session=dict(owner_id=owner, session_id=task, execution_id=execution,
                 channels=['web'], total_tokens=3456, report_candidate_resume=True),
                 dag=serialize_dag(dag), plan_manifest=dict(task_id=task, execution_id=execution, plan_version='old', strategy='hybrid',
                 steps=[dict(node_id='first')]), completed_nodes=['first'], budget_state=budget,
                 guardrail_decision={'enabled_tools': ['search', 'browser']}, query_understanding={
                     'scope_contract': {'tier': 'deep_web', 'target_fetched_pages': 1, 'max_sources': 1},
                     'data_governance': freeze_policy(QUERY, {'input_class':'public'}, {'channels':['web']}, None, {}),
                     'research_strategy': {'source_followup': {'version': TRANSPORT_VERSION, 'max_sources': 1}}},
                 analysis='results', analysis_workflow={'status':'completed','schema_version':'adrs-analysis-questions-v2'},
                 final_report='old text',
                 citations=[{'citation_id':1}], verification={'old':True}, review_status=review,
                 organization_result={'report_context':dict(version=POLICY, selected_sources=1, total_sources=1,
                                            completed_batches=1, total_batches=1, reused_batches=0)},
                 crawl_telemetry={'target_reached':True, 'swept_plan_version':'old'},
                 collected_evidence=[evidence('a'), evidence('old-lead', lead=True)],
                 accepted_tool_operations={'op1': {'node_id':'first', 'evidence_ids':['a','old-lead']}})
    review['report_binding'] = report_binding(state)
    state['organization_result']['report_section_drafts'] = {'long-reading-1': {
        'stage':'writing_section:long-reading-1', 'binding':review['report_binding'], 'execution_id':execution,
        'input_binding':candidate_input_binding(state), 'report_context':{'section_input_id':'part'},
        'raw_model_response':'{"notes":[]}'}}
    review['final_report_audit'].update(audit_incomplete=False, budget_incomplete=False,
        report_sha256=report_digest(state['final_report']),
        claims=[{'claim_id':'claim:2','text':state['final_report'],'status':'unsupported'}])
    question = evidence_question(state)
    review['evidence_discussion'] = question
    record = dict(status='paused', execution_id=execution, created_at=started, review_status=review, total_tokens=3456,
                  final_report=state['final_report'], discussion_id=question['id'],
                  total_cost_usd=0, state_snapshot_json=state, checkpoint_seq=5, durable_execution_active=False,
                  explicit_source_cap=None)
    conn = MagicMock()
    conn.fetchrow = AsyncMock(side_effect=lambda *args: deepcopy(record))
    conn.fetchval = AsyncMock(return_value=False)
    conn.execute = AsyncMock()
    pool = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    enqueue = AsyncMock()
    monkeypatch.setattr(research, 'get_db_pool', AsyncMock(return_value=pool))
    monkeypatch.setattr(research, 'get_sse_manager', lambda: SimpleNamespace(begin_run=AsyncMock()))
    monkeypatch.setattr(research, 'receipt_budget', AsyncMock(side_effect=lambda *args: dict(args[-1])))
    monkeypatch.setattr('app.api.admin.is_kill_switch_active', lambda **kw: (False,None))
    monkeypatch.setattr('app.governance.runtime.verify_resume_invariants', AsyncMock(return_value={'ok':True}))
    monkeypatch.setattr('app.research_jobs.enqueue', enqueue)
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state', AsyncMock(side_effect=lambda x: x))
    async def answer(**fields):
        data = dict(request_id=uuid4(), execution_id=execution, discussion_id=question['id'])
        data.update(fields)
        return await research.resume_user_paused_research(task, research.UserResumeRequest(**data),
                                                        None, Principal(owner,'reader','session'))
    return SimpleNamespace(answer=answer, record=record, state=state, enqueue=enqueue, conn=conn)


@pytest.mark.asyncio
@pytest.mark.parametrize('fields,tool,action', [({'add_source_urls':[URL]}, 'browser','sources'),
                                                ({'search_query':EXTRA}, 'search','search')])
async def test_reply_schedules_just_the_answer_and_preserves_provenance(checkpoint, fields, tool, action, monkeypatch):
    response = await checkpoint.answer(**fields)
    state = checkpoint.enqueue.await_args.kwargs['resume_state']
    assert response['session_id'] == state['task_id'] and response['execution_id'] != checkpoint.record['execution_id']
    assert state['session']['user_resume_node'] == 'dag_executor'
    assert state['budget_state']['used_total_tokens'] == 3456
    assert state['session']['evidence_dialogue'][-1]['action'] == action
    assert state['session']['evidence_dialogue'][-1]['claim_ids'] == ['claim:2']
    assert 'evidence_discussion' not in state['review_status'] and 'pause_diagnosis' not in state['review_status']
    assert not state.get('analysis_workflow') and not state.get('final_report') and not state.get('citations')
    assert not state['session'].get('report_candidate_resume')
    assert not state['review_status'].get('final_report_audit')
    assert state['review_status'].get('previous_report_version_id') == 'old-version'
    assert not state['review_status'].get('report_version_id')
    change = state['plan_history'][-2]['adjustments'][0]
    assert change['added_source_count'] == (1 if action == 'sources' else 0)
    assert bool(change.get('search_added')) == (action == 'search')
    assert state['collected_evidence'] == checkpoint.state['collected_evidence']
    assert state['evidence_ledger']['events']['a']['execution_id'] == checkpoint.record['execution_id']
    scheduled = compiler.dag_executor_node(state)
    dag = deserialize_dag(scheduled['dag'])
    pending = [node for node in dag.nodes if node.node_id in scheduled['current_executing_nodes']]
    assert [(node.node_type,node.query) for node in pending] == [(tool, URL if tool=='browser' else EXTRA)]
    monkeypatch.setattr(compiler, 'current_execution', AsyncMock(return_value=True))

    async def receive(scheduled, pages):
        binding, = scheduled['tool_handoffs'].values()
        payload = dict(collected_evidence=pages, node_outcomes=[
            dict(node_id=binding['node_id'], status='success', result_count=len(pages))])
        result = await compiler.dag_results_aggregator({**state, **scheduled, 'tool_result_envelopes':{
            binding['operation_id']:dict(binding=binding, payload=payload, started=True,
                                         completed_at=datetime.now(UTC).isoformat())}})
        state.update({**result, 'collected_evidence':state['collected_evidence'] + result['collected_evidence']})

    if action == 'search':
        await receive(scheduled, [evidence('new-lead',lead=True)])
        assert compiler.should_continue_dag(state) == 'continue'
        scheduled = compiler.dag_executor_node(state)
        readers = [node.query for node in deserialize_dag(scheduled['dag']).nodes
                   if node.node_id in scheduled['current_executing_nodes']]
        assert readers == ['https://example.org/new-lead']
    await receive(scheduled, [dict(evidence('body'), source_url='https://example.org/new-lead' if action=='search' else URL)])
    assert compiler.should_continue_dag(state) == 'analyst'
    assert 'discussion_acquisition' not in state['session']
    assert state['collected_evidence'][-1]['evidence_id'] == 'body'


@pytest.mark.asyncio
@pytest.mark.parametrize('fields', [
    {'discussion_id':'changed','search_query':EXTRA}, {'search_query':QUERY}, {'search_query':'github:example'},
    {'add_source_urls':['https://127.0.0.1/private']}, {'search_query':EXTRA,'add_source_urls':[URL]},
    {'add_source_urls':[URL],'exclude_evidence_ids':['a']}, {'search_query':EXTRA,'discussion_id':None},
    {'search_query':EXTRA,'execution_id':str(uuid4())}, {'search_query':'   '},
])
async def test_stale_forbidden_and_ambiguous_replies_never_dispatch(checkpoint, fields):
    with pytest.raises((HTTPException, ValidationError)):
        await checkpoint.answer(**fields)
    checkpoint.enqueue.assert_not_awaited()
    checkpoint.conn.execute.assert_not_awaited()


def test_action_choices_distinguish_requested_cap_from_a_default_target(checkpoint):
    from app.query_understanding import DeliveryRequest, QueryOptions, interpret_query
    from app import research_source_adjustments
    state = checkpoint.state
    options = QueryOptions(scope_tier='deep_web', target_source_cap=1)
    parsed = interpret_query(QUERY, options, DeliveryRequest(), owner_id=state['session']['owner_id'],
                             organization=None, skill_context={}, request_limits={'channels':['web']})
    assert parsed['external_evidence'].get('explicit_source_cap') == 1
    assert set(research_source_adjustments.discussion_acquisition_actions(state)) == {'sources','search'}
    state['query_understanding']['external_evidence'] = parsed['external_evidence']
    assert research_source_adjustments.discussion_acquisition_actions(state) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('block', ['cap','active','permissions','budget','other_owner','skip','edited','changed_source',
                                    'newer_report','answered'])
async def test_acquisition_cannot_expand_or_race_the_root(checkpoint, block):
    if block == 'cap':
        checkpoint.record['explicit_source_cap'] = '1'
    elif block == 'active':
        checkpoint.record['durable_execution_active'] = True
    elif block == 'permissions':
        checkpoint.state['guardrail_decision']['enabled_tools'] = ['browser']
    elif block == 'budget':
        checkpoint.state['channel_call_allowance'] = 1
    elif block == 'other_owner':
        checkpoint.state['session']['owner_id'] = str(uuid4())
    elif block == 'skip':
        checkpoint.conn.fetchval.return_value = True
    elif block == 'edited':
        checkpoint.state['final_report'] = 'another report'
    elif block == 'changed_source':
        checkpoint.state['collected_evidence'][0]['content'] = 'different study'
    elif block == 'newer_report':
        checkpoint.record['final_report'] = 'a saved edit outside the original checkpoint'
    elif block == 'answered':
        checkpoint.record['discussion_id'] = None
    with pytest.raises(HTTPException):
        await checkpoint.answer(search_query=EXTRA)
    checkpoint.enqueue.assert_not_awaited()
    checkpoint.conn.execute.assert_not_awaited()
