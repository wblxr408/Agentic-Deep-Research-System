"""New public-search interruption contracts for the seven-minute no-evidence case."""
import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app import research_interruption as recovery
from app.graph.compiler import _build_failure_memory, should_continue_dag
from app.graph.state import DAGDefinition, PlanNode, StepStatus, serialize_dag
from app.research_diagnostics import diagnose_stop


def retained():
    execution, task = str(uuid4()), str(uuid4())
    start = datetime.now(UTC) - timedelta(seconds=820)
    record = dict(execution_id=execution, status='paused', created_at=start,
                  last_heartbeat_at=datetime.now(UTC), durable_execution_active=False)
    budget = dict(max_total_tokens=60000, used_total_tokens=4132, max_tool_calls=12, used_tool_calls=6,
                  max_wall_clock_seconds=420, max_retries_per_tool=2)
    failed = PlanNode(node_type='search', node_id='search1', query='东南大学 AI 系统', status=StepStatus.FAILED,
                      last_error_category='administrator_required', terminal_failure=True, retry_count=1, max_retries=2)
    attempts = [dict(channel='web', backend=backend, error_category=error, call_count=count, status='failed')
                for backend,error,count in [('duckduckgo','access_denied',1),('bing-rss','irrelevant_results',1),
                                            ('exa-mcp','administrator_required',0)]]
    state = dict(status='paused', task_id=task, created_at=start.isoformat(), runtime_status='report_paused',
                 session=dict(owner_id='reader', session_id=task, execution_id=execution),
                 plan_manifest=dict(execution_id=execution, task_id=task, revision=1),
                 dag=serialize_dag(DAGDefinition(dag_name='public discovery', nodes=[failed])),
                 review_status=dict(reason='no_evidence', evidence_count=0), budget_state=budget,
                 guardrail_decision={'enabled_tools':['search']}, current_executing_nodes=['search1'],
                 node_outcomes=[dict(node_id='search1', status='terminal_error', tool_call_id='c1')],
                 tool_histories=[dict(agent_type='search', tool_calls=[dict(call_id='c1', tool_name='execute_search',
                       status='error', safety_json={'channel_attempts':attempts})])],
                 failure_memory={'records':[dict(query=failed.query, node_type='search', repeat_blocked=True)],
                                 'repeat_blocked_nodes':['search1']})
    return record, state, budget


def test_diagnosis_uses_provider_attempts_instead_of_guessing_analysis_failure():
    _, state, budget = retained()
    diagnosis = diagnose_stop(state)
    assert diagnosis['action'] == 'budget'
    assert diagnosis['diagnosis_complete'] and diagnosis['remaining_tokens'] == 55868
    assert {row['backend']:row['calls'] for row in diagnosis['findings']} == {
        'duckduckgo':1, 'bing-rss':1, 'exa-mcp':0}
    budget.update(max_wall_clock_seconds=3600)
    assert diagnose_stop(state)['action'] == 'resume'


def test_explicit_extension_reopens_failed_search_once_with_original_usage():
    record, state, budget = retained()
    assert recovery.acquisition_resume_node(record, state, budget) is None
    budget.update(max_wall_clock_seconds=3600, budget_revision=1)
    assert recovery.acquisition_resume_node(record, state, budget) == 'dag_executor'
    recovery.prepare_budget_checkpoint(state)
    assert state['dag']['nodes'][0]['status'] == 'pending'
    assert state['dag']['nodes'][0]['retry_count'] == 1
    assert should_continue_dag(state) == 'continue'
    assert not state['failure_memory']['repeat_blocked_nodes']
    assert state['budget_state']['used_tool_calls'] == 6 and len(state['tool_histories']) == 1
    assert state['session']['search_repair_attempts'] == 1
    assert recovery.acquisition_resume_node(record, state, budget) is None


def test_expired_checkpoint_resumes_unfinished_nodes_only_after_extension():
    record, state, budget = retained()
    state['status'] = record['status'] = 'failed'
    state['review_status'] = {'workflow_failure':{'category':'execution_deadline_expired',
                                                 'execution_id':record['execution_id']}}
    state['dag']['nodes'][0].update(status='pending', retry_count=0, terminal_failure=False, last_error_category=None)
    state['dag']['nodes'].append(dict(node_type='browser', node_id='read', status='done'))
    state['completed_nodes'] = ['read']
    budget.update(max_wall_clock_seconds=3600, budget_revision=1)
    assert recovery.acquisition_resume_node(record, state, budget) == 'dag_executor'
    recovery.prepare_budget_checkpoint(state)
    assert state['completed_nodes'] == ['read']
    assert state['dag']['nodes'][1]['status'] == 'done'
    for key in ('durable_execution_active', 'pending_approvals', 'reserved_inflight_tool_calls'):
        holder = record if key == 'durable_execution_active' else state if key == 'pending_approvals' else budget
        holder[key] = True
        assert recovery.acquisition_resume_node(record, state, budget) is None
        del holder[key]


