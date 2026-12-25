"""Current-change contract: keep research perspectives attached to real work."""
from copy import deepcopy

import pytest

from app.agents.planner import PlannerAgent
from app.graph.source_policy import apply_source_policy
from app.planning_control import PlanningPolicy, compile_plan


def proposal():
    return {
        'dag_name': 'Compare reproducibility and operating cost',
        'perspectives': [
            {'perspective_id': 'reproduce', 'label': 'Reproduction',
             'question': 'Which experiments can be reproduced with one GPU?',
             'rationale': 'The user has one GPU.'},
            {'perspective_id': 'cost', 'label': 'Operating cost',
             'question': 'What memory and throughput conditions are reported?',
             'rationale': 'Compare under the same workload.'},
        ],
        'nodes': [
            {'node_id': 'papers', 'node_type': 'search', 'query': 'original experiments',
             'perspective_ids': ['reproduce', 'cost']},
            {'node_id': 'internal', 'node_type': 'rag', 'query': 'internal measurements',
             'perspective_ids': ['cost']},
        ],
        'edges': [],
    }


def compile_proposal(data):
    dag = PlannerAgent()._parse_dag(deepcopy(data), 'Compare experiments')
    dag = apply_source_policy(dag, 'Compare experiments', use_internal_docs=False)
    return compile_plan(dag, task_id='task', execution_id='execution',
        interpretation_id='question', revision=1, allowed_tools={'search', 'browser'},
        policy=PlanningPolicy(), budget={'max_wall_clock_seconds': 120}, reason='bounded_model_plan')


def test_perspectives_survive_planning_source_policy_and_public_manifest():
    dag, manifest = compile_proposal(proposal())
    assert manifest.get('perspectives') == [
        {**p, 'node_ids': ['papers']} for p in proposal()['perspectives']
    ]
    assert manifest['steps'][0].get('perspective_ids') == ['reproduce', 'cost']
    assert dag.to_json().get('perspectives') == proposal()['perspectives']
    assert all(row['node_id'] != 'internal' for row in manifest['steps'])


@pytest.mark.parametrize('change', ['unknown_link', 'duplicate_perspective', 'duplicate_link', 'blank_question'])
def test_invalid_perspective_contract_cannot_look_like_an_executable_plan(change):
    data = proposal()
    if change == 'unknown_link': data['nodes'][0]['perspective_ids'] = ['invented']
    if change == 'duplicate_perspective': data['perspectives'].append(data['perspectives'][0])
    if change == 'duplicate_link': data['nodes'][0]['perspective_ids'] *= 2
    if change == 'blank_question': data['perspectives'][0]['question'] = '   '
    with pytest.raises(ValueError):
        compile_proposal(data)


def test_unavailable_perspective_is_retained_as_uncovered_not_silently_dropped():
    data = proposal()
    data['nodes'][0]['perspective_ids'] = ['reproduce']
    _, manifest = compile_proposal(data)
    assert manifest.get('perspectives', [None, None])[1] == {**data['perspectives'][1], 'node_ids': []}


def test_synthesis_receives_questions_with_only_current_accepted_accessible_evidence():
    import json
    from app.graph.compiler import _synthesis_question
    _, manifest = compile_proposal(proposal())
    state = {'user_query': 'Compare experiments', 'plan_manifest': manifest,
        'collected_evidence': [{'evidence_id': 'retained'}, {'evidence_id': 'unrelated'}],
        'accepted_tool_operations': {
            'current': {'status': 'accepted', 'node_id': 'papers',
                'plan_version': manifest['plan_version'], 'evidence_ids': ['retained', 'revoked']},
            'old': {'status': 'accepted', 'node_id': 'papers',
                'plan_version': 'superseded', 'evidence_ids': ['unrelated']},
            'failed': {'status': 'rejected', 'node_id': 'internal',
                'plan_version': manifest['plan_version'], 'evidence_ids': ['unrelated']}}}
    context = json.loads(_synthesis_question(state).split('\n')[-1])
    assert context.get('research_perspectives') == [
        {**item, 'evidence_ids': ['retained'], 'coverage': 'material_collected_not_verified'}
        for item in manifest['perspectives']]
    state['collected_evidence'] = []
    context = json.loads(_synthesis_question(state).split('\n')[-1])
    assert all(item['coverage'] == 'uncovered' and item['evidence_ids'] == []
        for item in context['research_perspectives'])


