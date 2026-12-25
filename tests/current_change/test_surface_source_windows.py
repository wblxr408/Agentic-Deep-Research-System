"""One page's evidence must not certify the same caption on another page."""
from copy import deepcopy
import json
from types import SimpleNamespace

from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget
from app.report_surface_review import review_surfaces, surface_repair_decision


POLICY = 'adrs-surface-source-windows-v1'
CONFIRMS = 'The measurement increased.'
REFUTES = 'The measurement decreased.'


class PageAudit:
    def __init__(self):
        self.calls = []
        self.checkpoints = []
        self.budget = ModelTokenBudget(100000)
        self.budget.execution_control = SimpleNamespace(binding={'owner_id':'owner','session_id':'root'},
                                                        check=lambda:None, model_receipt=lambda *a, **kw:True)
        self.source = Evidence(evidence_id='paper', source_type='web', collected_by='browser',
            source_url='https://example.org/paper', content=CONFIRMS+REFUTES,
            acquisition={'pages':[{'number':1,'start':0,'end':len(CONFIRMS)},
                                  {'number':2,'start':len(CONFIRMS),'end':len(CONFIRMS+REFUTES)}]})
        self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.judge)))

    def judge(self, **kwargs):
        payload = json.loads(kwargs['messages'][-1]['content'].splitlines()[1])
        verdicts = []
        for claim in payload['claims']:
            allowed = [''.join(payload['excerpts'][ref-1]['quote'] for ref in passage['excerpt_references'])
                       for passage in claim['passages']]
            self.calls.append(allowed)
            verdicts.append({'claim_id':claim['claim_id'],'passage_number':1,'assessment_kind':'fact',
                             'premise_status':'supported','conclusion_status':'entailed',
                             'status':'supported' if any(CONFIRMS in s for s in allowed) else 'contradicted'})
        reply = json.dumps({'verdicts':verdicts})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply),finish_reason='stop')],
                               usage=SimpleNamespace(prompt_tokens=80,completion_tokens=30,total_tokens=110))

    def review(self, pages, prior=None, *, explanations=None, **options):
        self.media = {'pages':[{'asset_id':asset,'page':n,'evidence_ids':['paper'],'explanation':(explanations or {}).get(n,CONFIRMS)}
                               for asset,n in pages]}
        return review_surfaces({'charts':[]},self.media,[self.source],statistics={},client=self.client,
            model='auditor',budget=self.budget,track_locations=True,source_window_policy=POLICY,
            on_progress=self.checkpoints.append,previous=prior,**options)


def test_two_pages_get_their_own_source_verdict_and_only_the_contradicted_page_needs_editing():
    service = PageAudit()
    result = service.review([('pdf',1),('pdf',2),('alternate-rendering',1)])
    assert result['status'] == 'needs_revision'
    assert service.calls == [[CONFIRMS],[REFUTES]]
    rounds = []
    decision = surface_repair_decision({'charts':[]},service.media,result,rounds,'root')
    assert decision['remaining'] == ['original_page:pdf:2']
    target, = rounds[0]['targets'].values()
    assert [ex['quote'] for ex in target['issues'][0]['excerpts']] == [REFUTES]


def test_identical_text_on_a_different_page_cannot_inherit_support_or_use_the_other_page():
    service = PageAudit()
    approved = service.review([('pdf',1)])
    assert approved['passed']
    repeated = service.review([('alternate-rendering',1)],approved)
    assert repeated['passed'] and len(service.calls) == 1
    changed = service.review([('pdf',2)],approved)
    assert changed['status'] == 'needs_revision'
    assert service.calls[-1] == [REFUTES]


def test_missing_paid_page_response_blocks_only_its_own_frozen_input():
    service = PageAudit()
    first = service.review([('pdf',1)])
    assert first['passed']
    receipt = next(snapshot for snapshot in service.checkpoints if any(
        record.get('dispatch_status')=='dispatch_intent'
        for record in snapshot['fact_audit_progress']['responses'].values()))
    assert service.review([('pdf',1)],deepcopy(receipt))['status'] == 'incomplete'
    assert len(service.calls) == 1
    switched = service.review([('pdf',2)],deepcopy(receipt))
    assert switched['status'] == 'needs_revision'
    assert service.calls == [[CONFIRMS],[REFUTES]]


