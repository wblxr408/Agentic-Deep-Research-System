"""Current TODO 5.3: reader edits follow reviewed progress under one root.

The report and reader services stand in for paid model calls. The real graph
decides whether to edit, stop, checkpoint, and publish its resulting state.
"""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.graph.compiler import report_node
from app.graph.state import Evidence
from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded
from app.query_understanding import identity


POLICY = 'adrs-reader-reviewed-progress-v1'


class ReaderServices:
    def __init__(self, verdicts):
        self.verdicts = verdicts
        self.edits = 0
        self.reviews = 0
        self.checkpoints = []
        self.client = object()
        self.model = 'test-reader'
        self.last_context_manifest = {}
        self.last_writing_plan = {}
        self.last_usage = None
        self.recovery_events = []
        self.last_citations = []
        self.last_module_report = self.record()
        self.last_audit = {'needs_review': False}
        self.last_draft = '# Report\n\nEvidence-backed analysis.'

    def record(self):
        return {'raw_model_response': f'draft-{self.edits}', 'modules': [],
                'reader_quality_policy': 'adrs-reader-quality-v1',
                'reading_structure': {'main_markdown': f'Analysis version {self.edits}'}}

    def generate_stream(self, **kwargs):
        return self.last_draft, []

    def resume_audit(self, **kwargs):
        prior = deepcopy(kwargs['module_report'])
        self.edits += 1
        self.last_module_report = self.record()
        # Model editing changes the report; bookkeeping belongs to production.
        from app.report_revision import _carry_repair_history
        _carry_repair_history(prior, self.last_module_report, kwargs['organization_research'])
        self.last_module_report['reader_revision'] = {'attempts': 1}
        self.last_audit = {'needs_review': False}
        self.last_draft = f'# Report\n\nReviewed revision {self.edits}.'
        return self.last_draft, []

    def retain_candidate(self, raw, **kwargs):
        self.checkpoints.append(deepcopy(kwargs))

    def retain_reader_quality(self, value):
        pass

    def review(self, **kwargs):
        statuses = self.verdicts[min(self.reviews, len(self.verdicts) - 1)]
        self.reviews += 1
        passed = all(value == 'satisfied' for value in statuses.values())
        return {'policy': 'adrs-reader-quality-v1', 'passed': passed,
                'status': 'satisfied' if passed else 'needs_revision',
                'global_review_valid': True, 'binding': f'review-{self.edits}',
                'report_content_id': identity(kwargs['record']['reading_structure']),
                'checks': [{'id': key, 'status': value, 'reason': key,
                            'anchors': [{'paragraph_id': 'summary:0', 'quote': f'analysis-{key}'}]}
                           for key, value in statuses.items()]}


async def run_report(monkeypatch, service, *, control=None):
    evidence = Evidence(evidence_id='ev-reader', source_type='web', collected_by='browser',
                        source_url='https://example.org/paper', content='Evidence for the analysis.')
    state = {'task_id': None, 'user_query': 'Compare evidence and explain conclusions',
             'analysis': 'Source-based findings.', 'session': {}, 'organization_result': {},
             'organization_research': {'reader_quality_policy': 'adrs-reader-quality-v1',
                                       'reader_repair_progress_policy': POLICY},
             'collected_evidence': [evidence.model_dump()],
             'budget_state': {'max_total_tokens': 100000, 'max_wall_clock_seconds': 600}}
    budget = ModelTokenBudget(100000)
    budget.execution_control = control or SimpleNamespace(check=lambda: None)
    monkeypatch.setattr('app.agents.report.ReportAgent', lambda: service)
    monkeypatch.setattr('app.graph.compiler._stage_model_budget', lambda *args: budget)
    monkeypatch.setattr('app.source_lifecycle.current_synthesis_state', AsyncMock(side_effect=lambda value: value))
    monkeypatch.setattr('app.organization_statistics.build_statistics', lambda *args, **kwargs: {})
    monkeypatch.setattr('app.organization_statistics.apply_statistics', lambda value, *args: value)
    monkeypatch.setattr('app.organization_report.build_report_summary', lambda *args: None)
    monkeypatch.setattr('app.organization_corpus.build_corpus', lambda *args, **kwargs: None)
    monkeypatch.setattr('app.organization_deep_dive.task_reading_progress', lambda *args, **kwargs: {})
    monkeypatch.setattr('app.report_quality.review_reader_quality', service.review)
    return await report_node(state)


@pytest.mark.asyncio
async def test_second_edit_is_admitted_after_a_failed_reader_criterion_is_resolved(monkeypatch):
    service = ReaderServices([
        {'depth': 'gap', 'reading': 'gap'},
        {'depth': 'satisfied', 'reading': 'gap'},
        {'depth': 'satisfied', 'reading': 'satisfied'},
    ])
    result = await run_report(monkeypatch, service)
    assert result['status'] == 'completed', result.get('review_status')
    assert service.edits == 2
    assert service.reviews == 3
    assert result['organization_result']['module_report']['reader_repair_rounds'][-1]['status'] == 'resolved'


@pytest.mark.asyncio
async def test_reworded_unresolved_review_stops_with_original_gap_visible(monkeypatch):
    service = ReaderServices([{'depth': 'gap', 'reading': 'satisfied'}])
    result = await run_report(monkeypatch, service)
    assert result['status'] == 'paused'
    assert service.edits == 1
    quality = result['organization_result']['reader_quality']
    assert quality['continuation']['reason'] == 'reader_revision_no_progress'
    assert quality['checks'][0]['status'] == 'gap'
    diagnosis = result['review_status']['pause_diagnosis']
    assert diagnosis.get('reader_continuation', {}).get('reason') == 'reader_revision_no_progress'
    assert diagnosis['findings']


@pytest.mark.asyncio
async def test_root_control_can_stop_next_edit_after_progress(monkeypatch):
    service = ReaderServices([
        {'depth': 'gap', 'reading': 'gap'},
        {'depth': 'satisfied', 'reading': 'gap'},
    ])
    def check():
        if service.edits:
            raise TokenBudgetExceeded('root_deadline_expired')
    result = await run_report(monkeypatch, service, control=SimpleNamespace(check=check))
    assert result['status'] == 'paused'
    assert service.edits == 1
    assert result['review_status']['reason'] == 'root_deadline_expired'


@pytest.mark.asyncio
async def test_global_pass_cannot_resolve_an_unreviewed_material_gap(monkeypatch):
    class MaterialServices(ReaderServices):
        def review(self, **kwargs):
            quality = super().review(**kwargs)
            if self.reviews == 1:
                quality['checks'][0]['material_gaps'] = [
                    {'packet_id': 'technical:0', 'owner_ids': ['paper:1'], 'status': 'gap'}]
                quality['material_review_complete'] = True
            return quality
    service = MaterialServices([
        {'mechanisms': 'gap', 'reading': 'satisfied'},
        {'mechanisms': 'satisfied', 'reading': 'gap'},
        {'mechanisms': 'satisfied', 'reading': 'satisfied'},
    ])
    result = await run_report(monkeypatch, service)
    assert service.edits == 1
    assert result['status'] == 'paused'
    assert result['organization_result']['reader_quality']['continuation']['reason'] == 'reader_revision_no_progress'
