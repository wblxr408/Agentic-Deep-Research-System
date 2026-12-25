"""Knowledge visible after public source expansion and a bounded replan."""
from uuid import uuid4

from app.discovery_handoff import TRANSPORT_VERSION, extend_reads
from app.graph.compiler import replan_node
from app.graph.state import DAGDefinition, PlanNode, StepStatus, create_initial_state, serialize_dag
from app.planning_control import PlanningPolicy, compile_plan, make_handoff
from app.research_perspectives import ResearchPerspective, knowledge_map


def _research():
    query = 'Prefill decoding serving'
    state = create_initial_state(query)
    state['session'].update(owner_id=str(uuid4()), execution_id=str(uuid4()))
    state['query_understanding'] = {'research_strategy': {'source_followup': {
        'version': TRANSPORT_VERSION, 'topic_terms': ['prefill', 'decoding', 'serving'],
    }}}
    dag = DAGDefinition(dag_name='Serving tradeoffs', perspectives=[
        ResearchPerspective(perspective_id=metric, label=metric, question=f'How does {metric} change?',
                            rationale='Serving constraints')
        for metric in ('latency', 'cost')
    ], nodes=[
        PlanNode(node_id='fixed_1', node_type='search', query=query, perspective_ids=['latency']),
        PlanNode(node_id='second', node_type='search', query=query + ' cost', perspective_ids=['cost']),
    ])
    dag, manifest = compile_plan(dag, task_id=state['task_id'], execution_id=state['session']['execution_id'],
                                 interpretation_id=None, revision=1, allowed_tools={'search', 'browser'},
                                 policy=PlanningPolicy(), budget={}, reason='research')
    for node in dag.nodes:
        if node.node_type == 'search':
            node.status = StepStatus.DONE
    state.update(plan_manifest=manifest, dag=serialize_dag(dag))
    state['collected_evidence'] = [{
        'evidence_id': 'hit', 'source_url': 'https://arxiv.org/abs/2410.12345',
        'source_type': 'web', 'collected_by': 'search', 'source_backend': 'duckduckgo',
        'source_title': query, 'content': query, 'acquisition': {'coverage': 'discovery_only'},
    }]
    _receipt(state, dag.nodes[0], 'hit')
    _receipt(state, dag.nodes[1], 'hit', status='rejected')
    return state, dag


def _receipt(state, node, evidence_id, status='accepted'):
    handoff = make_handoff(state, node, call_allowance=1, seconds=30)
    state['accepted_tool_operations'][handoff['operation_id']] = {
        'node_id': node.node_id, 'plan_version': handoff['plan_version'],
        'status': status, 'evidence_ids': [evidence_id], 'lineage': handoff,
    }


def test_full_text_follows_only_the_search_that_supplied_the_admitted_hit():
    state, dag = _research()
    expanded, manifest, reads = extend_reads(state, dag, remaining_calls=1, remaining_seconds=60,
                                            allowed_tools={'browser'})
    assert len(reads) == 1
    browser = next(node for node in expanded.nodes if node.node_type == 'browser')
    assert set(browser.depends_on) == {'fixed_1', 'second'}
    browser.status = StepStatus.DONE
    state.update(dag=serialize_dag(expanded), plan_manifest=manifest)
    state['collected_evidence'].append({
        'evidence_id': 'paper', 'source_url': browser.query, 'source_type': 'web',
        'collected_by': 'browser', 'source_backend': 'pinned-http', 'content': 'Full paper',
        'acquisition': {'coverage': 'full_text'},
    })
    _receipt(state, browser, 'paper')
    assert {row['perspective_id']: set(row['evidence_ids']) for row in knowledge_map(state)['questions']} == {
        'latency': {'hit', 'paper'}, 'cost': set(),
    }


def test_fixed_revision_keeps_questions_without_transferring_coverage_to_reused_nodes():
    state, dag = _research()
    state['planning_policy'] = {'strategy': 'fixed'}
    revised = replan_node(state)
    # Simulate the graph's append-only evidence reducer across revisions.
    updated = {**state, **revised, 'collected_evidence': state['collected_evidence']}
    questions = knowledge_map(updated)['questions']
    assert [(row['question'], row['coverage'], row['evidence_ids']) for row in questions] == [
        (item.question, 'uncovered', []) for item in dag.perspectives
    ]