def test_root_records_evidence_lineage_for_search_and_ignores_redelivery():
    from app.planning_control import make_handoff
    from app.tool_handoff import accept_results
    dag, manifest = compile_proposal(proposal())
    state = {'task_id': 'task', 'user_query': 'Compare experiments', 'plan_manifest': manifest,
        'session': {'owner_id': 'owner', 'execution_id': 'execution'}}
    binding = make_handoff(state, dag.nodes[0], call_allowance=2, seconds=60)
    operation = binding['operation_id']
    evidence = {'evidence_id': 'source-1', 'content': 'Measured on one GPU.',
        'source_url': 'https://example.org/paper', 'source_type': 'web'}
    state.update(tool_handoffs={'papers': binding}, tool_result_envelopes={operation: {
        'binding': binding, 'payload': {'collected_evidence': [evidence]}}})
    result = accept_results(state)
    assert result['accepted_tool_operations'][operation].get('evidence_ids') == ['source-1']
    assert result['collected_evidence'] == [evidence]
    state.update(accepted_tool_operations=result['accepted_tool_operations'], collected_evidence=[evidence])
    repeated = accept_results(state)
    assert repeated['collected_evidence'] == []
    assert repeated['accepted_tool_operations'] == result['accepted_tool_operations']


def test_append_only_plan_keeps_question_material_but_changed_operation_or_owner_cannot_inherit_it():
    from app.graph.state import PlanNode, serialize_dag
    from app.planning_control import make_handoff
    from app.research_perspectives import perspective_context
    from app.tool_handoff import accept_results
    dag, manifest = compile_proposal(proposal())
    state = {'task_id': 'task', 'user_query': 'Compare experiments', 'dag': serialize_dag(dag),
        'plan_manifest': manifest, 'session': {'owner_id': 'owner', 'execution_id': 'execution'}}
    handoff = make_handoff(state, dag.nodes[0], call_allowance=1, seconds=60)
    evidence = {'evidence_id': 'source-1', 'content': 'Measured on one GPU.',
        'source_url': 'https://example.org/paper', 'source_type': 'web'}
    state.update(tool_handoffs={'papers': handoff}, tool_result_envelopes={handoff['operation_id']: {
        'binding': handoff, 'payload': {'collected_evidence': [evidence]}}})
    accepted = accept_results(state)
    state.update(accepted_tool_operations=accepted['accepted_tool_operations'], collected_evidence=[evidence])
    dag.nodes.append(PlanNode(node_id='followup', node_type='search', query='additional cost data'))
    state['dag'] = serialize_dag(dag)
    state['plan_manifest'] = {**manifest, 'plan_version': 'append-v2', 'parent_plan_version': manifest['plan_version'], 'revision': 2}
    assert all(row['evidence_ids'] == ['source-1'] for row in perspective_context(state))
    cleared = deepcopy(state)
    cleared['tool_handoffs'] = {}
    assert all(row['evidence_ids'] == ['source-1'] for row in perspective_context(cleared))

    for change in ('query', 'owner', 'context', 'operation'):
        changed = deepcopy(state)
        if change == 'query':
            new_dag = deepcopy(dag)
            new_dag.nodes[0].query = 'different original experiment'
            changed['dag'] = serialize_dag(new_dag)
        elif change == 'owner': changed['session']['owner_id'] = 'another-owner'
        elif change == 'context': changed['query_understanding'] = {'slots': {'additional_constraints': 'new scope'}}
        else: changed['tool_handoffs']['papers']['operation_id'] = 'different-operation'
        assert all(row['coverage'] == 'uncovered' for row in perspective_context(changed)), change


