from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.graph.compiler import report_node
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded
from app.organization_purpose import REPORT_MATERIAL_POLICY
from app.research_delivery import _apply_surface_corrections
from app.report_surface_review import surface_binding


BASE = [{'chart_id': 'outcomes', 'kind': 'table', 'columns': ['Model', 'Result'],
         'rows': [{'values': [name, 'Unconfirmed result'], 'citation_ids': ['citation:1']}
                  for name in ('Alpha', 'Beta')]}]


class ModelServices:
    def __init__(self):
        self.client = object()
        self.model = 'auditor'
        self.last_context_manifest = self.last_writing_plan = {}
        self.recovery_events = self.last_citations = []
        self.last_usage = None
        self.last_module_report = {'raw_model_response': 'report', 'modules': []}
        self.last_audit = {'needs_review': False}
        self.last_draft = '# Report'
        self.edits = []

    def generate_stream(self, **kwargs):
        return self.last_draft, []

    def retain_candidate(self, *args, **kwargs):
        pass


async def run_surface(monkeypatch, *, fixes, findings=None, incomplete=False, exempt_aside=False):
    service = ModelServices()
    budget = ModelTokenBudget(100000)
    budget.execution_control = SimpleNamespace(check=lambda: None, binding={'session_id': 's', 'owner_id': 'o'})
    evidence = Evidence(evidence_id='ev', source_type='web', collected_by='browser',
                        source_url='https://example.org/paper', content='Both models reached their reported settings.')
    state = {'task_id': None, 'user_query': 'Compare results', 'analysis': 'Source-based findings',
             'session': {}, 'organization_result': deepcopy(findings or {}),
             'organization_research': {'surface_review_policy': 'adrs-report-surfaces-v1',
                                       'surface_repair_progress_policy': 'adrs-reviewed-surface-progress-v1',
                                       'report_material_policy': REPORT_MATERIAL_POLICY},
             'collected_evidence': [evidence.model_dump()],
             'budget_state': {'max_total_tokens': 100000, 'max_wall_clock_seconds': 600}}
    def build_view(**kwargs):
        charts = deepcopy(BASE)
        _apply_surface_corrections(charts, kwargs['organization_result'].get('surface_corrections'))
        return {'charts': charts}

    def audit(text, evidence, **kwargs):
        claims = [{'paragraph_context': p, 'text': p, 'citation_ids': [1], 'excerpts': [],
                   'status': 'supported' if 'Supported result' in p else 'unsupported'}
                  for p in text.split('\n\n')]
        if exempt_aside:
            claims.append({'paragraph_context':claims[0]['paragraph_context'],'text':'An optional suggestion.',
                           'status':'not_checked','verification_required':False})
        return {'claims': claims, 'needs_review': any(c.get('verification_required',True) and c['status'] != 'supported' for c in claims),
                'audit_incomplete': incomplete, 'budget_incomplete': False}

    def edit(view, review, **kwargs):
        failed = [review['paragraph_locations'][row['paragraph_context']] for row in review['claim_audit']['claims']
                  if row.get('verification_required',True) and row['status'] != 'supported']
        service.edits.append(failed)
        pending = fixes[min(len(service.edits)-1, len(fixes)-1)]
        return {'base_binding': surface_binding(view['charts'], None), 'pages': [],
                'cells': [{'cell_id': k, 'text': v} for k, v in zip(failed, pending, strict=True)]}

    monkeypatch.setattr('app.agents.report.ReportAgent', lambda: service)
    monkeypatch.setattr('app.graph.compiler._stage_model_budget', lambda *args: budget)
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state', AsyncMock(side_effect=lambda value: value))
    monkeypatch.setattr('app.organization_statistics.build_statistics', lambda *args, **kwargs: {})
    monkeypatch.setattr('app.organization_statistics.apply_statistics', lambda value, *args: value)
    monkeypatch.setattr('app.organization_report.build_report_summary', lambda *args: None)
    monkeypatch.setattr('app.organization_corpus.build_corpus', lambda *args, **kwargs: None)
    monkeypatch.setattr('app.research_delivery.build_delivery_view', build_view)
    monkeypatch.setattr('app.report_surface_review.audit_report', audit)
    monkeypatch.setattr('app.report_surface_review.repair_table_cells', edit)
    return await report_node(state), service


@pytest.mark.asyncio
async def test_reviewed_cell_progress_continues_and_delivery_keeps_both_edits(monkeypatch):
    result, service = await run_surface(monkeypatch, fixes=[
        ['Supported result for Alpha', 'Still unconfirmed'], ['Supported result for Beta']])
    assert result['status'] == 'completed', result.get('review_status')
    assert service.edits == [['outcomes:0:1', 'outcomes:1:1'], ['outcomes:1:1']]
    charts = deepcopy(BASE)
    _apply_surface_corrections(charts, result['organization_result']['surface_corrections'])
    assert [row['values'][1] for row in charts[0]['rows']] == ['Supported result for Alpha', 'Supported result for Beta']


