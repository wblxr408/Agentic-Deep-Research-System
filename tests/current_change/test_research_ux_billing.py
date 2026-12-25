"""User outcomes for the quota rejection observed in the Agnes 2.5 Pro journey."""
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from openai import PermissionDeniedError

from app.api import research
from app.config import get_settings
from app.db.execution_control import persist_workflow_failure
from app.data_governance import freeze_policy
from app.graph.state import DAGDefinition, PlanNode, serialize_dag
from app.planning_control import PlanningPolicy, compile_plan
from app.query_understanding import QueryOptions
from app.security.auth import Principal


@asynccontextmanager
async def research_db(monkeypatch):
    conn = await asyncpg.connect(get_settings().database.url)
    transaction = conn.transaction()
    await transaction.start()
    owner_id, session_id, execution_id = (str(uuid4()) for _ in range(3))
    budget = {'max_total_tokens': 420000, 'used_total_tokens': 39661,
              'max_tool_calls': 96, 'max_wall_clock_seconds': 1200}
    try:
        await conn.execute("INSERT INTO auth_principals(id,username,password_hash) VALUES($1::uuid,$2,'!case')",
                           owner_id, 'agnes-ux-case-' + owner_id)

        @asynccontextmanager
        async def acquire():
            yield conn

        async def pool():
            return SimpleNamespace(acquire=acquire)

        monkeypatch.setattr(research, 'get_db_pool', pool)
        principal = Principal(id=owner_id, username='agnes-ux-case', auth_type='session')
        api = FastAPI()
        api.include_router(research.router)
        api.dependency_overrides[research.principal_dependency.dependency] = lambda: principal
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://local') as client:
            yield conn, client, dict(owner_id=owner_id, session_id=session_id, execution_id=execution_id), budget
    finally:
        await transaction.rollback()
        await conn.close()


async def insert_research(conn, binding, budget, *, status='running', workflow=None, failure=None):
    now = datetime.now(UTC).replace(tzinfo=None)
    review = {'budget_state': budget}
    if workflow:
        review.update(runtime_status='analysis_paused', reason=workflow['stop_reason'], output_stage='analyst')
    if failure:
        review.update(workflow_failure=failure, last_error_category=failure['category'])
    state = {'session': {**binding, 'checkpoint_seq': 7}, 'task_id': binding['session_id'],
             'status': status, 'created_at': now.isoformat(), 'budget_state': budget,
             'runtime_status': review.get('runtime_status', status), 'review_status': review}
    if workflow:
        state['analysis_workflow'] = workflow
    await conn.execute('''INSERT INTO research_sessions(id,owner_id,execution_id,user_query,status,created_at,review_status,total_tokens)
        VALUES($1::uuid,$2::uuid,$3::uuid,'Compare prefill and decoding',$4,$5,$6::jsonb,$7)''',
        binding['session_id'], binding['owner_id'], binding['execution_id'], status, now, json.dumps(review), budget['used_total_tokens'])
    await conn.execute('''INSERT INTO session_runtime_state(session_id,runtime_status,public_status,checkpoint_seq,state_snapshot_json)
        VALUES($1::uuid,$2,$3,7,$4::jsonb)''', binding['session_id'], state['runtime_status'], status, json.dumps(state))


async def test_planning_quota_rejection_tells_owner_to_resolve_billing(monkeypatch):
    async with research_db(monkeypatch) as case:
        await verify_planning_quota_rejection(*case)


async def test_pending_dispatch_is_visible_until_worker_claims_the_job(monkeypatch):
    async with research_db(monkeypatch) as (conn, client, binding, budget):
        await insert_research(conn, binding, budget)
        await conn.execute('''INSERT INTO research_execution_jobs(execution_id,session_id,owner_id,payload)
            VALUES($1::uuid,$2::uuid,$3::uuid,$4::jsonb)''', binding['execution_id'], binding['session_id'],
            binding['owner_id'], json.dumps({'query': 'Compare prefill and decoding', 'initial_budget': budget}))
        path = f"/api/v1/research/{binding['session_id']}"
        queued = (await client.get(path)).json()
        assert queued['dispatch_status'] == 'queued'

        await conn.execute('''UPDATE research_execution_jobs SET status='running',lease_until=NOW()+INTERVAL '30 seconds'
            WHERE execution_id=$1::uuid''', binding['execution_id'])
        claimed = (await client.get(path)).json()
        assert claimed['dispatch_status'] == 'running'


