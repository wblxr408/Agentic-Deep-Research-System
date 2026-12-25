"""Source selection and recoverability at the committed acquisition boundary."""
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import httpx
import pytest
from openai import APIStatusError, OpenAI

from app.agents.analyst import AnalystAgent
from app.config import get_settings
from app.db.execution_control import persist_workflow_failure
from app.discovery_handoff import TRANSPORT_VERSION, extend_reads
from app.graph.state import DAGDefinition, Evidence, PlanNode, StepStatus
from app.research_interruption import acquisition_resume_node
from app.research_jobs import reconcile


def test_duplicate_search_hit_keeps_primary_full_text_link():
    landing = 'https://arxiv.org/abs/2410.12345'
    pdf = 'https://arxiv.org/pdf/2410.12345'
    third_party = 'https://example.org/research/serving-comparison.pdf'
    dag = DAGDefinition(dag_name='Research acquisition', nodes=[
        PlanNode(node_id='search', node_type='search', query='prefill decoding serving', status=StepStatus.DONE),
        PlanNode(node_id='landing', node_type='browser', query=landing, status=StepStatus.DONE),
    ])
    manifest = {'plan_version': 'initial', 'steps': [{'node_id': node.node_id} for node in dag.nodes]}
    state = {
        'user_query': 'prefill decoding serving', 'plan_manifest': manifest,
        'query_understanding': {'research_strategy': {'source_followup': {
            'version': TRANSPORT_VERSION, 'topic_terms': ['prefill', 'decoding', 'serving'],
        }}},
        'collected_evidence': [
            {'evidence_id': 'search-hit', 'source_url': pdf, 'source_type': 'web', 'collected_by': 'search',
             'source_backend': 'duckduckgo', 'source_title': 'Prefill decoding serving research', 'content': 'Prefill and decoding for serving',
             'acquisition': {'coverage': 'discovery_only'}},
            {'evidence_id': 'comparison', 'source_url': third_party, 'source_type': 'web', 'collected_by': 'search',
             'source_backend': 'duckduckgo', 'source_title': 'Prefill decoding serving: comparison', 'content': 'Prefill and decoding for serving',
             'acquisition': {'coverage': 'discovery_only'}},
            {'evidence_id': 'original', 'source_url': landing, 'source_type': 'web', 'collected_by': 'browser',
             'source_backend': 'pinned-http', 'source_title': 'Prefill decoding serving', 'content': 'Prefill decoding serving',
             'acquisition': {'coverage': 'partial', 'public_link_records': [
                 {'url': pdf, 'label': 'Download PDF', 'kind': 'full_text', 'navigation': True},
             ]}},
        ],
    }

    _, _, rows = extend_reads(state, dag, remaining_calls=2, remaining_seconds=90, allowed_tools={'browser'})

    assert {row['query'] for row in rows} == {pdf, third_party}
    assert rows[0]['query'] == pdf
    assert rows[0]['discovery_basis']['evidence_id'] == 'original'
    assert rows[0]['depends_on'] == ['landing']


def test_named_source_domain_ranks_above_ambiguous_acronym():
    query = 'SI 如何定义千克和摩尔？用 BIPM 与 NIST 核对。'
    official = 'https://www.bipm.org/en/measurement-units'
    distractor = 'https://example.org/si/super-intelligence'
    search = PlanNode(node_id='search', node_type='search', query=query, status=StepStatus.DONE)
    dag = DAGDefinition(dag_name='Compare definitions', nodes=[search])
    state = {
        'user_query': query, 'plan_manifest': {'plan_version': 'initial', 'steps': [{'node_id': 'search'}]},
        'query_understanding': {'research_strategy': {'source_followup': {
            'version': TRANSPORT_VERSION, 'topic_terms': ['si', '千克', '摩尔', 'bipm', 'nist'],
            'topic_gate': 'distinctive_literal_v1',
        }}},
        'collected_evidence': [
            {'evidence_id': evidence_id, 'source_url': url, 'source_type': 'web', 'collected_by': 'search',
             'source_backend': 'duckduckgo', 'source_title': title, 'content': snippet,
             'acquisition': {'coverage': 'discovery_only'}}
            for evidence_id, url, title, snippet in [
                ('unrelated', distractor, 'SI leadership', 'Super intelligence (SI)'),
                ('official', official, 'Measurement units', 'The international SI system'),
            ]
        ],
    }

    _, _, rows = extend_reads(state, dag, remaining_calls=1, remaining_seconds=90, allowed_tools={'browser'})

    assert [row['query'] for row in rows] == [official]


