"""Evaluate admission from the existing fact review, with a deterministic provider."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.claim_verification import audit_report
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.organization_purpose import assemble_module_report, REPORT_MATERIAL_POLICY
from app.report_revision import revise_report_claims


FIRST = 'The engine doubles throughput under sustained load.'
SECOND = 'Every workload shows half the original latency.'
OTHER = 'The evaluation used eight worker threads.'
CORRECT = 'The engine improves throughput for small batches by ten percent.'
LAST = 'Only small batches show a latency improvement.'
POLICY = 'adrs-fact-repair-relation-v1'
QUESTION = 'What changed in throughput and latency under load?'


class Trial:
    def __init__(self, monkeypatch, *, relation, change=CORRECT, after_edit_supported=True, original=FIRST):
        self.relation=relation
        self.original=original
        self.change=change
        self.after_edit_supported=after_edit_supported
        self.edits=[]
        self.batches=[]
        self.candidates=[]
        self.checkpoints=[]
        self.config={'modules':['landscape'],'scope':{'topic':QUESTION},'purpose':'research_development',
            'report_material_policy':REPORT_MATERIAL_POLICY,'report_repair_progress_policy':'adrs-fact-repair-reviewed-clauses-v3',
            'report_repair_relation_policy':POLICY}
        raw=json.dumps({'title':'Controlled evaluation','summary':[],'modules':[{'module_id':'landscape',
            'paragraphs':[{'text':self.original+' '+SECOND,'kind':'observation','citations':[1]}]}]})
        self.text,self.record=assemble_module_report(raw,self.config,1)
        self.evidence=[Evidence(evidence_id='ev',source_type='web',source_url='https://example.org/trial',
            collected_by='browser',content=' '.join([CORRECT,OTHER,LAST]))]
        self.client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.judge)))
        self.budget=ModelTokenBudget(180000)
        self.budget.execution_control=SimpleNamespace(binding={'session_id':'root','owner_id':'owner'},
            check=lambda:None,model_receipt=lambda *a,**kw:True)
        monkeypatch.setattr('app.report_revision._reader_edit_response',self.edit)

    def judge(self, **request):
        data=json.loads(request['messages'][-1]['content'].splitlines()[1])
        self.batches.append(data)
        values=[]
        for row in data['claims']:
            text=row['text'].replace('\\.','.')
            failed=self.original in text or SECOND in text or self.change in text and not self.after_edit_supported
            item={'claim_id':row['claim_id'],'status':'unsupported' if failed else 'supported',
                  'reason':'The source addresses small batches, not a general speedup.',
                  'assessment_kind':'fact','premise_status':'supported','conclusion_status':'entailed','passage_number':1}
            if self.relation is not None:
                item['repair_relations']=[{'obligation_id':p['obligation_id'],'relation':self.relation,
                    'reason':'Comparison of the original claim and candidate under the supplied conditions.'}
                    for p in row.get('repair_obligations',[])]
                if item['repair_relations'] and self.relation in {'duplicate','wrong_id'}:
                    answer={**item['repair_relations'][0],'relation':'direct_correction'}
                    item['repair_relations']=([answer,answer] if self.relation=='duplicate'
                                              else [{**answer,'obligation_id':'another issue'}])
            if row.get('allowed_method_ids'):
                item.update(method_id=row['allowed_method_ids'][0],assessment_kind='task_method',conclusion_status='frozen_task_only')
            values.append(item)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({'verdicts':values})),
            finish_reason='stop')],usage=SimpleNamespace(prompt_tokens=150,completion_tokens=50,total_tokens=200))

    def edit(self, **kwargs):
        quote,replacement=(self.original,self.change) if not self.edits else (SECOND,LAST)
        self.edits.append((quote,replacement))
        return json.dumps({'repairs':[{'paragraph_id':'landscape:paragraphs:0','edits':[{'quote':quote,'replacement':replacement}]}]})

    def run(self, *, stop_before_review=False):
        def checkpoint(raw,**kw):
            self.candidates.append(deepcopy(kw))
            if stop_before_review and kw.get('stage')=='claim_revision_before_audit':
                raise InterruptedError('candidate saved')
        from app.claim_verification import module_paragraph_kinds
        initial=audit_report(self.text,self.evidence,client=self.client,model='fact-reader',
            paragraph_kinds=module_paragraph_kinds(self.record),task_context={'task-input:request':{'query':QUESTION}})
        return revise_report_claims(self.text,self.record,initial,configuration=self.config,statistics=None,
            evidence=self.evidence,client=self.client,model='fact-reader',budget=self.budget,deadline=None,citation_count=1,
            task_context={'task-input:request':{'query':QUESTION}},audit_options={'on_progress':self.checkpoints.append},
            on_candidate=checkpoint)


@pytest.mark.parametrize('relation,change,supported,count',[
    ('different_claim',OTHER,True,1),(None,CORRECT,True,1),('uncertain',CORRECT,True,1),
    ('unrecognized',CORRECT,True,1),('direct_correction',CORRECT,False,1),
    ('duplicate',CORRECT,True,1),('wrong_id',CORRECT,True,1),
    ('direct_correction',CORRECT,True,2),('supported_narrowing',CORRECT,True,2),
    ('direct_correction','',True,1)])
def test_only_supported_corrections_answering_the_original_problem_admit_another_edit(monkeypatch,relation,change,supported,count):
    trial=Trial(monkeypatch,relation=relation,change=change,after_edit_supported=supported)
    _,record,audit=trial.run()
    assert len(trial.edits)==count,(audit.get('repair_outcome'),audit.get('revision_attempt'),audit.get('errors'),
                                   [(row['status'],row['reason']) for row in audit['claims']])
    if count==1:
        assert audit['repair_outcome']=='no_progress'
    else:
        assert audit['needs_review'] is False
        packet=next(pair for batch in trial.batches for row in batch['claims'] for pair in row.get('repair_obligations',[])
                    if pair['original_claim'].replace('\\.','.').startswith(FIRST))
        assert packet['question']==QUESTION and SECOND in packet['original_paragraph'].replace('\\.','.')
        assert 'small batches' in packet['original_reason']
        assert record['repair_rounds'][0]['confirmed_progress'] is True


def resume(trial, *, paid=None):
    from app.agents.report import ReportAgent
    from app.claim_verification import module_paragraph_kinds
    saved=next(c for c in trial.candidates if c.get('stage')=='claim_revision_before_audit')
    candidate=saved['record']
    body=saved['content']
    source_only=audit_report(body,trial.evidence,model='fact-reader',client=trial.client,
        paragraph_kinds=module_paragraph_kinds(candidate),paragraph_source_context=candidate.get('source_audit_context'))
    agent=ReportAgent()
    agent._client=trial.client
    agent.model='fact-reader'
    agent.request_budget=trial.budget
    agent.on_candidate=lambda value:None
    citations=agent._build_citations(trial.evidence)
    report=body+'\n\n---\n\n## References\n\n'+agent._build_reference_list(citations)
    before=len(trial.batches)
    agent.resume_audit(user_query=QUESTION,evidence_list=trial.evidence,saved_report=report,
        saved_citations=[c.model_dump() for c in citations],saved_audit=source_only,module_report=candidate,
        organization_research=trial.config,organization_statistics=None,technical_reading=None,analysis_workflow=None,
        report_context=None,writing_plan=None,organization_findings={'fact_audit_progress':paid or {}})
    return agent.last_audit,trial.batches[before:]


def test_resume_with_plain_source_support_reviews_only_the_still_unanswered_comparison(monkeypatch):
    trial=Trial(monkeypatch,relation='different_claim',change=OTHER)
    trial.run(stop_before_review=True)
    audit,calls=resume(trial)
    assert len(trial.edits)==1 and audit['repair_outcome']=='no_progress'
    assert [len(call['claims']) for call in calls]==[1]
    assert calls[0]['claims'][0]['text'].replace('\\.','.').startswith(OTHER)


def test_resume_recovers_a_paid_comparison_even_if_other_batch_members_have_source_verdicts(monkeypatch):
    trial=Trial(monkeypatch,relation='different_claim',change=OTHER)
    trial.run()
    paid=json.loads(json.dumps(trial.checkpoints[-1],sort_keys=True))
    audit,calls=resume(trial,paid=paid)
    assert len(trial.edits)==1 and audit['repair_outcome']=='no_progress'
    assert calls==[]


def test_unavailable_paid_response_keeps_the_original_fact_comparison_pending(monkeypatch):
    trial=Trial(monkeypatch,relation='different_claim',change=OTHER)
    trial.run()
    paid=deepcopy(trial.checkpoints[-1])
    for response in paid['responses'].values():
        response.pop('raw_response',None)
        response['dispatch_status']='dispatch_attempted'
    audit,calls=resume(trial,paid=paid)
    assert audit['audit_incomplete'] and len(trial.edits)==1 and calls==[]


def test_same_candidate_with_a_different_original_problem_needs_its_own_comparison(monkeypatch):
    first=Trial(monkeypatch,relation='different_claim',change=OTHER)
    first.run()
    second=Trial(monkeypatch,relation='different_claim',change=OTHER,
                 original='The experiment reported a reduction in power draw.')
    second.run(stop_before_review=True)
    audit,calls=resume(second,paid=first.checkpoints[-1])
    assert len(calls)==1 and len(second.edits)==1 and audit['repair_outcome']=='no_progress'
    pair,=calls[0]['claims'][0]['repair_obligations']
    assert pair['original_claim'].replace('\\.','.').startswith(second.original)


def test_switching_to_a_new_supported_side_detail_outside_the_failed_sentence_does_not_admit_an_edit(monkeypatch):
    trial=Trial(monkeypatch,relation='direct_correction',change=OTHER)
    trial.text,trial.record=assemble_module_report(json.dumps({'title':'Methods','summary':[],'modules':[
        {'module_id':'landscape','paragraphs':[{'kind':'observation','citations':[1],
        'text':'Researchers evaluated small batches. '+FIRST+' '+SECOND}]}]}),trial.config,1)
    def change_side(**kw):
        trial.edits.append(OTHER)
        return json.dumps({'repairs':[{'paragraph_id':'landscape:paragraphs:0',
            'edits':[{'quote':'Researchers evaluated small batches.','replacement':OTHER}]}]})
    monkeypatch.setattr('app.report_revision._reader_edit_response',change_side)
    _,_,audit=trial.run()
    assert audit['repair_outcome']=='no_progress' and len(trial.edits)==1
    assert not any(row.get('repair_obligations') for batch in trial.batches for row in batch['claims'])


def test_task_method_support_cannot_authorize_scientific_repair_progress(monkeypatch):
    trial=Trial(monkeypatch,relation='direct_correction',change='The owner requested a latency study.')
    trial.text,trial.record=assemble_module_report(json.dumps({'title':'Methods','summary':[],'modules':[
        {'module_id':'landscape','paragraphs':[{'kind':'gap','citations':[],'text':FIRST+' '+SECOND}]}]}),trial.config,1)
    _,_,audit=trial.run()
    assert any(r['status']=='supported' and r.get('support_basis')=='task_method' for r in audit['claims'])
    assert audit['repair_outcome']=='no_progress' and len(trial.edits)==1
