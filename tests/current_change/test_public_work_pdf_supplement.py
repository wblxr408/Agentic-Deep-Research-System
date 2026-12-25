from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agents.analyst import AnalystAgent
from app.discovery_handoff import TRANSPORT_VERSION
from app.graph import compiler
from app.graph.state import DAGDefinition,Evidence,PlanNode,StepStatus,serialize_dag,deserialize_dag
from app.organization_deep_dive import READING_FIELD_POLICY
from app.organization_purpose import REPORT_MATERIAL_POLICY
from app.planning_control import make_handoff
from app.tool_handoff import accept_results,bound_tool_node,tool_payload

PARENT='https://arxiv.org/abs/2401.12345v2'
TARGET='https://arxiv.org/pdf/2401.12345v2'
PROBLEM='The cache protocol prevents stale writes.'
RESULT='The cache retained 32 successful writes.'


def source(key,url,body,**meta):
    return Evidence(evidence_id=key,content=body,source_url=url,source_title='Cache protocol',collected_by='browser',
        source_type='web',source_backend='pinned-http',acquisition={'requested_url':url,'final_url':url,**meta}).model_dump(mode='json')


def retained_pdf(wrong_version=False):
    stamp='v1' if wrong_version else 'v2'
    text=f'arXiv:2401.12345{stamp} [cs.DC] 2 Jan 2024\nCache protocol\n'+RESULT
    return source('pdf',TARGET,text,format='pdf',coverage='full_text',total_pages=1,retained_pages=1,
        pages=[{'number':1,'start':0,'end':len(text)}])


def setup_root(monkeypatch,parent=PARENT,target=TARGET):
    retained=source('landing',parent,PROBLEM,format='html',coverage='metadata_or_page_text',
        document_links=[target.replace('v2','v1'),target,'https://arxiv.org/pdf/2402.99999v2'])
    config={'modules':['deep_dive'],'scope':{'topic':'cache','entities':[]},'reading_mode':'all',
        'report_material_policy':REPORT_MATERIAL_POLICY,'reading_field_policy':READING_FIELD_POLICY,
        'required_reading_fields':['results'],'publication_metadata_policy':'adrs-publication-fields-v4',
        'public_work_supplement_policy':'adrs-public-versioned-pdf-supplement-v1'}
    dag=DAGDefinition(dag_name='Research',nodes=[PlanNode(node_id='landing-node',node_type='browser',query=parent,status=StepStatus.DONE)])
    state={'task_id':'t','session':{'owner_id':'owner','execution_id':'run'},'user_query':'Read every cache paper.',
        'organization_research':config,'dag':serialize_dag(dag),'collected_evidence':[retained],
        'completed_nodes':['landing-node'],'plan_manifest':{'revision':1,'plan_version':'p','execution_id':'run','steps':[
            {'node_id':'landing-node','node_type':'browser','query':parent,'depends_on':[]}]},
        'accepted_tool_operations':{'old':{'node_id':'landing-node','status':'accepted','evidence_ids':['landing']}},
        'query_understanding':{'research_strategy':{'source_followup':{'version':TRANSPORT_VERSION,
            'max_sources':8,'max_depth':3}}},'budget_state':{'used_total_tokens':1200}}
    findings={'scope_result':{'outputs':[{'output_id':'work','title':'Cache protocol','source_urls':[parent],'affiliations':[]}]},
              'publication_metadata':{'work':{'evidence_ids':['landing']}}}
    monkeypatch.setattr('app.organization_findings.build_organization_findings',lambda *args:deepcopy(findings))
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state',AsyncMock(side_effect=lambda s:s))
    monkeypatch.setattr('app.governance.runtime.RuntimePersistence.persist_analysis_checkpoint',AsyncMock(return_value=8))
    monkeypatch.setattr('app.observability.sse_manager.get_sse_manager',lambda:type('Stream',(),{'publish':AsyncMock()})())
    monkeypatch.setattr(compiler,'_stage_model_budget',lambda *args:None)
    monkeypatch.setattr(compiler,'_channel_budget',lambda *args:(3,60))
    phases=[]
    original=AnalystAgent.analyze
    def phase(agent,query,evidence,*args,**kwargs):
        kind=kwargs.get('_phase')
        if not kind:return original(agent,query,evidence,*args,**kwargs)
        seed=kwargs.get('_seed') or {}
        focus=seed.get('reading_focus') or []
        phases.append((kind,list(focus),[e.evidence_id for e in evidence],deepcopy(seed)))
        agent.last_extraction_status={'status':'returned'}
        from app.evidence_ingestion import retained_evidence_identity
        windows=[]
        for item in evidence:
            identity=retained_evidence_identity(item.model_dump(mode='json'))
            windows.append({'evidence_id':item.evidence_id,'retained_version_id':identity['version_id'],
                'retained_source_id':identity['source_id'],
                'excerpts':[{'start':0,'end':len(item.content),'quote':item.content}]})
        agent.last_context_manifest={'sources':windows}
        agent.last_organization_data={}
        if kind=='question':
            key,ref,quote=('results','pdf',RESULT) if focus else ('problem','landing',PROBLEM)
            agent.last_organization_data={'technical_cards':[{'output_id':'work','fields':{key:{
                'text':quote,'proofs':[{'evidence_id':ref,'quote':quote}]}}}]}
            if focus:
                card=agent.last_organization_data['technical_cards'][0]
                card['fields']['problem']={'text':'A rewritten problem','proofs':[{'evidence_id':'pdf','quote':RESULT}]}
                card['reading_contract']={'profile':'theory','basis':[]}
        return 'Retained reading.'
    monkeypatch.setattr(AnalystAgent,'analyze',phase)
    return state,phases