async def test_deep_preview_exposes_research_actions_and_respects_explicit_module_selection(monkeypatch):
    async with research_db(monkeypatch) as (_, client, _, _):
        monkeypatch.setattr('app.config.get_settings', get_settings)
        class EmptyRegistry:
            async def resolve_for_session(self, **kwargs):
                return SimpleNamespace(as_dict=lambda: {'resolved_skills': []})

        monkeypatch.setattr(research, 'get_skill_registry', lambda owner: EmptyRegistry())
        payload = {
            'query': '北京大学在大语言模型推理服务领域有哪些公开研究成果？请对比代表作的预填充和解码调度。',
            'query_options': QueryOptions(depth='deep', additional_constraints='按原文作者单位确认成果归属').model_dump(mode='json'),
            'organization_research': {'scope': {'organization_types': ['university'], 'disciplines': ['computer_science'],
                'topic': '大语言模型推理服务',
                'start_date': '2020-01-01', 'end_date': '2026-11-19', 'entities': [
                    {'entity_id': 'pku', 'name': '北京大学', 'type': 'university', 'aliases': ['Peking University'],
                     'source_urls': ['https://www.pku.edu.cn/']},
                ]}},
        }

        response = await client.post('/api/v1/research/understanding', json=payload)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert 'deep_dive' in preview['slots']['modules']
        assert preview['execution_readiness']['provider_balance'] == 'unchecked'
        assert preview['research_preview']['source_urls'] == ['https://www.pku.edu.cn/']
        assert 'prefill' in preview['research_preview']['searches']['work']
        assert 'deep_dive' in preview['research_preview']['question_modules']
        assert preview['slots']['additional_constraints'] == '按原文作者单位确认成果归属'

        payload['organization_research']['modules'] = ['landscape']
        payload['organization_research']['corpus'] = {'collection_mode':'seeds_only',
            'seed_urls':['https://www.pku.edu.cn/']}
        payload['query'] += ' 比较这个链接：https://example.org/not-in-selected-sources'
        explicit = await client.post('/api/v1/research/understanding', json=payload)
        assert explicit.status_code == 200, explicit.text
        constrained = explicit.json()['research_preview']
        assert constrained['question_modules'] == ['landscape']
        assert constrained['source_urls'] == ['https://www.pku.edu.cn/']
        assert constrained['searches'] == {}


@pytest.mark.parametrize('discovery_stop', [False, True])
async def test_researcher_can_add_a_paper_and_exclude_a_source_on_the_same_paused_task(monkeypatch, discovery_stop):
    async with research_db(monkeypatch) as (conn, client, binding, budget):
        session = binding['session_id']
        paper = 'https://arxiv.org/pdf/2410.12345'
        noisy = 'https://pku.edu.cn/administration.pdf'
        query = 'Compare prefill and decoding'
        await insert_research(conn, binding, budget, status='paused')
        snapshot = json.loads(await conn.fetchval('SELECT state_snapshot_json FROM session_runtime_state WHERE session_id=$1::uuid', session))
        dag, manifest = compile_plan(DAGDefinition(dag_name='research', nodes=[
            PlanNode(node_id='read', node_type='browser', query=noisy),
        ]), task_id=session, execution_id=binding['execution_id'], interpretation_id=None, revision=1,
            policy=PlanningPolicy(), allowed_tools={'browser'}, budget=budget, reason='bounded_research_plan')
        control = {'state':'paused', 'resume_node':'dag_executor'}
        review = {**snapshot['review_status'], 'runtime_status':'user_paused', 'user_control':control}
        snapshot.update(user_query=query, runtime_status='user_paused', review_status=review, dag=serialize_dag(dag),
            plan_manifest=manifest, query_understanding={'data_governance':freeze_policy(query, {}, {}, None, {})},
            collected_evidence=[{'evidence_id':'noise','source_url':noisy,'source_title':'Campus administration',
                'source_type':'web','source_backend':'pinned-http','collected_by':'browser','content':'Administrative procedure',
                'acquisition':{'coverage':'full_text'}}])
        snapshot['session']['user_resume_node'] = 'dag_executor'
        if discovery_stop:
            workflow = {'status':'paused','active_phase':'discovery','stop_reason':'research_discovery_incomplete',
                        'schema_version':'adrs-analysis-questions-v2','completed':{}}
            organization = {'research_handoff_policy':'adrs-complete-evidence-handoff-v2','scope':{'entities':[]}}
            review.update(runtime_status='analysis_paused', user_control=None, organization_research=organization,
                          reason=workflow['stop_reason'])
            snapshot.update(runtime_status='analysis_paused',analysis_workflow=workflow,organization_research=organization)
            snapshot['session'].pop('user_resume_node')
        await conn.execute('UPDATE research_sessions SET review_status=$2::jsonb WHERE id=$1::uuid', session, json.dumps(review))
        await conn.execute('UPDATE session_runtime_state SET state_snapshot_json=$2::jsonb WHERE session_id=$1::uuid', session, json.dumps(snapshot))

        path = f'/api/v1/research/{session}'
        assert (await client.get(path)).json()['source_adjustments_available'] is True
        base = {'request_id':str(uuid4()),'execution_id':binding['execution_id'], 'exclude_evidence_ids':['noise']}
        invalid = await client.post(path + '/resume', json={**base, 'add_source_urls':['https://127.0.0.1/private']})
        assert (invalid.status_code, invalid.json()['detail']) == (422, 'domain_blocked')
        unknown = await client.post(path + '/resume', json={**base, 'exclude_evidence_ids':['foreign-source']})
        assert (unknown.status_code, unknown.json()['detail']) == (422, 'source_adjustment_evidence_not_retained')
        assert not await conn.fetchval('SELECT count(*) FROM research_execution_jobs WHERE session_id=$1::uuid', session)

        request = {**base, 'add_source_urls':[paper]}
        resumed = await client.post(path + '/resume', json=request)
        assert resumed.status_code == 200, resumed.text
        dispatched = json.loads(await conn.fetchval('SELECT payload FROM research_execution_jobs WHERE session_id=$1::uuid', session))
        restored = dispatched['resume_state']
        assert restored['task_id'] == session
        assert restored['budget_state']['max_total_tokens'] == budget['max_total_tokens']
        assert restored['created_at'] == snapshot['created_at']
        assert restored['collected_evidence'] == []
        assert restored['dag']['nodes'][0]['status'] == 'skipped'
        assert [step['query'] for step in restored['dag']['nodes'] if step['node_type']=='browser' and step['status']=='pending'] == [paper]
        saved = (await client.get(path + '/ingestion?include_content=true')).json()['view']
        assert saved['events']['noise']['outcome'] == 'new_retained_version'
        assert next(iter(saved['sources'].values()))['excluded_from_analysis'] is True
        assert next(iter(next(iter(saved['sources'].values()))['versions'].values()))['content'] == 'Administrative procedure'
        repeated = await client.post(path + '/resume', json=request)
        assert repeated.status_code == 409
        assert await conn.fetchval('SELECT count(*) FROM research_execution_jobs WHERE session_id=$1::uuid', session) == 1


