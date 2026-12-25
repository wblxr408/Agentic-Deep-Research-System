"""The graph may continue a reader edit when one originally failed owner packet now passes."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.graph.compiler import report_node
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.report_content_units import POLICY as UNITS, initialize, reconcile, references
from app.report_material_packets import POLICY as MATERIAL


CONFIG = {'modules':['actions'],'reader_quality_policy':'adrs-reader-quality-v1','reader_material_policy':MATERIAL,
          'content_unit_policy':UNITS,'reader_repair_progress_policy':'adrs-reader-reviewed-progress-v1',
          'reader_material_progress_policy':'adrs-reader-material-progress-v1'}


async def run(monkeypatch, mode):
    evidence = Evidence(evidence_id='source',source_type='web',collected_by='browser',
                        source_url='https://example.org/methods',content='Experimental prerequisites for both trials.')
    state = {'task_id':None,'user_query':'Describe the first experiments','analysis':'Completed acquisition',
             'session':{},'organization_research':deepcopy(CONFIG),'organization_result':{'actions':{'cards':[
                 {'action_id':key,'goal':key+' trial'} for key in ('Alpha','Beta')]}},
             'collected_evidence':[evidence.model_dump()],'budget_state':{'max_total_tokens':150000,'max_wall_clock_seconds':600}}
    if mode=='lost_criterion':
        state['organization_research']['modules'].append('deep_dive')
        state['organization_result']['technical_reading']={'cards':[{'output_id':'Delta','fields':{
            'mechanism':{'text':'A separate mechanism','proofs':[{'evidence_id':'source'}]}}}]}
    structural=mode in {'structural','copied'}
    if structural:
        state['organization_research'].update(research_handoff_policy='adrs-complete-evidence-handoff-v2',
                                              purpose='comprehensive',scope={'topic':'Trial controls'})
    edits = []
    drafts = []

    def record(lines):
        if structural:
            from app.organization_purpose import assemble_module_report
            draft={'title':'Trial controls','summary':[],'modules':[{'module_id':'actions','paragraphs':[
                {'text':s,'kind':'observation','citations':[1]} for s in lines]}]}
            return assemble_module_report(json.dumps(draft),state['organization_research'],1)[1]
        rows=[{'text':s,'rendered_text':s,'kind':'analysis','citations':[1]} for s in lines]
        body='\n\n'.join(lines)
        module={'reader_quality_policy':CONFIG['reader_quality_policy'],'reader_material_policy':MATERIAL,
                'modules':[{'module_id':'actions','paragraphs':rows}],'raw_model_response':body,
                'reading_structure':{'main_markdown':body}}
        initialize(module,CONFIG)
        return module

    initial = ['Alpha trial lacks a control.','Beta trial lacks a control.','Independent context.']
    def judge(**request):
        payload=json.loads(request['messages'][-1]['content'].splitlines()[1])
        if 'current_report' in payload:
            value=deepcopy(payload['current_report'])
            rows=value['modules'][0]['paragraphs']
            index=len(edits)-1
            rows[index]['text']+=' Add the blinded comparison.' if index else ' Add the randomized comparison.'
            if mode=='copied':rows.append(deepcopy(rows[0]))
        elif 'criteria' in payload:
            anchor=payload['paragraphs'][-1]
            value={'checks':[{'id':key,'status':'satisfied','reason':'The global organization works.',
                    'anchors':[{'paragraph_id':anchor['id'],'quote':anchor['text']}]} for key in payload['criteria']],
                   'work_coverage':[],'material_contexts':[{'owner_id':'*','paragraph_ids':[anchor['id']]}]}
        else:
            item=payload['material'][0]
            key=item.get('action_id') or item['output_id']
            target=next((p for p in payload['paragraphs'] if p['text'].startswith(key)),payload['paragraphs'][-1])
            positive=bool(edits and key=='Alpha' or len(edits)>1)
            if mode in {'lost_criterion','lost_final'} and key=='Gamma':positive=True
            if mode=='lost_criterion' and key=='Delta':positive=False
            if mode=='cycle':positive=bool(edits and key==('Alpha' if len(edits)%2 else 'Beta'))
            anchors=[{'paragraph_id':target['id'],'quote':target['text']}]
            value={'status':'satisfied' if positive else 'gap','reason':'Review of the trial control.',
                   'anchors':anchors,'repair':'Explain the control.'}
        content=json.dumps(value)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content),finish_reason='stop')],
                               usage=SimpleNamespace(prompt_tokens=180,completion_tokens=75,total_tokens=255))

    service=SimpleNamespace(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=judge))),
        model='reader',last_module_report=record(initial),last_audit={'needs_review':False},last_draft='Report',
        last_context_manifest={},last_writing_plan={},last_usage=None,recovery_events=[],last_citations=[],
        generate_stream=lambda **kw:('Report',[]),retain_reader_quality=lambda *args:None,
        retain_candidate=lambda raw,**kw:drafts.append((kw['stage'],raw)))
    def edit(**kw):
        previous=kw['module_report']
        old=references(previous)
        edits.append(previous['raw_model_response'])
        if structural:
            from app.report_revision import revise_reader_report
            content,service.last_module_report,service.last_audit=revise_reader_report(
                kw['saved_report'],previous,kw['saved_audit'],question=kw['user_query'],
                findings=kw['organization_findings'],configuration=kw['organization_research'],statistics=None,
                evidence=kw['evidence_list'],client=service.client,model=service.model,budget=budget,
                deadline=None,source_spans={},task_context=None,on_candidate=lambda *a,**opts:None)
            return content,[]
        lines=list(initial)
        if mode in {'valid','new_source','new_material','removed_packet'}:
            lines[0]='Alpha trial uses a randomized control.'
        if mode=='unrelated':lines[-1]='Independent context with extra prose.'
        if mode=='deleted':lines.pop(0)
        if len(edits)>1:lines[1]='Beta trial uses a blinded control.'
        if mode=='cycle':
            lines=[f'Alpha trial at stage {len(edits)}: '+('randomized control.' if len(edits)%2 else 'control missing.'),
                   f'Beta trial at stage {len(edits)}: '+('control missing.' if len(edits)%2 else 'blinded control.'),
                   'Independent context.']
        if mode=='new_material':kw['organization_findings']['actions']['cards'][0]['goal']='Different problem.'
        if mode=='removed_packet':kw['organization_findings']['actions']['cards'][:]=[{'action_id':'Beta','goal':'Beta trial'}]
        if mode in {'lost_criterion','lost_final'}:
            kw['organization_findings']['actions']['cards'][:]=[{'action_id':'Gamma','goal':'New experiment.'}]
            lines[-1]='The edited report leaves an independent question open.'
        if mode=='new_source':state['collected_evidence'][0]['content']='A different study replaced the source.'
        candidate=record(lines)
        locations=list(references(candidate))
        lineage={loc:old[list(old)[i+(mode=='deleted')]] for i,loc in enumerate(locations)}
        reconcile(previous,candidate,lineage)
        service.last_module_report=candidate
        service.last_audit={'needs_review':False}
        return candidate['raw_model_response'],[]
    service.resume_audit=edit
    budget=ModelTokenBudget(150000)
    budget.execution_control=SimpleNamespace(binding={'owner_id':'owner','session_id':'root'},check=lambda:None,
                                              model_receipt=lambda *a,**kw:True)
    monkeypatch.setattr('app.report_material_packets.MAX_RECORDS',1)
    if structural:monkeypatch.setattr('app.report_revision.audit_report',lambda *a,**kw:{'needs_review':False})
    monkeypatch.setattr('app.graph.compiler._stage_model_budget',lambda *a:budget)
    monkeypatch.setattr('app.agents.report.ReportAgent',lambda:service)
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state',AsyncMock(side_effect=lambda v:v))
    monkeypatch.setattr('app.organization_statistics.build_statistics',lambda *a,**kw:{})
    monkeypatch.setattr('app.organization_statistics.apply_statistics',lambda v,*a:v)
    monkeypatch.setattr('app.organization_actions.build_action_view',lambda config,findings,*a,**kw:findings['actions'])
    monkeypatch.setattr('app.organization_report.build_report_summary',lambda *a:None)
    monkeypatch.setattr('app.organization_corpus.build_corpus',lambda *a,**kw:None)
    result=await report_node(state)
    return result,edits,drafts


@pytest.mark.asyncio
async def test_passing_one_original_material_packet_admits_the_next_edit_of_the_same_criterion(monkeypatch):
    result,edits,drafts=await run(monkeypatch,'valid')
    quality=result['organization_result']['reader_quality']
    assert len(edits)==2, (quality['continuation'],quality.get('reason'),quality.get('contract_error'))
    assert ('before_structural_revision',edits[1]) in drafts and 'randomized control' in edits[1]
    assert result['status']=='completed'


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['unrelated','deleted','new_source','new_material','removed_packet','lost_criterion'])
async def test_an_unbound_pass_does_not_admit_another_editor_request(monkeypatch,mode):
    result,edits,_=await run(monkeypatch,mode)
    assert result['status']=='paused'
    quality=result['organization_result']['reader_quality']
    assert len(edits)==1, (quality.get('reason'),quality.get('contract_error'),quality['continuation'])
    assert quality['continuation']['reason']=='reader_revision_no_progress'


@pytest.mark.asyncio
async def test_already_credited_packet_cannot_fund_another_edit_after_it_regresses(monkeypatch):
    result,edits,_=await run(monkeypatch,'cycle')
    assert len(edits)==3
    assert result['status']=='paused'
    assert result['organization_result']['reader_quality']['continuation']['reason']=='reader_revision_no_progress'


@pytest.mark.asyncio
async def test_disappearing_failed_owners_cannot_publish_a_pass_for_a_replacement_packet(monkeypatch):
    result,edits,_=await run(monkeypatch,'lost_final')
    assert result['status']=='paused'
    assert len(edits)==1
    findings=result['review_status']['pause_diagnosis']['findings']
    assert {(row.get('owner_id'),row.get('location')) for row in findings} >= {
        ('actions:Alpha','actions:paragraphs:0'),('actions:Beta','actions:paragraphs:1')}


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,n_edits,status',[('structural',2,'completed'),('copied',1,'paused')])
async def test_default_structural_editor_needs_one_surviving_original_for_the_new_material(mode,n_edits,status,monkeypatch):
    result,edits,_=await run(monkeypatch,mode)
    quality=result['organization_result']['reader_quality']
    assert len(edits)==n_edits,(quality.get('reason'),quality.get('contract_error'),quality.get('continuation'))
    assert result['status']==status