def test_knowledge_curation_is_consumed_only_with_its_current_question_and_original_material():
    from app.research_perspectives import perspective_context
    from app.query_understanding import identity
    _, manifest = compile_proposal(proposal())
    source = {'evidence_id': 'paper', 'content': 'Measured on one GPU.', 'source_url': 'https://example.org/paper'}
    state = {'task_id': 'task', 'session': {'owner_id': 'owner'}, 'plan_manifest': manifest,
        'collected_evidence': [source], 'accepted_tool_operations': {'read': {
            'status': 'accepted', 'node_id': 'papers', 'plan_version': manifest['plan_version'], 'evidence_ids': ['paper']}},
        'method_workflow': {'perspective_curation': {'owner_id': 'owner', 'task_id': 'task', 'cards': [{
            'perspective_id': 'reproduce', 'question': manifest['perspectives'][0]['question'],
            'summary': 'The reported measurement uses one GPU; other hardware remains unknown.',
            'evidence_ids': ['paper'], 'source_versions': {'paper': identity(source)},
            'followup_questions': ['Does the appendix specify memory use?']}]}}}
    row = perspective_context(state)[0]
    assert row.get('curation', {}).get('summary') == 'The reported measurement uses one GPU; other hardware remains unknown.'
    assert row['curation']['semantics'] == 'material_organization_not_verified_claims'
    for change in ('revocation', 'version', 'owner', 'question'):
        updated = deepcopy(state)
        if change == 'revocation': updated['collected_evidence'] = []
        elif change == 'version': updated['collected_evidence'][0]['content'] = 'A revised measurement'
        elif change == 'owner': updated['session']['owner_id'] = 'another-owner'
        else: updated['plan_manifest']['perspectives'][0]['question'] = 'Another research topic'
        assert 'curation' not in perspective_context(updated)[0]


def test_existing_review_curates_questions_in_the_same_paid_response():
    import json
    from types import SimpleNamespace
    from app.agents.reflection import ReflectionAgent
    from app.graph.state import Evidence
    agent = ReflectionAgent()
    agent.perspective_context = [{'perspective_id': 'reproduce', 'question': 'Can it run on one GPU?', 'evidence_ids': ['paper']}]
    card = {'perspective_id': 'reproduce', 'summary': 'The experiment reports one GPU.',
        'evidence_ids': ['paper'], 'followup_questions': ['What memory was required?']}
    response = {'total_claims': 1, 'verified_claims': 1, 'hallucinated_claims': [], 'conflicts': [],
        'citation_coverage': 1., 'overall_confidence': .8, 'needs_revision': False, 'revision_focus': None,
        'perspective_curation': [card]}
    calls = []
    def generate(**request):
        calls.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(response)), finish_reason='stop')],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=100, total_tokens=200))
    agent._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=generate)))
    agent.routed_fallback = None
    result = agent.reflect('Compare experiments', 'One GPU was used [citation:1].', [Evidence(
        evidence_id='paper', content='Measured on one GPU.', source_url='https://example.org/paper', collected_by='search')])
    assert not result.needs_revision and len(calls) == 1
    assert getattr(agent, 'last_perspective_curation', None) == [card]


def test_curation_ingestion_preserves_other_methods_and_rejects_unrelated_sources():
    from app.research_perspectives import ingest_curation, knowledge_map
    _, manifest = compile_proposal(proposal())
    state = {'task_id': 'task', 'session': {'owner_id': 'owner'}, 'plan_manifest': manifest,
        'method_workflow': {'learning': {'episodes': ['retained lesson']}},
        'collected_evidence': [
            {'evidence_id': 'paper', 'content': 'Original experiment', 'source_title': 'Experiment', 'source_url': 'https://example.org/paper'},
            {'evidence_id': 'unrelated', 'content': 'Different topic'}],
        'accepted_tool_operations': {'read': {'status': 'accepted', 'node_id': 'papers',
            'plan_version': manifest['plan_version'], 'evidence_ids': ['paper']}}}
    valid = {'perspective_id': 'reproduce', 'summary': 'An experimental source is retained.',
        'evidence_ids': ['paper'], 'followup_questions': ['Which hardware was used?']}
    state.update(ingest_curation(state, [valid, {**valid, 'perspective_id': 'cost', 'evidence_ids': ['unrelated']}]))
    view = knowledge_map(state)
    assert view['questions'][0]['curation']['summary'] == valid['summary']
    assert 'curation' not in view['questions'][1]
    assert [source['evidence_id'] for source in view['materials']] == ['paper']
    assert state['method_workflow']['learning']['episodes'] == ['retained lesson']
    assert state['method_workflow']['perspective_curation']['rejected'] == ['curation_card_or_material_invalid']
