from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.discovery_handoff import extend_reads
from app.graph.compiler import _compile_execution_plan, dag_results_aggregator, should_continue_dag
from app.graph.state import DAGDefinition, PlanNode, StepStatus, deserialize_dag, serialize_dag
from app.data_governance import freeze_policy
from app.query_rewriting import search_route
from app.research_judgments import freeze_strategy
from app.planning_control import make_handoff
from app.tool_handoff import accept_results


QUESTION = ('北京大学在大语言模型推理服务领域有哪些公开研究成果？'
            '请对比代表性工作的预填充和解码调度、实验负载、延迟与吞吐指标，说明结论分别在什么条件下成立。'
            '不要把网页提到北京大学当作论文署名证据。')
ENTITY = {'entity_id': 'pku', 'name': '北京大学', 'aliases': ['Peking University'],
          'source_urls': ['https://www.pku.edu.cn/']}
CONFIG = {'scope': {'entities': [ENTITY]}, 'evidence_cutoff': '2026-11-19', 'scope_rule_version': 'test-scope',
          'effective_weights': {'effective_weights': {}},
          'research_handoff_policy': 'adrs-complete-evidence-handoff-v2'}


def test_organization_plan_discovers_work_and_people_without_searching_validation_instructions():
    strategy = freeze_strategy(QUESTION, CONFIG, {'depth': 'deep'})
    state = {'task_id': 'task', 'user_query': QUESTION, 'organization_research': CONFIG,
             'query_understanding': {'data_governance': freeze_policy(QUESTION, {}, {}, CONFIG, {})}}
    fixed = DAGDefinition(dag_name='research', nodes=[
        PlanNode(node_id='overview', node_type='search', query=QUESTION),
        PlanNode(node_id='work', node_type='search', query=QUESTION + ' 论文 publications'),
        PlanNode(node_id='team', node_type='search', query=QUESTION + ' 研究团队 作者主页'),
    ])

    dag, _ = _compile_execution_plan(state, fixed, SimpleNamespace(research_strategy=strategy), 'test_fixed_fallback')

    overview, publications, people = [node.query for node in dag.nodes if node.node_type == 'search']
    assert '北京大学' in overview and '大语言模型推理服务' in overview
    assert all('署名证据' not in query and '说明结论' not in query for query in (overview, publications, people))
    assert all(term in publications.casefold() for term in ('peking university', 'llm serving', 'prefill', 'decoding'))
    assert '研究团队' in people and '大语言模型推理服务' in people
    assert state['user_query'] == QUESTION


def test_official_navigation_pdf_does_not_displace_a_topical_paper():
    seed = 'https://www.pku.edu.cn/'
    policy = 'https://xxgk.pku.edu.cn/files/xygk.pdf'
    paper = 'https://www.pku.edu.cn/lab/serving.pdf'
    dag = DAGDefinition(dag_name='research', nodes=[
        PlanNode(node_id='seed', node_type='browser', query=seed, status=StepStatus.DONE),
    ])
    state = {'user_query': QUESTION, 'organization_research': CONFIG,
             'plan_manifest': {'plan_version': 'base', 'steps': [{'node_id': 'seed'}]},
             'query_understanding': {
                 'research_strategy': freeze_strategy(QUESTION, CONFIG, {'depth': 'deep'}),
                 'data_governance': freeze_policy(QUESTION, {}, {}, CONFIG, {}),
             }, 'collected_evidence': [{
                 'evidence_id': 'home', 'source_url': seed, 'source_title': '北京大学',
                 'content': '学校新闻中提到北京大学大语言模型推理服务。', 'source_type': 'web',
                 'source_backend': 'pinned-http', 'collected_by': 'browser', 'acquisition': {
                     'public_link_records': [
                         {'url': policy, 'label': '北京大学校务公开实施办法'},
                         {'url': paper, 'label': '大语言模型推理服务中的预填充与解码调度'},
                     ], 'pdf_links': [policy, paper],
                 },
             }]}

    _, _, reads = extend_reads(state, dag, remaining_calls=3, remaining_seconds=90, allowed_tools={'browser'})

    assert [item['query'] for item in reads] == [paper]
    assert reads[0]['source_role'] == 'work'