async def accepted_payload(state,row,monkeypatch,wrong_version=False):
    dag=deserialize_dag(state['dag'])
    node=next(n for n in dag.nodes if n.node_id==row['node_id'])
    binding=make_handoff(state,node,call_allowance=1,seconds=60)
    pdf=retained_pdf(wrong_version)
    payload={'collected_evidence':[pdf],'node_outcomes':[{'node_id':node.node_id,'status':'success','result_count':1}],
             'tool_histories':[{'tool_calls':[{'call_id':'local-browser-call','status':'success'}]}]}
    state['tool_handoffs']={node.node_id:binding}
    monkeypatch.setattr('app.tool_handoff.current_execution',AsyncMock(return_value=True))
    control=type('Control',(),{'tool_receipt':AsyncMock(side_effect=[True,None,False])})()
    monkeypatch.setattr('app.execution_control.current_control',lambda:control)
    dispatched=[]
    async def browser(request):
        dispatched.append(deserialize_dag(request['dag']).nodes[0].query)
        return payload
    request=tool_payload(state,dag,node)
    execute=bound_tool_node(browser)
    state.update(await execute(request))
    update=accept_results(state)
    state.update(await execute(request))
    assert dispatched==[TARGET] and control.tool_receipt.await_count==3
    monkeypatch.setattr('app.execution_control.current_control',lambda:None)
    state['accepted_tool_operations']=update['accepted_tool_operations']
    state['collected_evidence']+=update['collected_evidence']
    state['tool_histories']=update['tool_histories']
    assert not accept_results(state)['collected_evidence']
    return state['accepted_tool_operations'][binding['operation_id']]