def test_general_analysis_stops_when_model_billing_is_blocked(monkeypatch):
    dispatched = []

    def reject(request):
        dispatched.append(request.url.path)
        return httpx.Response(402, json={'error': {'type': 'insufficient_balance_error', 'message': 'Insufficient balance'}})

    monkeypatch.setattr('app.agents.analyst.create_fallback_llm_client', lambda: None)
    with OpenAI(api_key='test-key', base_url='https://model.example.com/v1', max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(reject))) as client:
        analyst = AnalystAgent()
        analyst._client = client
        evidence = Evidence(source_title='Definitions', source_url='https://bipm.org/si', source_type='web',
                            collected_by='browser', content='Study the definitions of the kilogram and the mole.')

        with pytest.raises(APIStatusError) as stopped:
            analyst.analyze('Compare definitions of the kilogram and the mole', [evidence])

    assert stopped.value.status_code == 402
    assert len(dispatched) == 1


@pytest.mark.parametrize('failure_kind', ['worker_loss', 'provider_billing'])
async def test_stopped_worker_publishes_recovery_or_the_required_user_action(failure_kind):
    """Use real PostgreSQL and roll back the isolated research fixture."""
    conn = await asyncpg.connect(get_settings().database.url)
    task_id, execution_id, owner_id = (str(uuid4()) for _ in range(3))
    now = datetime.now(UTC)
    started = now - timedelta(minutes=4)
    budget = dict(max_total_tokens=16000, used_total_tokens=1200, max_tool_calls=12,
                  used_tool_calls=2, max_wall_clock_seconds=900)
    state = {'task_id': task_id, 'user_query': 'Prefill and decoding', 'status': 'running',
             'session': {'session_id': task_id, 'owner_id': owner_id, 'execution_id': execution_id},
             'dag': {'nodes': [{'node_id': 'search', 'node_type': 'search', 'status': 'done'}]}}
    transaction = conn.transaction()
    await transaction.start()
    try:
        await conn.execute("INSERT INTO auth_principals(id,username,password_hash) VALUES($1::uuid,$2,'!case')",
                           owner_id, 'recovery-case-' + owner_id)
        await conn.execute('''INSERT INTO research_sessions(id,owner_id,execution_id,user_query,status,created_at,
            review_status,total_tokens) VALUES($1::uuid,$2::uuid,$3::uuid,$4,'running',$5,$6::jsonb,1200)''',
            task_id, owner_id, execution_id, state['user_query'], started.replace(tzinfo=None),
            json.dumps({'budget_state': budget}))
        await conn.execute('''INSERT INTO session_runtime_state(session_id,runtime_status,public_status,
            checkpoint_seq,last_heartbeat_at,state_snapshot_json) VALUES($1::uuid,'running','running',7,$2,$3::jsonb)''',
            task_id, (now - timedelta(seconds=125)).replace(tzinfo=None), json.dumps(state))
        await conn.execute('''INSERT INTO research_execution_jobs(execution_id,session_id,owner_id,status,payload,lease_until)
            VALUES($1::uuid,$2::uuid,$3::uuid,'running','{}'::jsonb,$4)''',
            execution_id, task_id, owner_id, now - timedelta(seconds=5))

        if failure_kind == 'worker_loss':
            await reconcile(conn, session_id=task_id, owner_id=owner_id)
        else:
            response = httpx.Response(402, request=httpx.Request('POST', 'https://model.example.com/v1/chat/completions'))
            error = APIStatusError('Insufficient balance', response=response, body={'type': 'insufficient_balance_error'})
            await persist_workflow_failure(conn, dict(session_id=task_id, owner_id=owner_id, execution_id=execution_id), error)

        record = await conn.fetchrow('''SELECT s.status,s.execution_id,s.created_at,s.total_tokens,r.checkpoint_seq,
            r.last_heartbeat_at,r.state_snapshot_json,j.status AS job_status FROM research_sessions s
            JOIN session_runtime_state r ON r.session_id=s.id
            JOIN research_execution_jobs j ON j.execution_id=s.execution_id WHERE s.id=$1::uuid''', task_id)
        retained = json.loads(record['state_snapshot_json'])
        diagnosis = retained['review_status']['pause_diagnosis']
        assert record['checkpoint_seq'] == 7 and record['total_tokens'] == 1200
        if failure_kind == 'provider_billing':
            assert retained['review_status']['workflow_failure']['provider_http_status'] == 402
            assert diagnosis['reason'] == 'model_provider_billing_blocked'
            assert diagnosis['action'] == 'settings'
            assert diagnosis['automatic_recovery']['eligible'] is False
            return
        assert record['job_status'] == 'interrupted'
        assert diagnosis['reason'] == 'worker_lease_expired'
        assert acquisition_resume_node(record, retained, retained['budget_state']) == 'dag_executor'
        assert acquisition_resume_node(record, retained, {**retained['budget_state'], 'reserved_inflight_tokens': 500}) is None
    finally:
        await transaction.rollback()
        await conn.close()