def test_owner_can_remove_an_exhausted_cost_limit_without_erasing_cost():
    record,state,budget=retained()
    state['review_status']={'reason':'cost_limit'}
    state['dag']['nodes'][0].update(status='skipped',last_error_category='budget_exceeded')
    budget.update(used_cost_usd=0.5, max_cost_usd=0.5, hard_stop_reason='cost_limit')
    assert recovery.acquisition_resume_node(record,state,budget) is None
    from app.research_limits import selected_budget
    state['budget_state']=selected_budget(budget,None)
    state['budget_state']['hard_stop_reason']=None
    assert recovery.acquisition_resume_node(record,state,state['budget_state'])=='dag_executor'
    assert state['budget_state']['used_cost_usd']==0.5


def test_crossref_discovery_with_hyphenated_topic_gets_a_primary_read_before_news():
    from app.discovery_handoff import extend_reads
    from app.graph.state import Evidence
    _,state,_=retained()
    state.update(user_query='东南大学 AI 系统', status='running')
    state['plan_manifest']['plan_version']='v1'
    state['query_understanding']={'research_strategy':{'source_followup':{
        'version':'adrs-discovery-handoff-v5', 'topic_gate':'distinctive_literal_v1',
        'linked_document_gate':'direct_topic_or_same_work_v1','topic_terms':['ai','系统','东南'],
        'work_selection':'distinct_primary_works_v1'}}}
    state['dag']['nodes'][0].update(status='done')
    dag=DAGDefinition.model_validate(state['dag'])
    doi='https://doi.org/10.1234/dataset'
    records=[('google-news-rss','东南大学 AI 系统团队论文','https://news.google.com/rss/articles/1'),
             ('crossref','AI-Based Systems',doi),
             ('crossref','A series of chairs','https://doi.org/10.1234/unrelated')]
    state['collected_evidence']=[Evidence(content=title,source_url=url,source_title=title,collected_by='search',
        source_backend=backend,source_channel='web',acquisition={'coverage':'discovery_only'}).model_dump()
        for backend,title,url in records]
    _,_,reads=extend_reads(state,dag,remaining_calls=3,remaining_seconds=90,allowed_tools={'browser'})
    assert reads[0]['query']==doi and reads[0]['source_role']=='work'
    assert len(reads)==2


def test_retry_after_is_preserved_across_a_scheduler_pass_and_cannot_exceed_deadline():
    _, state, budget = retained()
    node = state['dag']['nodes'][0]
    node.update(last_error_category='upstream_429', terminal_failure=False)
    state['tool_histories'][0]['tool_calls'][0]['safety_json']['channel_attempts'] = [
        dict(backend='bing-rss', channel='web', error_category='rate_limited', call_count=1,
             diagnostics={'http_status':429, 'retry_after_seconds':32})]
    dag = DAGDefinition.model_validate(state['dag'])
    budget.update(max_wall_clock_seconds=3600, elapsed_wall_clock_seconds=820)
    state['failure_memory'] = _build_failure_memory(state, dag)
    first = state['failure_memory']['records'][0]
    assert first['backoff_seconds'] >= 32
    assert _build_failure_memory(state, dag)['records'][0]['next_retry_at'] == first['next_retry_at']
    budget.update(max_wall_clock_seconds=830)
    assert should_continue_dag(state) == 'analyst'


def test_three_request_grant_follows_redirects_before_reserving_optional_rendering(monkeypatch):
    from types import SimpleNamespace
    from app.channels.execution import HttpReader, PublicResponse
    from app.channels.models import ChannelError
    from app.external_evidence import collect_public_source, VERSION

    def redirect_chain(self,url,*,timeout,max_bytes,on_request):
        for _ in range(3):
            on_request()
        return PublicResponse('https://example.org/article',200,{'content-type':'text/plain'},b'Paper abstract.')

    monkeypatch.setattr(HttpReader,'read',redirect_chain)
    policy={'external_evidence':{'version':VERSION,'read_recovery_policy':'bounded_public_read_v1'}}
    def read(max_calls):
        return collect_public_source('https://doi.org/10.1234/example',None,policy,SimpleNamespace(),
                                     owner_id=None,max_calls=max_calls,timeout_seconds=30)
    with pytest.raises(ChannelError) as stopped:
        read(2)
    assert stopped.value.network_call_count==2
    result=read(3)[0]
    assert result.acquisition['network_call_count']==3 and result.url=='https://example.org/article'