@pytest.mark.parametrize('wrong_version',[False,True])
async def test_formal_read_resumes_paid_phases_and_fills_only_a_proven_result(monkeypatch,wrong_version):
    state,phases=setup_root(monkeypatch)
    yielded=await compiler.analyst_node(state)
    rows=(yielded.get('plan_manifest') or {}).get('source_reads') or []
    assert [row['query'] for row in rows]==[TARGET]
    assert rows[0]['depends_on']==['landing-node']
    prior=deepcopy(yielded['analysis_workflow']['completed'])
    assert [kind for kind,*_ in phases]==['extraction','question']
    assert yielded['budget_state']['used_total_tokens']==1200
    state.update(yielded)
    receipt=await accepted_payload(state,rows[0],monkeypatch,wrong_version)
    assert receipt['status']==('rejected' if wrong_version else 'accepted')
    result=await compiler.analyst_node(state)
    workflow=result['analysis_workflow']
    assert result['budget_state']['used_total_tokens']==1200 and result['budget_state']['used_tool_calls']==1
    assert workflow['status']=='completed' and set(prior)<=set(workflow['completed'])
    assert [kind for kind,*_ in phases]==(['extraction','question'] if wrong_version else ['extraction','question','question'])
    item=workflow['corpus_progress']['items']['work']
    if wrong_version:
        assert 'results' in item['missing_fields']
        assert item['supplementation']['status']=='deferred'
    else:
        assert item['located_fields']['results']['evidence_ids']==['pdf']
        assert phases[-1][3]['supplement_evidence_ids']=={'work':['pdf']}


async def test_extensionless_link_from_actual_retained_html_link_records_reaches_technical_card(monkeypatch):
    state,phases=setup_root(monkeypatch)
    acquisition=state['collected_evidence'][0]['acquisition']
    acquisition['document_links']=[]
    acquisition['research_link_records']=[{'url':TARGET,'label':'View PDF','kind':'full_text'}]
    yielded=await compiler.analyst_node(state)
    assert yielded['analysis_workflow']['status']=='awaiting_public_work_read'
    state.update(yielded)
    await accepted_payload(state,yielded['plan_manifest']['source_reads'][0],monkeypatch)
    result=await compiler.analyst_node(state)
    item=result['analysis_workflow']['corpus_progress']['items']['work']
    assert item['located_fields']['results']['evidence_ids']==['pdf']
    assert item['material_availability']=='full_text'


@pytest.mark.parametrize('attribute',['content','source_title'])
async def test_other_source_changes_during_a_read_pause_without_rebilling_paid_stages(monkeypatch,attribute):
    state,phases=setup_root(monkeypatch)
    yielded=await compiler.analyst_node(state)
    state.update(yielded)
    state['collected_evidence'][0][attribute]+=' Changed after extraction.'
    result=await compiler.analyst_node(state)
    assert result['status']=='paused' and result['review_status']['reason']=='analysis_sources_changed'
    assert result['analysis_workflow']['completed']==yielded['analysis_workflow']['completed']
    assert [kind for kind,*_ in phases]==['extraction','question']


async def test_already_retained_linked_fulltext_gets_a_focused_read_without_another_tool(monkeypatch):
    state,phases=setup_root(monkeypatch)
    state['collected_evidence'].append(retained_pdf())
    result=await compiler.analyst_node(state)
    assert result['analysis_workflow']['status']=='completed'
    assert result['analysis_workflow']['corpus_progress']['items']['work']['located_fields']['results']['evidence_ids']==['pdf']
    assert not (result.get('plan_manifest') or {}).get('source_reads')


async def test_synthesis_receives_the_new_source_and_supported_result_after_resume(monkeypatch):
    from app.research_judgments import VERSION
    state,phases=setup_root(monkeypatch)
    state['query_understanding']['research_strategy']['version']=VERSION
    state['organization_research']['research_handoff_policy']='adrs-complete-evidence-handoff-v2'
    state.update(await compiler.analyst_node(state))
    await accepted_payload(state,state['plan_manifest']['source_reads'][0],monkeypatch)
    result=await compiler.analyst_node(state)
    assert result['analysis_workflow']['status']=='completed'
    _,_,refs,seed=phases[-1]
    assert 'pdf' in refs
    proof=seed['_analysis_handoff']['technical']['work']['fields']['results']['proofs'][0]
    assert proof['evidence_id']=='pdf' and proof['quote']==RESULT
    assert retained_pdf()['content'][proof['start']:proof['end']]==RESULT and proof['phase_retained_version_id']
    assert seed['_analysis_handoff']['technical']['work']['fields']['problem']['text']==PROBLEM
    followup=result['analysis_workflow']['completed']['question:deep_dive:conditions:1']
    card=followup['organization_data']['technical_cards'][0]
    assert set(card['fields'])=={'results'} and 'reading_contract' not in card