def test_page_without_a_retained_window_stays_incomplete_without_using_full_text():
    service = PageAudit()
    result = service.review([('pdf',3)])
    assert result['status'] == 'incomplete'
    assert service.calls == []
    assert any(issue['location']=='original_page:pdf:3' for issue in result['issues'])


def test_omitted_markdown_heading_cannot_borrow_another_pages_completed_review():
    service = PageAudit()
    result = service.review([('pdf',1),('pdf',2)],explanations={2:'# Unverified measurement increase'})
    assert result['status'] == 'incomplete'
    assert any(issue['location']=='original_page:pdf:2' for issue in result['issues'])


def test_paid_checkpoints_restore_both_verdicts_without_charging_the_provider_again():
    service = PageAudit()
    pages = [('pdf',1),('pdf',2)]
    service.review(pages)
    paid = deepcopy(service.checkpoints[-1])
    recovered = service.review(pages,paid)
    decision = surface_repair_decision({'charts':[]},service.media,recovered,[],'root')
    assert decision['remaining'] == ['original_page:pdf:2']
    assert service.calls == [[CONFIRMS],[REFUTES]]


def test_owner_exclusion_covers_both_occurrences_without_granting_source_support():
    from app.claim_scope_dependencies import CONTEXT_POLICY
    from app.claim_verification import ESSENTIAL_REVIEW_POLICY, claim_scope_key, extract_claims
    service = PageAudit()
    claim, = extract_claims(CONFIRMS+' [citation:1]')
    scope = {'policy':ESSENTIAL_REVIEW_POLICY,'dependency_policy':CONTEXT_POLICY,'question':'Which result?',
             'exclusions':[{'claim_key':claim_scope_key(claim),'category':'background','reason':'Owner excluded background.'}]}
    review = service.review([('pdf',1),('pdf',2)],review_scope=scope)
    rows = review['claim_audit']['claims']
    assert len(rows)==2 and all(not row['verification_required'] and row['status']!='supported' for row in rows)
    assert not service.calls


def test_page_editor_reserves_audit_work_for_the_contradicted_page_only():
    from app.organization_purpose import REPORT_MATERIAL_POLICY
    from app.report_surface_review import SURFACE_REPAIR_PROGRESS_POLICY, repair_table_cells
    service = PageAudit()
    review = service.review([('pdf',1),('pdf',2)])
    rounds = []
    surface_repair_decision({'charts':[]},service.media,review,rounds,'root')
    allocations = []
    service.budget.resource_scheduler = lambda meter: allocations.append(deepcopy(meter.surface_work))
    def edit(**request):
        cells = json.loads(request['messages'][-1]['content'].splitlines()[1])['cells']
        assert [cell['cell_id'] for cell in cells] == ['original_page:pdf:2']
        reply = json.dumps({'cells':[{'cell_id':cells[0]['cell_id'],'text':REFUTES}]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply),finish_reason='stop')],
                               usage=SimpleNamespace(prompt_tokens=80,completion_tokens=25,total_tokens=105))
    editor = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=edit)))
    candidate = repair_table_cells({'charts':[]},review,media=service.media,client=editor,model='auditor',
        budget=service.budget,on_candidate=lambda *a, **kw:None,record={'raw_model_response':'report'},
        findings={'surface_repair_rounds':rounds},configuration={'report_material_policy':REPORT_MATERIAL_POLICY,
            'surface_repair_progress_policy':SURFACE_REPAIR_PROGRESS_POLICY},evidence=[service.source],reviewed_report_id='report')
    assert candidate['pages'] == [{'cell_id':'original_page:pdf:2','text':REFUTES}]
    assert allocations and all(work['required_surface_claims']==1 and work['audit_batches']==1 for work in allocations)