def test_unlimited_page_can_resolve_then_render_a_two_hop_link_with_assets():
    from app.tool_handoff import prepare_handoffs
    from app.research_limits import selected_budget
    _,state,budget=retained()
    state['plan_manifest']['plan_version']='v1'
    state['budget_state']=selected_budget(dict(budget,budget_policy_version=4),None)
    dag=DAGDefinition(dag_name='published studies',nodes=[PlanNode(node_type='browser',node_id='page',
        query='https://doi.org/10.1234/example')])
    grant=prepare_handoffs(state,dag,['page'],32,90)['page']
    # Two requests to try a source, two to render it and one extra for its script.
    assert 5 <= grant['call_allowance'] <= 32
    assert prepare_handoffs(state,dag,['page'],2,90)['page']['call_allowance']==2


def test_empty_render_does_not_claim_a_successful_read_or_trigger_a_dependency(monkeypatch):
    from app.graph.compiler import browser_node
    from app.graph.state import BrowserResult
    from app import external_evidence
    _,state,budget=retained()
    state.update(user_query='AI systems',guardrail_decision={'enabled_tools':['browser']})
    budget.update(max_wall_clock_seconds=3600)
    state['dag']['nodes'][0].update(node_type='browser',query='https://example.org/paper',
        status='pending',last_error_category=None,retry_count=0,terminal_failure=False)
    def empty(url, config, understanding, agent, **options):
        agent.last_channel_attempts=[dict(channel='web',backend='public-browser',status='success',
                                          call_count=4,result_count=1)]
        return [BrowserResult(url=url,title='Publisher',extracted_content='   ')]
    monkeypatch.setattr(external_evidence,'collect_public_source',empty)
    result=browser_node(state)
    outcome=result['node_outcomes'][0]
    assert outcome['status']=='terminal_error' and outcome['error_category']=='empty_content'
    assert not result['collected_evidence'] and not outcome.get('result_count')
    attempt=result['tool_histories'][0]['tool_calls'][0]['safety_json']['channel_attempts'][0]
    assert attempt['status']=='failed' and attempt['result_count']==0 and attempt['call_count']==4


@pytest.mark.parametrize(('http_status','cause','expected_status','expected_error'), [
    (429, 'rate_limited', 'retryable_error', 'upstream_429'),
    (503, 'upstream_error', 'retryable_error', 'upstream_5xx'),
    (403, 'access_denied', 'terminal_error', 'access_denied'),
    (400, 'upstream_error', 'terminal_error', 'unsupported_input'),
])
def test_real_search_failure_governs_dispatch_even_if_last_provider_was_unavailable(
        monkeypatch, http_status, cause, expected_status, expected_error):
    from app.agents.search import SearchAgent
    from app.graph.compiler import search_node
    _, state, budget = retained()
    state.update(user_query='东南大学 AI 系统', created_at=datetime.now(UTC).replace(tzinfo=None).isoformat())
    state['dag']['nodes'][0].update(status='pending', retry_count=0, terminal_failure=False)

    def unavailable(self, *args, **kwargs):
        self.last_channel_attempts = [
            dict(channel='web', backend='bing-rss', error_category=cause, call_count=1,
                 diagnostics={'http_status':http_status}),
            dict(channel='web', backend='exa-mcp', error_category='administrator_required', call_count=0)]
        self.last_fusion = {}
        return []

    monkeypatch.setattr(SearchAgent, 'execute_search', unavailable)
    outcome = search_node(state)['node_outcomes'][0]
    assert (outcome['status'], outcome['error_category']) == (expected_status, expected_error)


@pytest.mark.asyncio
async def test_child_timeout_does_not_consume_the_whole_job_deadline(monkeypatch):
    from app import research_worker
    from app.api import research
    from app.db import connection, execution_control
    import app.skills
    from unittest.mock import AsyncMock
    execution, owner, task = (str(uuid4()) for _ in range(3))
    root = dict(created_at=datetime.now(UTC), status='running', execution_id=execution, review_status={})
    args = dict(owner_id=owner, session_id=task, execution_id=execution)
    db = AsyncMock()
    db.fetchrow.side_effect = [dict(**args, payload=args), root]
    from contextlib import nullcontext
    db.transaction = lambda: nullcontext()
    pool = AsyncMock()
    pool.acquire = lambda: nullcontext(db)
    monkeypatch.setattr(connection, 'init_db', AsyncMock(return_value=pool))
    monkeypatch.setattr(connection, 'close_db', AsyncMock())
    failure = AsyncMock()
    monkeypatch.setattr(execution_control, 'persist_workflow_failure', failure)
    monkeypatch.setattr(app.skills, 'get_skill_registry', lambda: AsyncMock())
    monkeypatch.setattr(research, 'run_research_workflow', AsyncMock(side_effect=asyncio.TimeoutError()))
    await research_worker.execute(execution, 'claim')
    assert failure.await_args.args[-1] == 'execution_interrupted'
