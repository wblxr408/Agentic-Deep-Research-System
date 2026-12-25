"""Current method: actual acquisition outcomes guide bounded tree traversal."""
from copy import deepcopy
import pytest

from app.graph.state import DAGDefinition, PlanNode, StepStatus, serialize_dag, deserialize_dag
from app.planning_control import compile_plan, PlanningPolicy


def root_state(monkeypatch):
    from app.graph import compiler
    dag = DAGDefinition(dag_name='Explore two research directions', nodes=[
        PlanNode(node_id='a', node_type='search', query='accelerator experiments'),
        PlanNode(node_id='b', node_type='search', query='alternative baseline'),
        PlanNode(node_id='a-detail', node_type='browser', query='https://a.example/paper', depends_on=['a']),
        PlanNode(node_id='b-detail', node_type='browser', query='https://b.example/paper', depends_on=['b'])])
    dag, manifest = compile_plan(dag, task_id='task', execution_id='execution', interpretation_id='question',
        revision=1, allowed_tools={'search','browser'},policy=PlanningPolicy(),
        budget={'max_wall_clock_seconds':120},reason='bounded_model_plan')
    monkeypatch.setattr(compiler, '_build_budget_state', lambda state: {'used_total_tokens':0})
    monkeypatch.setattr(compiler, '_channel_budget', lambda state, nodes: (10,120))
    monkeypatch.setattr(compiler, '_effective_tool_allowlist', lambda state, decision: {'search','browser'})
    return {'task_id':'task','user_query':'Compare accelerator experiments','dag':serialize_dag(dag),
        'session':{'owner_id':'owner','execution_id':'execution'}, 'plan_manifest':manifest,
        'query_understanding':{'interpretation_id':'question','research_methods':{'lats':{'max_iterations':3}}}}


def test_root_dispatches_one_tree_action_without_bypassing_dependencies(monkeypatch):
    from app.graph.compiler import dag_executor_node
    state = root_state(monkeypatch)
    update = dag_executor_node(state)
    assert update['current_executing_nodes'] == ['a']
    assert list(update['tool_handoffs']) == ['a']
    assert update.get('research_method_status', {}).get('lats', {}).get('reward_semantics') == 'material_gain_not_truth'


def test_unselected_directions_remain_pending_instead_of_looking_completed(monkeypatch):
    from app.graph.compiler import dag_executor_node
    state = root_state(monkeypatch)
    update = dag_executor_node(state)
    assert update['current_executing_nodes'] == ['a']
    nodes = {node.node_id:node for node in deserialize_dag(update['dag']).nodes}
    assert nodes['b'].status == 'pending' and nodes['a-detail'].status == 'pending'


def acquire(state, dispatch, evidence):
    from app.lats_search import observe_results
    node_id=dispatch['current_executing_nodes'][0]
    state={**state,**dispatch}
    binding=state['tool_handoffs'][node_id]
    admitted={'accepted_tool_operations':{binding['operation_id']:{'status':'accepted','node_id':node_id,
        'plan_version':binding['plan_version'],'evidence_ids':[item['evidence_id'] for item in evidence]}},
        'collected_evidence':evidence}
    update=observe_results(state,admitted)
    state.update(update)
    # Repeated delivery cannot count a second reward or consume another search iteration.
    assert observe_results(state,admitted)=={}
    dag=deserialize_dag(state['dag'])
    for node in dag.nodes:
        if node.node_id==node_id:node.status=StepStatus.DONE
    state.update(dag=serialize_dag(dag),completed_nodes=[*state.get('completed_nodes',[]),node_id],
        collected_evidence=[*state.get('collected_evidence',[]),*evidence])
    return state


def test_real_material_gain_guides_a_deeper_rollout_after_exploring_both_directions(monkeypatch):
    from app.graph.compiler import dag_executor_node
    state=root_state(monkeypatch)
    first=dag_executor_node(state)
    state=acquire(state,first,[{'evidence_id':'paper','content':'Original experiment on one GPU.',
        'source_url':'https://a.example/paper','acquisition':{'coverage':'full_text'}}])
    second=dag_executor_node(state)
    assert second['current_executing_nodes']==['b']
    state=acquire(state,second,[])
    third=dag_executor_node(state)
    assert third['current_executing_nodes']==['a-detail']
    assert third['research_method_status']['lats']['iterations']==2