def test_small_search_budget_keeps_provider_fallback_before_query_expansion():
    snapshot = {'query_rewriting': {'max_variants': 2, 'term_aliases': {'LLM serving': ['LLM inference']}},
                'research_strategy': freeze_strategy(QUESTION, CONFIG, {'depth': 'deep'})}

    route = search_route('Peking University LLM serving', snapshot, remaining_calls=9,
                         remaining_nodes=3, remaining_seconds=45)

    assert route['max_calls'] == 3
    assert [item['query'] for item in route['variants']] == ['Peking University LLM serving']


async def test_denied_search_remains_a_step_failure_while_independent_reads_continue():
    dag = DAGDefinition(dag_name='research', nodes=[
        PlanNode(node_id='search', node_type='search', query='LLM serving', status=StepStatus.RUNNING),
        PlanNode(node_id='seed', node_type='browser', query='https://pku.edu.cn/', status=StepStatus.PENDING),
    ])
    state = {'task_id': 'task', 'user_query': QUESTION, 'status': 'running', 'runtime_status': 'running',
             'dag': serialize_dag(dag), 'current_executing_nodes': ['search'],
             'node_outcomes': [{'node_id': 'search', 'status': 'terminal_error',
                               'error_category': 'access_denied', 'error_message': 'access_denied'}]}

    checkpoint = await dag_results_aggregator(state)

    search, reader = deserialize_dag(checkpoint['dag']).nodes
    assert search.terminal_failure and search.status == StepStatus.FAILED
    assert reader.status == StepStatus.PENDING
    assert checkpoint['runtime_status'] == 'running'
    assert should_continue_dag({**state, **checkpoint}) == 'continue'


def test_long_parallel_batch_keeps_on_time_source_results_and_rejects_late_results():
    now = datetime.now(UTC)
    state = {'task_id': 'task', 'session': {'owner_id': 'owner', 'execution_id': 'run'},
             'plan_manifest': {'execution_id': 'run', 'plan_version': 'plan', 'revision': 1},
             'tool_handoffs': {}, 'tool_result_envelopes': {}}
    expired = now - timedelta(seconds=10)
    for name, finished in [('fast', expired - timedelta(seconds=3)), ('slow', expired + timedelta(seconds=1))]:
        node = PlanNode(node_id=name, node_type='browser', query=f'https://example.org/{name}')
        handoff = make_handoff(state, node, call_allowance=1, seconds=1)
        handoff['expires_at'] = expired.isoformat()
        state['tool_handoffs'][name] = handoff
        state['tool_result_envelopes'][handoff['operation_id']] = {
            'binding': handoff, 'started': True, 'completed_at': finished.isoformat(), 'rejection': None,
            'payload': {'collected_evidence': [{'evidence_id': name, 'source_url': node.query, 'content': 'Read the research paper'}],
                        'node_outcomes': [{'node_id': name, 'status': 'success', 'result_count': 1}]},
        }

    accepted = accept_results(state)

    assert [source['evidence_id'] for source in accepted['collected_evidence']] == ['fast']
    assert {x['node_id']:x['status'] for x in accepted['node_outcomes']} == {'fast':'success','slow':'terminal_error'}
    assert accepted['node_outcomes'][-1]['error_category'] == 'result_lease_expired'

    replayed = accept_results({**state, 'accepted_tool_operations': accepted['accepted_tool_operations']})
    assert not replayed['collected_evidence']
    stale = accept_results({**state, 'plan_manifest': {**state['plan_manifest'], 'plan_version': 'revised'}})
    assert not stale['collected_evidence']
    assert {outcome['error_category'] for outcome in stale['node_outcomes']} == {'stale_plan_result'}