@pytest.mark.parametrize('old_url',[TARGET.replace('v2','v1'),'https://lab.example/unrelated-paper.pdf'])
async def test_retained_other_version_link_does_not_supply_current_version_fields(monkeypatch,old_url):
    state,phases=setup_root(monkeypatch)
    other=retained_pdf(wrong_version=True)
    state['collected_evidence'][0]['acquisition']['document_links'].append(old_url)
    other.update(evidence_id='old-pdf',source_url=old_url)
    other['acquisition'].update(requested_url=old_url,final_url=old_url)
    state['collected_evidence'].append(other)
    result=await compiler.analyst_node(state)
    assert [row['query'] for row in (result.get('plan_manifest') or {}).get('source_reads',[])]==[TARGET]
    assert not any(focus for _,focus,*_ in phases)


async def test_preexisting_access_gap_keeps_an_unchanged_paid_phase_reusable(monkeypatch):
    state,phases=setup_root(monkeypatch)
    state['evidence_access_gaps']=[{'evidence_id':'unrelated','reason':'already_unavailable'}]
    state.update(await compiler.analyst_node(state))
    await accepted_payload(state,state['plan_manifest']['source_reads'][0],monkeypatch)
    result=await compiler.analyst_node(state)
    assert result['analysis_workflow']['status']=='completed'
    assert [kind for kind,*_ in phases]==['extraction','question','question']


async def test_legacy_number_without_supported_stamp_validation_leaves_a_gap_before_dispatch(monkeypatch):
    state,phases=setup_root(monkeypatch,PARENT.replace('2401.12345','hep-th/9901001'),TARGET.replace('2401.12345','hep-th/9901001'))
    result=await compiler.analyst_node(state)
    assert not (result.get('plan_manifest') or {}).get('source_reads')
    assert 'results' in result['analysis_workflow']['corpus_progress']['items']['work']['missing_fields']


@pytest.mark.parametrize('linked_url',['https://arxiv.org/pdf/hep-th/9901001v1','https://lab.example/other-paper.pdf'])
async def test_legacy_versioned_parent_cannot_import_results_from_a_retained_attachment(monkeypatch,linked_url):
    state,phases=setup_root(monkeypatch,'https://arxiv.org/abs/hep-th/9901001v2','https://arxiv.org/pdf/hep-th/9901001v2')
    state['collected_evidence'][0]['acquisition']['document_links'].append(linked_url)
    body='arXiv:hep-th/9901001v1 [hep-th] 2 Jan 2000\n'+RESULT
    state['collected_evidence'].append(source('pdf',linked_url,body,format='pdf',coverage='full_text',
        total_pages=1,retained_pages=1,pages=[{'number':1,'start':0,'end':len(body)}]))
    result=await compiler.analyst_node(state)
    item=result['analysis_workflow']['corpus_progress']['items']['work']
    assert 'results' in item['missing_fields'] and 'results' not in item['located_fields']
    assert not any(focus for _,focus,*_ in phases)
    assert not (result.get('plan_manifest') or {}).get('source_reads')