def test_iteration_cap_preserves_unperformed_steps_as_gaps(monkeypatch):
    from app.graph.compiler import dag_executor_node
    state=root_state(monkeypatch)
    state['query_understanding']['research_methods']['lats']['max_iterations']=1
    state=acquire(state,dag_executor_node(state),[])
    stopped=dag_executor_node(state)
    assert stopped['current_executing_nodes']==[]
    assert stopped['research_method_status']['lats']['stop_reason']=='iteration_limit'
    nodes={node.node_id:node for node in deserialize_dag(stopped['dag']).nodes}
    assert nodes['b'].status=='skipped' and nodes['b'].last_error_category=='lats_search_limit'


def test_observation_cannot_update_another_owners_tree(monkeypatch):
    from app.graph.compiler import dag_executor_node
    from app.lats_search import observe_results
    state=root_state(monkeypatch)
    state.update(dag_executor_node(state))
    handoff=state['tool_handoffs']['a']
    state['session']={**state['session'],'owner_id':'different-owner'}
    with pytest.raises(ValueError,match='lats_binding_changed'):
        observe_results(state,{'accepted_tool_operations':{handoff['operation_id']:{'status':'accepted',
            'node_id':'a','plan_version':handoff['plan_version'],'evidence_ids':[]}}})


def test_query_contract_freezes_requested_tree_search_without_increasing_tool_allowance():
    from pydantic import ValidationError
    from app.query_understanding import QueryOptions,DeliveryRequest,interpret_query
    try: options=QueryOptions.model_validate({'lats':{'max_iterations':5,'max_depth':3}})
    except ValidationError: pytest.fail('The research request must accept bounded LATS selection')
    snapshot=interpret_query('Find experimental evidence',options,DeliveryRequest(),owner_id='owner',
        organization=None,skill_context={},request_limits={'effective_tool_allowlist':['search'],'max_tool_calls':2})
    assert snapshot['research_methods']['lats']['max_iterations']==5
    assert snapshot['task_snapshot']['request_limits']['max_tool_calls']==2
    assert snapshot['task_snapshot']['effective_tool_allowlist']==['search']


def test_tree_limit_does_not_reinterpret_an_independently_authorized_nonsearch_action(monkeypatch):
    from app.graph import compiler
    state=root_state(monkeypatch)
    state['query_understanding']['research_methods']['lats']['max_iterations']=1
    state=acquire(state,compiler.dag_executor_node(state),[])
    dag=deserialize_dag(state['dag'])
    dag.nodes.append(PlanNode(node_id='external',node_type='mcp',query='Read approved project metadata',parallel=False))
    dag,manifest=compile_plan(dag,task_id='task',execution_id='execution',interpretation_id='question',revision=2,
        allowed_tools={'search','browser','mcp'},policy=PlanningPolicy(),budget={'max_wall_clock_seconds':120},reason='approved_root_plan')
    state.update(dag=serialize_dag(dag),plan_manifest=manifest)
    monkeypatch.setattr(compiler,'_effective_tool_allowlist',lambda state,decision:{'search','browser','mcp'})
    update=compiler.dag_executor_node(state)
    assert update['current_executing_nodes']==['external']
    assert update['method_workflow']['lats']['selected'] is None


def test_refetched_identical_material_is_not_rewarded_for_a_new_timestamp(monkeypatch):
    from app.graph import compiler
    state=root_state(monkeypatch)
    first={'evidence_id':'first','content':'Same original experiment.','source_url':'https://a.example/paper',
        'acquisition':{'coverage':'full_text','retrieved_at':'2026-11-01T00:00:00Z'}}
    state=acquire(state,compiler.dag_executor_node(state),[first])
    repeated={**first,'evidence_id':'second','acquisition':{**first['acquisition'],'retrieved_at':'2026-11-02T00:00:00Z'}}
    state=acquire(state,compiler.dag_executor_node(state),[repeated])
    observations=list(state['method_workflow']['lats']['observations'].values())
    assert observations[-1]['new_materials']==0 and observations[-1]['reward']==0


def test_finished_read_frontier_stops_search_status_without_consuming_an_extra_iteration(monkeypatch):
    from app.graph.compiler import dag_executor_node
    state=root_state(monkeypatch)
    state['query_understanding']['research_methods']['lats']['max_iterations']=6
    for _ in range(4):
        state=acquire(state,dag_executor_node(state),[])
    state.update(dag_executor_node(state))
    assert state['current_executing_nodes']==[]
    assert state['research_method_status']['lats']['status']=='ready'
    assert state['research_method_status']['lats']['iterations']==4
