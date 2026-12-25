"""Feedback-to-method behavior, including the frozen registry consumer."""
from copy import deepcopy
from types import SimpleNamespace
import json
import pytest


def test_researcher_can_request_bounded_learning_from_outcomes():
    from pydantic import ValidationError
    from app.query_understanding import QueryOptions,DeliveryRequest,interpret_query
    try: options=QueryOptions.model_validate({'learning':{'max_episodes':3,'max_candidates':2}})
    except ValidationError: pytest.fail('Outcome learning must be accepted as a bounded research choice')
    snapshot=interpret_query('Compare mechanisms',options,DeliveryRequest(),owner_id='owner',organization=None,
        skill_context={},request_limits={})
    assert snapshot['research_methods']['learning']['max_episodes']==3


def observed_state():
    from app.graph.state import DAGDefinition,PlanNode,StepStatus,serialize_dag,deserialize_dag
    from app.planning_control import make_handoff
    state={'task_id':'task','session':{'owner_id':'owner','execution_id':'execution'},'user_query':'Find catalyst experiments',
        'plan_manifest':{'plan_version':'version','execution_id':'execution','revision':1},
        'query_understanding':{'research_methods':{'learning':{'max_episodes':2,'max_candidates':2}}},
        'dag':serialize_dag(DAGDefinition(dag_name='Research',nodes=[
            PlanNode(node_id='failed',node_type='browser',query='https://example.org/blocked',status=StepStatus.FAILED,last_error_category='access_denied'),
            PlanNode(node_id='found',node_type='search',query='Find catalyst experiments evaluation',status=StepStatus.DONE)])),
        'collected_evidence':[{'evidence_id':'source','content':'Acquired experiment','source_url':'https://example.org/paper'}],
        'accepted_tool_operations':{},'tool_handoffs':{}}
    node=next(node for node in deserialize_dag(state['dag']).nodes if node.node_id=='found')
    handoff=make_handoff(state,node,call_allowance=1,seconds=30)
    state['tool_handoffs']['found']=handoff
    state['accepted_tool_operations'][handoff['operation_id']]={'status':'accepted','node_id':'found',
        'plan_version':'version','evidence_ids':['source'],'lineage':deepcopy(handoff)}
    return state


def test_learning_rejects_stale_question_scope_but_retains_original_receipts_after_cleanup():
    from app.research_learning import learning_context,ingest_learning
    state=observed_state()
    changed=deepcopy(state)
    changed['query_understanding']['slots']={'additional_constraints':'Only experiments published after 2025'}
    result=ingest_learning(changed,learning_payload(),learning_context(changed))
    assert result['research_method_status']['learning']['candidates']==[]
    assert result['research_method_status']['learning']['rejected'][0]['reason']=='workflow_requires_accepted_material'
    for name in ('cleanup','new-plan','new-derived-url'):
        retained=deepcopy(state)
        if name=='cleanup':retained['tool_handoffs']={}
        elif name=='new-plan':retained['plan_manifest']['plan_version']='appended-version'
        else:retained['collected_evidence'].append({'evidence_id':'second','content':'A later source','source_url':'https://example.org/later'})
        result=ingest_learning(retained,learning_payload(),learning_context(retained))
        assert len(result['research_method_status']['learning']['candidates'])==1,name
    foreign=deepcopy(state);foreign['session']['owner_id']='different-owner'
    result=ingest_learning(foreign,learning_payload(),learning_context(foreign))
    assert not result['research_method_status']['learning']['candidates']


def learning_payload():
    return {'episodes':[{'origin_node_ids':['failed'],'observation':'The publisher rejected access.',
        'lesson':'Repeated fetching does not acquire evidence.','next_action':'Look for an authorized public preprint.'}],
        'workflows':[{'name':'Experimental evidence discovery','description':'Find evaluation material for a research question.',
            'origin_node_ids':['found'],'preconditions':'The task permits public research.',
            'steps':['Search for experimental evaluation, then review the retained originals.'],
            'program':{'steps':[{'node_id':'discover','tool':'search','query_template':'{{question}} evaluation','depends_on':[]}]}}]}


def test_successful_trace_becomes_disabled_method_and_failed_trace_becomes_episodic_guidance():
    from app.research_learning import learning_context,ingest_learning,planner_learning_hints
    from app.skills.parser import parse_skill_markdown
    state=observed_state();context=learning_context(state)
    update=ingest_learning(state,learning_payload(),context)
    state.update(update)
    status=state['research_method_status']['learning']
    assert status['episode_count']==1 and len(status['candidates'])==1
    candidate=status['candidates'][0]
    metadata,body,_=parse_skill_markdown(state['method_workflow']['learning']['candidates'][0]['markdown_content'])
    assert not metadata.enabled and metadata.required_tools==['search'] and metadata.version==1
    assert metadata.research_program.steps[0].query_template=='{{question}} evaluation'
    assert metadata.stages==['planner']
    hints=planner_learning_hints(state)
    assert 'authorized public preprint' in hints and 'access_denied' in hints
    foreign=deepcopy(state);foreign['session']['owner_id']='another-owner'
    with pytest.raises(ValueError,match='learning_owner_binding_changed'):planner_learning_hints(foreign)
    repeated=ingest_learning(state,learning_payload(),context)
    assert repeated['research_method_status']['learning']['episode_count']==1