@pytest.mark.asyncio
async def test_reopening_a_surface_without_supported_progress_leaves_both_gaps_pending(monkeypatch):
    first, edited = await run_surface(monkeypatch, fixes=[['Different words for Alpha', 'Different words for Beta']])
    assert first['status'] == 'paused' and len(edited.edits) == 1
    reopened, resumed = await run_surface(monkeypatch, findings=first['organization_result'],
                                         fixes=[['Still unsupported Alpha', 'Still unsupported Beta']])
    assert reopened['status'] == 'paused' and resumed.edits == []
    assert reopened['organization_result']['surface_review']['continuation']['remaining'] == ['outcomes:0:1','outcomes:1:1']
    diagnosis = reopened['review_status']['pause_diagnosis']
    assert diagnosis.get('surface_continuation', {}).get('remaining') == ['outcomes:0:1', 'outcomes:1:1']
    assert {item['location'] for item in diagnosis['findings']} == {'outcomes:0:1', 'outcomes:1:1'}


@pytest.mark.asyncio
async def test_supported_required_cell_claims_can_progress_with_an_exempt_aside(monkeypatch):
    result, service = await run_surface(monkeypatch, exempt_aside=True, fixes=[
        ['Supported result for Alpha', 'Still unconfirmed'], ['Supported result for Beta']])
    assert result['status'] == 'completed'
    assert service.edits[-1] == ['outcomes:1:1']


def test_reloading_surface_checkpoint_reuses_one_paid_operation_even_if_json_keys_reordered(monkeypatch):
    from app.report_surface_review import repair_table_cells

    calls = []
    def provider(**kwargs):
        calls.append(kwargs)
        reply = json.dumps({'cells': [{'cell_id': 'outcomes:0:1', 'text': 'Supported result'}]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply), finish_reason='stop')])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=provider)))
    client.with_operation = lambda *args, **kwargs: client
    monkeypatch.setattr('app.report_revision.budgeted_client', lambda *args, **kwargs: client)
    budget = ModelTokenBudget(100000)
    budget.execution_control = SimpleNamespace(check=lambda: None, binding={'session_id': 's', 'owner_id': 'o'})
    cell = {'cell_id': 'outcomes:0:1', 'text': 'Unconfirmed result', 'issues': [
        {'text': 'bad claim', 'reason': 'contradicted', 'excerpts': ['Source result'], 'citation_ids': [1]}]}
    findings = {'surface_repair_rounds': [{'targets': {'outcomes:0:1': cell}}],
                'report_editor_sections': {'responses': {}}}
    def checkpoint(raw, *, stage, revision_request):
        findings['report_editor_sections']['responses'][revision_request['binding']] = {
            'raw_model_response': raw, 'revision_request': deepcopy(revision_request)}

    view = {'charts': BASE}
    review = {'binding': surface_binding(BASE, None), 'claim_audit': {'audit_incomplete': False}}
    def run():
        return repair_table_cells(view, review, client=client, model='auditor', budget=budget, on_candidate=checkpoint,
            record={'raw_model_response':'report'}, findings=findings, configuration={'report_material_policy':REPORT_MATERIAL_POLICY,
            'surface_repair_progress_policy':'adrs-reviewed-surface-progress-v1'})

    first = run()
    findings = json.loads(json.dumps(findings, sort_keys=True))
    assert run() == first
    assert len(calls) == 1
    paid = next(iter(findings['report_editor_sections']['responses'].values()))
    budget.calls.append({'status':'settled','content_unit_id':paid['revision_request']['content_unit_id']})
    findings['report_editor_sections']['responses'].clear()
    with pytest.raises(TokenBudgetExceeded, match='paid_response_unavailable'):
        run()
    assert len(calls) == 1


def test_shared_explanations_require_evidence_from_each_original_page(monkeypatch):
    from app.report_surface_review import review_surfaces

    source = Evidence(evidence_id='paper', source_type='web', collected_by='browser',
                      source_url='https://example.org/source', content='Unrelated.Confirmed.',
                      acquisition={'pages':[{'number':1,'start':0,'end':10},{'number':2,'start':10,'end':20}]})
    pages = [{'asset_id':'paper-pdf','page':number,'evidence_ids':['paper'],
              'explanation':'The result is confirmed.'} for number in (1,2)]
    def audit(text, evidence, *, paragraph_source_spans, **kwargs):
        claims = [{'text':p,'paragraph_context':p,'status':'supported' if
                   paragraph_source_spans.get(p,{}).get('paper')==[('original_page',10,20)]
                   else 'unsupported'} for p in text.split('\n\n')]
        return {'needs_review':any(c['status']!='supported' for c in claims),'claims':claims}

    monkeypatch.setattr('app.report_surface_review.audit_report', audit)
    review = review_surfaces({'charts':[]},{'pages':pages},[source],statistics={},client=object(),model='auditor',
                             budget=ModelTokenBudget(100000),track_locations=True)
    assert review['passed'] is False
    assert review['status'] == 'incomplete'
    assert any(issue['location']=='original_page:paper-pdf:1' for issue in review['issues'])
