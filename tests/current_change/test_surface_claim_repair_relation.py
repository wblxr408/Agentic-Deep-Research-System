"""The original surface issue must be answered by the same source review as its correction."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.graph.compiler import report_node
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.organization_purpose import REPORT_MATERIAL_POLICY
from app.research_delivery import _apply_surface_corrections


OLD = ['Precision reached ninety percent.', 'Recall increased under every load.', 'Delay fell under every load.']
NEW = ['Precision reached sixty percent.', 'Recall increased under light load.', 'Delay fell under light load.']
OTHER = 'The evaluation used eight threads.'
POLICY = 'adrs-surface-claim-repair-relation-v1'


class Trial:
    def __init__(self, monkeypatch, initial, edits, relation='direct_correction'):
        self.initial = initial
        self.edits = edits
        self.relation = relation
        self.batches = []
        self.edit_inputs = []
        self.saved = []
        self.budget = ModelTokenBudget(180000)
        self.budget.execution_control = SimpleNamespace(check=lambda:None,
            model_receipt=lambda *a,**kw:True, binding={'owner_id':'owner','session_id':'root'})
        self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.answer)))
        self.model = 'surface-reader'
        self.last_context_manifest = self.last_writing_plan = {}
        self.recovery_events = self.last_citations = []
        self.last_usage = None
        self.last_module_report = {'raw_model_response':'report','modules':[]}
        self.last_audit = {'needs_review':False}
        self.last_draft = '# Report'
        self.source = Evidence(evidence_id='paper', source_type='web', collected_by='browser',
            source_url='https://example.org/paper',content=' '.join([*NEW,OTHER]))
        self.config = {'surface_review_policy':'adrs-report-surfaces-v1',
            'surface_repair_progress_policy':'adrs-reviewed-surface-progress-v1',
            'surface_source_window_policy':'adrs-surface-source-windows-v1',
            'surface_repair_relation_policy':POLICY,'report_material_policy':REPORT_MATERIAL_POLICY}
        monkeypatch.setattr('app.agents.report.ReportAgent',lambda:self)
        monkeypatch.setattr('app.graph.compiler._stage_model_budget',lambda *a:self.budget)
        monkeypatch.setattr('app.source_lifecycle.current_synthesis_state',AsyncMock(side_effect=lambda value:value))
        monkeypatch.setattr('app.organization_statistics.build_statistics',lambda *a,**kw:{})
        monkeypatch.setattr('app.organization_statistics.apply_statistics',lambda value,*a:value)
        monkeypatch.setattr('app.organization_report.build_report_summary',lambda *a:None)
        monkeypatch.setattr('app.organization_corpus.build_corpus',lambda *a,**kw:None)
        monkeypatch.setattr('app.research_delivery.build_delivery_view',self.view)
        async def persist(_,session,state,**kwargs):
            self.saved.append(deepcopy(state['organization_result']))
            return len(self.saved)
        monkeypatch.setattr('app.governance.runtime.RuntimePersistence.persist_model_checkpoint',persist)

    def generate_stream(self, **kwargs):
        return self.last_draft, []

    def retain_candidate(self, raw, **kwargs):
        self.on_candidate({'raw_model_response':raw,'stage':kwargs['stage'],
            'revision_request':kwargs.get('revision_request')})

    def view(self, **kwargs):
        charts = [{'chart_id':'results','kind':'table','columns':['Setup','Outcome'],
            'rows':[{'values':['Trial',self.initial],'citation_ids':['citation:1']}]}]
        _apply_surface_corrections(charts,kwargs['organization_result'].get('surface_corrections'))
        return {'charts':charts}

    def answer(self, **request):
        data=json.loads(request['messages'][-1]['content'].splitlines()[1])
        if 'cells' in data:
            self.edit_inputs.append(data['cells'])
            result={'cells':[{'cell_id':'results:0:1','text':self.edits[len(self.edit_inputs)-1]}]}
        else:
            self.batches.append(data)
            verdicts=[]
            for row in data['claims']:
                item={'claim_id':row['claim_id'],'passage_number':1,'reason':'Check experimental conditions.',
                    'assessment_kind':'fact','premise_status':'supported','conclusion_status':'entailed',
                    'status':'unsupported' if any(s in row['text'] for s in OLD) else 'supported'}
                if self.relation is not None:
                    relation=self.relation(row,data) if callable(self.relation) else self.relation
                    item['repair_relations']=[{'obligation_id':pair['obligation_id'],'relation':relation,
                        'reason':'The original experimental outcome was compared under its stated conditions.'}
                        for pair in row.get('repair_obligations',[])]
                verdicts.append(item)
            result={'verdicts':verdicts}
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)),finish_reason='stop')],
            usage=SimpleNamespace(prompt_tokens=120,completion_tokens=30,total_tokens=150))

    async def run(self, findings=None):
        return await report_node({'task_id':None,'user_query':'Which outcomes held in the experiment?',
            'analysis':'Source-based findings','session':{},'organization_research':self.config,
            'organization_result':deepcopy(findings or {}),'collected_evidence':[row.model_dump() for row in
                getattr(self,'sources',[self.source])],
            'budget_state':{'max_total_tokens':180000,'max_wall_clock_seconds':600}})


@pytest.mark.asyncio
@pytest.mark.parametrize('first_count',[1,2])
async def test_supported_corrections_in_one_cell_admit_remaining_original_claims(monkeypatch,first_count):
    initial=' '.join(OLD)
    first=' '.join([*NEW[:first_count],*OLD[first_count:]])
    trial=Trial(monkeypatch,initial,[first,' '.join(NEW)])
    result=await trial.run()
    assert result['status']=='completed',result.get('review_status')
    assert len(trial.edit_inputs)==2
    remaining=trial.edit_inputs[1][0]['issues']
    assert len(remaining)==len(OLD)-first_count
    assert all(any(sentence in issue['text'] for issue in remaining) for sentence in OLD[first_count:])
    pairs=[pair for batch in trial.batches for row in batch['claims'] for pair in row.get('repair_obligations',[])]
    assert all(any(old in p['original_claim'] and new in p['candidate_claim'] for p in pairs)
               for old,new in zip(OLD,NEW,strict=True))


@pytest.mark.asyncio
@pytest.mark.parametrize('candidate,relation',[(OTHER,'different_claim'),(NEW[0],None),
    (NEW[0],'uncertain'),('','direct_correction')])
async def test_missing_or_unanswered_original_issue_blocks_even_when_current_text_is_supported(monkeypatch,candidate,relation):
    initial=' '.join([OLD[0],NEW[1]])
    trial=Trial(monkeypatch,initial,[' '.join(filter(None,[candidate,NEW[1]]))],relation)
    result=await trial.run()
    assert result['status']=='paused'
    reviewed=result['organization_result']['surface_review']
    assert reviewed['continuation']['remaining']==['results:0:1'] and not reviewed['passed']
    assert len(trial.edit_inputs)==1


@pytest.mark.asyncio
async def test_resume_paid_surface_comparison_reuses_its_response_and_edits_only_the_remaining_issue(monkeypatch):
    trial=Trial(monkeypatch,' '.join(OLD[:2]),[' '.join([NEW[0],OLD[1]]),' '.join(NEW[:2])])
    await trial.run()
    paid=next((record for record in trial.saved if (record.get('surface_repair_rounds') or [{}])[-1].get('status')=='awaiting_review'
        and any(item.get('raw_response') and item.get('repair_bindings') for item in
                (record['surface_review'].get('fact_audit_progress') or {}).get('responses',{}).values())),None)
    assert paid is not None,'The corrected claim needs a paid comparison with its original issue.'
    resumed=Trial(monkeypatch,trial.initial,[' '.join(NEW[:2])])
    result=await resumed.run(paid)
    assert result['status']=='completed'
    assert len(resumed.edit_inputs)==1 and OLD[1] in resumed.edit_inputs[0][0]['issues'][0]['text']
    assert all(OLD[0] not in p['original_claim'] for b in resumed.batches for r in b['claims']
               for p in r.get('repair_obligations',[]))


@pytest.mark.asyncio
async def test_same_candidate_text_on_two_pages_closes_only_the_issue_answered_in_its_own_window(monkeypatch):
    trial=Trial(monkeypatch,'',[])
    pages={'pages':[{'asset_id':'pdf','page':n,'evidence_ids':['paper'],'explanation':OLD[0]} for n in [1,2]]}
    left=NEW[0]+' The result is from experiment one.'
    right=NEW[0]+' The source is describing a different experiment.'
    trial.source=trial.source.model_copy(update={'content':left+right,'acquisition':{'pages':[
        {'number':1,'start':0,'end':len(left)},{'number':2,'start':len(left),'end':len(left+right)}]}})
    monkeypatch.setattr('app.source_media_explanations.explain_source_pages',lambda media,*a,**kw:media)
    monkeypatch.setattr('app.research_delivery.build_delivery_view',lambda **kw:{'charts':[]})
    def provider(**request):
        payload=json.loads(request['messages'][-1]['content'].splitlines()[1])
        if 'cells' in payload:
            trial.edit_inputs.append(payload['cells'])
            rows=[{'cell_id':r['cell_id'],'text':NEW[0]} for r in payload['cells']]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({'cells':rows})),finish_reason='stop')])
        return trial.answer(**request)
    def quotes(row,batch):
        return [batch['excerpts'][n-1]['quote'] for p in row['passages'] for n in p['excerpt_references']]
    trial.relation=lambda row,batch:('different_claim' if right in quotes(row,batch) else 'direct_correction')
    trial.client.chat.completions.create=provider
    result=await trial.run({'source_media':pages})
    assert result['status']=='paused'
    assert result['organization_result']['surface_review']['continuation']['remaining']==['original_page:pdf:2']
    compared=[(p['location'],quotes(r,batch)) for batch in trial.batches
              for r in batch['claims'] for p in r.get('repair_obligations',[])]
    assert sorted(compared)==[('original_page:pdf:1',[left]),('original_page:pdf:2',[right])]


@pytest.mark.asyncio
async def test_interrupted_comparison_keeps_original_obligation_without_replaying_an_unknown_dispatch(monkeypatch):
    trial=Trial(monkeypatch,' '.join(OLD[:2]),[' '.join([NEW[0],OLD[1]]),' '.join(NEW[:2])])
    await trial.run()
    receipt=next(record for record in trial.saved if (record.get('surface_repair_rounds') or [{}])[-1].get('status')=='awaiting_review'
        and any(item.get('dispatch_status')=='dispatch_intent' and item.get('repair_bindings') for item in
                (record['surface_review'].get('fact_audit_progress') or {}).get('responses',{}).values()))
    resumed=Trial(monkeypatch,trial.initial,[])
    result=await resumed.run(receipt)
    assert result['status']=='paused' and not resumed.edit_inputs
    assert all(not row.get('repair_obligations') for batch in resumed.batches for row in batch['claims'])
    assert result['organization_result']['surface_review']['continuation']['remaining']==['results:0:1']


@pytest.mark.asyncio
async def test_same_citation_number_rebound_to_another_source_cannot_answer_the_frozen_issue(monkeypatch):
    trial=Trial(monkeypatch,' '.join(OLD[:2]),[' '.join([NEW[0],OLD[1]]),' '.join(NEW[:2])])
    other=trial.source.model_copy(update={'evidence_id':'second','source_url':'https://example.org/other'})
    trial.sources=[trial.source,other]
    await trial.run()
    saved=next(record for record in trial.saved if (record.get('report_candidate') or {}).get('stage')=='before_surface_revision_review')
    resumed=Trial(monkeypatch,trial.initial,[' '.join(NEW[:2])])
    resumed.sources=[other,trial.source]
    result=await resumed.run(saved)
    assert result['status']=='paused' and not resumed.edit_inputs
    assert not resumed.batches


@pytest.mark.asyncio
async def test_later_cell_edit_cannot_drop_a_previously_corrected_original_claim(monkeypatch):
    other='Memory use reached sixty percent.'
    trial=Trial(monkeypatch,' '.join(OLD[:2]),[' '.join([NEW[0],OLD[1]]),' '.join([other,NEW[1]])],
                lambda row,data:'different_claim' if other in row['text'] else 'direct_correction')
    result=await trial.run()
    assert len(trial.edit_inputs)==2
    assert result['status']=='paused'
    decision=result['organization_result']['surface_review']['continuation']
    assert decision['remaining']==['results:0:1']
    assert any(OLD[0] in item['original_claim'] for item in decision['unverified_originals'])


@pytest.mark.asyncio
async def test_copying_an_already_supported_detail_to_the_failed_sentence_cannot_buy_progress(monkeypatch):
    trial=Trial(monkeypatch,' '.join([OLD[0],NEW[1]]),[' '.join([NEW[1],NEW[1]])])
    result=await trial.run()
    assert result['status']=='paused'
    assert result['organization_result']['surface_review']['continuation']['remaining']==['results:0:1']


@pytest.mark.asyncio
async def test_surface_pause_shows_each_lost_original_and_independent_current_failure(monkeypatch):
    original=[
        '评估声称在全部实验条件下准确率始终达到百分之九十。',
        '评估声称在每一种负载条件下都能持续提高召回率。',
        '评估声称在每一种负载条件下都能明显降低响应延迟。',
    ]
    reasons=['原表只报告了轻载时的准确率。','高负载时的召回率缺少原始记录。','原始测量未给出响应延迟。']
    monkeypatch.setitem(globals(),'OLD',original)
    trial=Trial(monkeypatch,' '.join(original),[' '.join([OTHER,NEW[0],original[2]])],'different_claim')
    def respond(**request):
        response=trial.answer(**request)
        data=json.loads(response.choices[0].message.content)
        if 'verdicts' in data:
            for verdict,row in zip(data['verdicts'],trial.batches[-1]['claims'],strict=True):
                for sentence,reason in zip(original,reasons,strict=True):
                    if sentence in row['text']:
                        verdict['reason']=reason
            response.choices[0].message.content=json.dumps(data,ensure_ascii=False)
        return response
    trial.client.chat.completions.create=respond
    result=await trial.run()
    assert result['status']=='paused'
    findings=result['review_status']['pause_diagnosis']['findings']
    displayed=[(s,item['detail']) for item in findings if item['location']=='results:0:1'
               for s in original if s in item['text']]
    assert sorted(displayed)==sorted(zip(original,reasons,strict=True))
