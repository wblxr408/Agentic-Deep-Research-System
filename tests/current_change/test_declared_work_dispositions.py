"""A reader-approved paragraph cannot settle the other members of a frozen corpus."""
import json
from types import SimpleNamespace

import pytest

from app.llm_budget import ModelTokenBudget
from app.organization_findings import build_organization_findings
from app.organization_purpose import assemble_module_report
from app.organization_report import build_report_summary
from app.research_delivery import build_delivery_view
from app.report_quality import review_reader_quality,reader_quality_satisfied
from test_corpus_member_supplement import corpus


@pytest.mark.parametrize('case',['unscreened','excluded','stale_source','wrong_scope','source_changed_after_review',
    'all_may_not_exclude_accepted','question_may_exclude_accepted'])
def test_final_reader_gate_and_report_summary_account_for_the_declared_set(case):
    config,sources,accepted=corpus()
    config.update(modules=['landscape'],purpose='comprehensive',effective_weights={},reader_quality_policy='adrs-reader-quality-v1')
    config['reading_mode']='representative' if case=='question_may_exclude_accepted' else 'all'
    config['scope'].update(start_date='2020-01-01',end_date='2025-12-31',disciplines=['Engineering'])
    manifest=config['corpus']['rag_membership']
    manifest['delivery_disposition_policy']='adrs-declared-work-dispositions-v1'
    member=sources[2]
    member.source_title='Historical cache study'
    member.content='Historical cache study\nPublished: 2015-04-01\nThe author compared cache designs.'
    member.acquisition['retained_characters']=len(member.content)
    records=[s.model_dump(mode='json') for s in sources]
    proposal={'output_id':'historic','title':member.source_title,'output_type':'preprint','publication_date':'2015-04-01',
        'title_proof':{'evidence_id':'foreign','quote':member.source_title},
        'date_proof':{'evidence_id':'foreign','quote':'Published: 2015-04-01'}}
    findings=build_organization_findings(config,records,{'outputs':[proposal]} if case!='unscreened' else {})
    findings.update(accepted)
    if case=='stale_source':records[2]['acquisition']['parse_version_id']='new-parse'
    if case=='wrong_scope':findings['pending_records'][0].get('scope_exclusion',{}).update(scope_id='another-scope')
    text='The cache study compares workloads under measured operating conditions.'
    raw=json.dumps({'title':'Cache designs','summary':[],'modules':[{'module_id':'landscape',
        'paragraphs':[{'text':text,'kind':'observation','citations':[1]}]}]})
    report,module=assemble_module_report(raw,config,1)
    coverage={'output_id':'paper-A','destination':'main','paragraph_ids':['landscape:paragraphs:0'],'reason':'Explains the comparison.'}
    if case in ('all_may_not_exclude_accepted','question_may_exclude_accepted'):
        coverage.update(destination='excluded',paragraph_ids=[],reason='Outside the question selected for this chapter.')
    def judge(**request):
        payload=json.loads(request['messages'][1]['content'].splitlines()[1])
        value={'checks':[{'id':key,'status':'satisfied','reason':'The paragraph answers this question.',
            'anchors':[{'paragraph_id':'landscape:paragraphs:0','quote':text}]} for key in payload['criteria']],
            'work_coverage':[coverage]}
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(value)),finish_reason='stop')],
            usage=SimpleNamespace(prompt_tokens=100,completion_tokens=100,total_tokens=200))
    quality=review_reader_quality(question='Compare cache designs.',configuration=config,record=module,findings=findings,evidence=records,
        model='reader',client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=judge))),budget=ModelTokenBudget(40000))
    assert quality.get('global_review_valid') is True,quality
    passed=case in ('excluded','source_changed_after_review','question_may_exclude_accepted')
    excluded=case in ('excluded','source_changed_after_review','question_may_exclude_accepted','all_may_not_exclude_accepted')
    assert reader_quality_satisfied(module,{'reader_quality':quality}) is passed
    assert quality['passed'] is passed
    view=quality['declared_dispositions']
    assert [(row['work_id'],row['status']) for row in view['works']]==[
        ('work-A','unresolved' if case=='all_may_not_exclude_accepted' else 'reported'),
        ('work-B','scope_excluded' if excluded else 'unresolved')]
    assert view['works'][0]['destinations']==[coverage]
    if excluded:
        decision,=view['works'][1]['scope_decisions']
        assert decision['reason_code']=='publication_date_out_of_scope'
        assert any('2015-04-01' in proof['quote'] and proof['parse_version_id']=='parse-current' for proof in decision['basis'])
    else:assert view['works'][1]['reason']
    if case=='source_changed_after_review':records[2]['acquisition']['source_access_revision']=2
    summary=build_report_summary(config,{**findings,'reader_quality':quality,'module_report':module},records)
    projection=summary['corpus']['declared_dispositions']
    if case=='source_changed_after_review':
        assert projection['complete'] is False and projection['works'][1]['status']=='unresolved'
    else:assert projection==view
    delivery=build_delivery_view(task_id='task',execution_id='run',query='Compare cache designs.',report=report,
        citations=[],understanding=None,organization_result={'module_report':module,'report_summary':summary},
        audit={'needs_review':False,'reader_quality':quality})
    assert delivery['delivery_complete'] is (passed and case!='source_changed_after_review')