def test_public_synthesis_delivers_the_result_original_in_a_single_source_window(monkeypatch):
    from app.graph.state import deserialize_evidence
    from app.evidence_ingestion import retained_evidence_identity
    # Only the phase calls use the actual provider request below.
    with monkeypatch.context() as setup:
        state,_=setup_root(setup)
    config={**state['organization_research'],'modules':['landscape'],'_post_reading_synthesis':True,
        'research_handoff_policy':'adrs-complete-evidence-handoff-v2'}
    landing=state['collected_evidence'][0]
    pdf=retained_pdf()
    fields={}
    for key,record,quote in [('problem',landing,PROBLEM),('results',pdf,RESULT)]:
        identity=retained_evidence_identity(record)
        start=record['content'].index(quote)
        fields[key]={'text':quote,'proofs':[{'evidence_id':record['evidence_id'],'quote':quote,'start':start,
            'end':start+len(quote),'phase_retained_version_id':identity['version_id'],'phase_retained_source_id':identity['source_id']}]}
    seed={'outputs':[{'output_id':'work','title':'Cache protocol','source_urls':[PARENT]}],
        'publication_metadata':{'work':{'evidence_ids':['landing']}},
        '_analysis_handoff':{'technical':{'work':{'fields':fields}},'judgments':[],'prior_records':[]}}
    messages=[]
    def provider(client,model,fallback,**request):
        messages.append(request['messages'][1]['content'])
        response=json.dumps({'analysis_text':'Located result.','organization_data':{}})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=response),finish_reason='stop')]),model,False
    monkeypatch.setattr('app.agents.analyst.call_chat_with_fallback',provider)
    agent=AnalystAgent()
    agent._client=object()
    agent.routed_fallback=None
    agent.context_expansion_bytes=10000
    agent.analyze('Compare cache results.',[deserialize_evidence(row) for row in [landing,pdf]],
                  organization_research=config,_phase='question',_seed=seed)
    def packet(name):
        return json.loads(messages[0].split(f"<untrusted_data source='{name}'>\n",1)[1].split('\n</untrusted_data>',1)[0])
    sources=packet('external_evidence')['sources']
    assert [row['evidence_id'] for row in sources]==['pdf']
    assert any(RESULT in part['quote'] for part in sources[0]['excerpts'])
    proofs=packet('prior_question_analysis')['records'][0]['proofs']
    assert {row['evidence_id']:row['in_source_window'] for row in proofs}=={'pdf':True,'landing':False}


async def test_revocation_while_pdf_is_pending_stops_before_any_repeat_model_request(monkeypatch):
    state,phases=setup_root(monkeypatch)
    state.update(await compiler.analyst_node(state))
    checked={**state,'collected_evidence':state['collected_evidence'],'analysis_workflow':None,'analysis':'',
        'organization_result':None,'verification':None,'evidence_access_gaps':[{'evidence_id':'withdrawn','reason':'revoked'}]}
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state',AsyncMock(return_value=checked))
    result=await compiler.analyst_node(state)
    assert result['status']=='paused' and result['review_status']['reason']=='analysis_sources_changed'
    assert not (result.get('analysis_workflow') or {}).get('completed')
    assert [kind for kind,*_ in phases]==['extraction','question']


async def test_resume_before_dispatch_retains_the_same_plan_and_paid_phases(monkeypatch):
    state,phases=setup_root(monkeypatch)
    yielded=await compiler.analyst_node(state)
    assert yielded['analysis_workflow']['status']=='awaiting_public_work_read'
    state.update(yielded)
    resumed=await compiler.analyst_node(state)
    assert resumed['analysis_workflow']==yielded['analysis_workflow']
    assert [kind for kind,*_ in phases]==['extraction','question']
    assert (resumed.get('plan_manifest') or state['plan_manifest'])==yielded['plan_manifest']


@pytest.mark.parametrize('denied',['browser','corpus','ambiguous_version','different_work','missing_receipt','no_capacity'])
async def test_unapproved_or_unidentified_source_never_creates_a_read(monkeypatch,denied):
    state,phases=setup_root(monkeypatch)
    if denied=='browser':state['guardrail_decision']={'enabled_tools':[]}
    elif denied=='corpus':state['organization_research']['corpus']={'collection_mode':'seeds_only'}
    elif denied=='ambiguous_version':state['collected_evidence'][0]['acquisition']['document_links']=[TARGET.removesuffix('v2')]
    elif denied=='different_work':state['collected_evidence'][0]['acquisition']['document_links']=[TARGET.replace('12345','12346')]
    elif denied=='missing_receipt':state['accepted_tool_operations']={}
    else:monkeypatch.setattr(compiler,'_channel_budget',lambda *args:(0,60))
    result=await compiler.analyst_node(state)
    assert not (result.get('plan_manifest') or {}).get('source_reads')
    assert 'results' in result['analysis_workflow']['corpus_progress']['items']['work']['missing_fields']
    if denied!='corpus':assert not any(focus for _,focus,*_ in phases)