async def verify_planning_quota_rejection(conn, client, binding, budget):
    await insert_research(conn, binding, budget)
    response = httpx.Response(403, request=httpx.Request('POST', 'https://api.agnes-ai.cn/v1/chat/completions'))
    error = PermissionDeniedError('Provider rejected request', response=response,
                                  body={'error': {'code': 'insufficient_user_quota', 'message': '用户额度不足'}})
    await persist_workflow_failure(conn, binding, error)

    response = await client.get(f"/api/v1/research/{binding['session_id']}")
    assert response.status_code == 200
    result = response.json()
    assert result['pause_diagnosis']['phase'] == '研究规划'
    assert result['pause_diagnosis']['reason'] == 'model_provider_billing_blocked'
    assert result['pause_diagnosis']['action'] == 'settings'
    assert result['pause_diagnosis']['findings'][0]['detail'] == 'HTTP 403'
    assert result['checkpoint_seq'] == 7


async def test_analysis_quota_rejection_offers_billing_instead_of_immediate_retry(monkeypatch):
    async with research_db(monkeypatch) as case:
        await verify_analysis_quota_rejection(*case)


async def verify_analysis_quota_rejection(conn, client, binding, budget):
    phase = 'extract_publications:1'
    workflow = {'schema_version': 'adrs-analysis-questions-v2', 'status': 'paused', 'active_phase': phase,
                'stop_reason': 'analysis_provider_unavailable', 'attempts': {phase: 1},
                'failed_attempts': {phase: [{'provider_error_type': 'PermissionDeniedError',
                    'provider_error_details': {'http_status': 403, 'code': 'insufficient_user_quota'}}]}}
    await insert_research(conn, binding, budget, status='paused', workflow=workflow)
    path = f"/api/v1/research/{binding['session_id']}"
    response = await client.get(path)
    assert response.status_code == 200
    result = response.json()
    assert result['pause_diagnosis']['phase'] == '成果整理'
    assert result['pause_diagnosis']['reason'] == 'model_provider_billing_blocked'
    assert result['pause_diagnosis']['automatic_recovery']['eligible'] is False
    assert result['analysis_recovery_available'] is False
    assert result['analysis_billing_recovery_available'] is True

    denied = await client.post(path + '/analysis/resume')
    assert (denied.status_code, denied.json()['detail']) == (409, 'analysis_billing_resolution_required')
    assert not await conn.fetchval('SELECT count(*) FROM research_execution_jobs WHERE session_id=$1::uuid', binding['session_id'])
    assert (await client.get(path)).json()['execution_id'] == binding['execution_id']
