"""A reviewed report must leave its original budget available to its last table."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.db.report_delivery import candidate_input_binding, report_binding
from app.graph.compiler import report_node
from app.graph.state import Evidence
from app.organization_purpose import REPORT_MATERIAL_POLICY
from app.query_understanding import identity
from app.research_delivery import _apply_surface_corrections
from app.report_surface_review import SURFACE_REPAIR_PROGRESS_POLICY


async def run_reviewed_table(monkeypatch, allowance, *, split_audit=False):
    evidence = Evidence(evidence_id='source', content='The measured result was four.', collected_by='browser',
                        source_type='web', source_url='https://example.org/results')
    body = '\n\n'.join(f'Reported measurement {number} was supported by the paper [citation:1].' for number in range(80))
    module = {'raw_model_response': body, 'reading_structure': {'main_markdown':body,'appendix_markdown':''},
              'modules':[], 'reader_quality_policy':'adrs-reader-quality-v1'}
    quality = {'policy':'adrs-reader-quality-v1','status':'satisfied','passed':True,
               'report_content_id':identity(module['reading_structure'])}
    state = {'task_id':None, 'user_query':'Compare the results', 'analysis':'Completed synthesis', 'session':{},
             'collected_evidence':[evidence.model_dump()], 'organization_result':{'module_report':module},
             'organization_research':{'report_material_policy':REPORT_MATERIAL_POLICY,
                 'reader_quality_policy':quality['policy'], 'surface_review_policy':'adrs-report-surfaces-v1',
                 'surface_repair_progress_policy':SURFACE_REPAIR_PROGRESS_POLICY},
             'budget_state':{'budget_policy_version':4,'max_total_tokens':allowance,'max_wall_clock_seconds':600}}
    state['organization_result']['report_candidate_draft'] = {
        'module_report':module,'raw_model_response':body,'content':body,'binding':report_binding(state),
        'input_binding':candidate_input_binding(state),'review_status':'not_reviewed','model':'source-reviewer'}
    chart = {'chart_id':'measure','kind':'table','columns':['Experiment','Result'],
             'rows':[{'values':['Trial','Five units'], 'citation_ids':['citation:1']}]}
    def view(**kwargs):
        charts = [deepcopy(chart)]
        _apply_surface_corrections(charts, kwargs['organization_result'].get('surface_corrections'))
        return {'charts':charts}

    charged = []
    def provider(**kwargs):
        charged.append(kwargs)
        reply = json.dumps({'cells':[{'cell_id':'measure:0:1','text':'Four units'}]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply),finish_reason='stop')],
                               usage=SimpleNamespace(prompt_tokens=180,completion_tokens=40,total_tokens=220))

    agent = SimpleNamespace(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=provider))),
        model='source-reviewer',last_context_manifest={},last_writing_plan={},last_usage=None,recovery_events=[],
        last_citations=[],last_module_report=module,last_audit={'needs_review':False,'module_contract':module},
        last_draft=body,generate_stream=lambda **kwargs:(body,[]),retain_candidate=lambda *args,**kwargs:None,
        retain_reader_quality=lambda *args:None)
    observed = []
    def audit(text, evidence, **kwargs):
        # Read the real allocation consumed by this source-review request.
        meter = kwargs['client'].budget
        meter.available('audit')
        observed.append(meter.phase_events[-1]['demand']['units']['writing'])
        supported = 'Four units' in text
        claim={'claim_id':'claim:1','paragraph_context':text,'text':text,'citation_ids':[1],'verification_required':True,
               'excerpts':[{'text':evidence[0].content}], 'status':'supported' if supported else 'unsupported'}
        claims=[claim]
        batches=[{'claim_ids':['claim:1'],'status':'response_received','split_depth':0}]
        if split_audit:
            claims.append({**claim,'claim_id':'claim:2','text':'The second experimental condition differs.'})
            batches=[{'claim_ids':['claim:1','claim:2'],'status':'retry_split_scheduled','split_depth':0},
                     {'claim_ids':['claim:1'],'status':'response_received','split_depth':1},
                     {'claim_ids':['claim:2'],'status':'response_received','split_depth':1}]
        return {'claims':claims, 'batching':{'batches':batches},'needs_review':not supported, 'audit_incomplete':False}
    root = SimpleNamespace(binding={'session_id':'s','owner_id':'o'},check=lambda:None,model_receipt=lambda *args,**kwargs:True)
    monkeypatch.setattr('app.execution_control.current_control',lambda:root)
    monkeypatch.setattr('app.agents.report.ReportAgent',lambda:agent)
    monkeypatch.setattr('app.organization_statistics.build_statistics',lambda *args, **kwargs:{})
    monkeypatch.setattr('app.organization_statistics.apply_statistics',lambda value,*args:value)
    monkeypatch.setattr('app.organization_report.build_report_summary',lambda *args:None)
    monkeypatch.setattr('app.organization_corpus.build_corpus',lambda *args,**kwargs:None)
    monkeypatch.setattr('app.organization_deep_dive.task_reading_progress',lambda *args,**kwargs:{})
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state', AsyncMock(side_effect=lambda value:value))
    monkeypatch.setattr('app.report_quality.review_reader_quality',lambda **kwargs:deepcopy(quality))
    monkeypatch.setattr('app.research_delivery.build_delivery_view',view)
    monkeypatch.setattr('app.report_surface_review.audit_report',audit)
    result = await report_node(state)
    return result, charged, observed


@pytest.mark.asyncio
async def test_last_table_can_spend_its_share_after_eighty_report_claims_already_passed(monkeypatch):
    result, calls, review_writing = await run_reviewed_table(monkeypatch, 30000)
    assert result['status']=='completed', result['organization_result']['surface_review']
    assert len(calls)==1
    assert result['organization_result']['surface_corrections']['cells']==[{'cell_id':'measure:0:1','text':'Four units'}]
    assert review_writing[-1]==0


@pytest.mark.asyncio
async def test_final_table_keeps_an_undersized_root_paused_without_charging_the_editor(monkeypatch):
    result, calls, review_writing = await run_reviewed_table(monkeypatch, 3000)
    assert result['status']=='paused' and not calls
    assert result['organization_result']['surface_review']['passed'] is False
    assert review_writing == [0]


@pytest.mark.asyncio
async def test_cell_with_two_observed_source_batches_keeps_room_for_both_before_charging(monkeypatch):
    result, calls, _ = await run_reviewed_table(monkeypatch, 13000, split_audit=True)
    assert result['status']=='paused' and not calls
    assert result['organization_result']['surface_review']['repair_reason']=='reader_revision_context_budget'