def test_generated_program_must_reproduce_actual_success_and_cannot_invent_authority():
    from app.research_learning import learning_context,ingest_learning,WorkflowProgram,instantiate_program
    state=observed_state();payload=learning_payload()
    payload['workflows'][0]['program']['steps'][0]['query_template']='unobserved unrelated target'
    update=ingest_learning(state,payload,learning_context(state))
    assert update['research_method_status']['learning']['candidates']==[]
    assert update['research_method_status']['learning']['rejected'][0]['reason']=='program_does_not_reproduce_observed_operations'
    with pytest.raises(ValueError):WorkflowProgram.model_validate({'steps':[{'node_id':'x','tool':'shell','query_template':'run code'}]})
    program=WorkflowProgram.model_validate(learning_payload()['workflows'][0]['program'])
    with pytest.raises(ValueError,match='workflow_tool_not_authorized'):
        instantiate_program(program,'New experiment',allowed_tools={'rag'},prefix='known')


def test_approved_frozen_method_compiles_into_new_topic_steps_without_model_supplied_code():
    from app.agents.planner import PlannerAgent
    from app.skills.stages import compile_stage_skills
    from app.research_learning import program_catalog
    item={'skill_id':'approved','name':'Experimental evidence','version':2,'required_tools':['search'],'stages':['planner'],
        'research_program':learning_payload()['workflows'][0]['program'],'prompt_sections':{'prompt':'Find experimental evidence.'}}
    compiled=compile_stage_skills({'resolved_skills':[item],'manually_enabled_skill_ids':['approved']},task_tools={'search'},
        disciplines=[],template='markdown-v1',char_budget=8000)
    assert program_catalog(compiled)[0]['version']==2
    agent=PlannerAgent();agent.stage_skill_compilation=compiled;agent.workflow_catalog_offered=True
    dag=agent._parse_dag({'nodes':[],'workflow_invocations':[{'skill_id':'approved','version':2}]},'Find polymer experiments')
    assert any(node.node_type=='search' and node.query=='Find polymer experiments evaluation' for node in dag.nodes)
    with pytest.raises(ValueError,match='workflow_reference_not_frozen'):
        agent._parse_dag({'nodes':[],'workflow_invocations':[{'skill_id':'approved','version':1}]},'Different topic')


def test_existing_reflection_call_returns_learning_without_an_extra_model_request():
    from app.agents.reflection import ReflectionAgent
    from app.graph.state import Evidence
    from app.research_learning import learning_context
    agent=ReflectionAgent();agent.learning_context=learning_context(observed_state());agent.routed_fallback=None
    response={'total_claims':1,'verified_claims':1,'hallucinated_claims':[],'conflicts':[],
        'citation_coverage':1.,'overall_confidence':.8,'needs_revision':False,'revision_focus':None,'learning':learning_payload()}
    calls=[]
    def generate(**request):
        calls.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(response)),finish_reason='stop')],
            usage=SimpleNamespace(prompt_tokens=100,completion_tokens=100,total_tokens=200))
    agent._client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=generate)))
    result=agent.reflect('Find experiments','An acquired experiment [citation:1].',[
        Evidence(evidence_id='source',content='Acquired experiment',source_url='https://example.org/paper',collected_by='search')])
    assert len(calls)==1 and not result.needs_revision
    assert agent.last_learning==learning_payload()


def test_malformed_learning_is_a_visible_gap_and_does_not_corrupt_research():
    from app.research_learning import learning_context,ingest_learning
    state=observed_state()
    update=ingest_learning(state,{'episodes':{'bad':'shape'},'workflows':5},learning_context(state))
    assert update['research_method_status']['learning']['candidates']==[]
    assert update['research_method_status']['learning']['rejected'][0]['reason']=='learning_fields_invalid'


@pytest.mark.asyncio
async def test_saving_a_candidate_has_one_disabled_effect_and_rejects_removed_sources():
    from app.research_learning import learning_context,ingest_learning,save_workflow_candidate
    from app.skills.parser import parse_skill_markdown
    state=observed_state();state['status']='completed'
    state.update(ingest_learning(state,learning_payload(),learning_context(state)))
    candidate=state['research_method_status']['learning']['candidates'][0]
    saved=[]
    async def get(slug,owner):return next((row for row in saved if row.meta.metadata.slug==slug),None)
    async def create(markdown,owner):
        metadata,_,_=parse_skill_markdown(markdown)
        result=SimpleNamespace(id='saved-id',meta=SimpleNamespace(metadata=metadata),
            content=SimpleNamespace(markdown_content=markdown))
        saved.append(result);return result
    first=await save_workflow_candidate(state,'owner',candidate['candidate_id'],get_existing=get,create=create)
    second=await save_workflow_candidate(state,'owner',candidate['candidate_id'],get_existing=get,create=create)
    assert first['skill_id']==second['skill_id']=='saved-id' and len(saved)==1
    assert not saved[0].meta.metadata.enabled and second['replayed']
    with pytest.raises(ValueError,match='learning_owner_binding_changed'):
        await save_workflow_candidate(state,'other-owner',candidate['candidate_id'],get_existing=get,create=create)
    state['collected_evidence']=[]
    with pytest.raises(ValueError,match='workflow_source_access_changed'):
        await save_workflow_candidate(state,'owner',candidate['candidate_id'],get_existing=get,create=create)
