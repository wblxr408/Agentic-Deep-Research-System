"""Current change: partial factual improvement authorizes the next root-bound edit.

Provider edits and source verdicts are deterministic adapters here. The real
assembly, clause application, repair history, and continuation controller run.
This does not establish live model or database recovery behavior.
"""
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.claim_verification import extract_claims
from app.organization_purpose import REPORT_MATERIAL_POLICY, assemble_module_report
from app.report_revision import revise_report_claims


POLICY = 'adrs-fact-repair-reviewed-clauses-v3'
LEGACY = 'adrs-fact-repair-root-budget-v2'
BASE = ('The prototype was evaluated on the public benchmark. '
        'The cache contains exactly 96 entries for the experiment. '
        'The measured throughput is 120 requests per second. '
        'The measured latency is 40 milliseconds per request.')
EDITS = [('96', '64'), ('120', '80'), ('40', '20')]


def setup_report(policy=POLICY):
    configuration = {'modules': ['landscape'], 'scope': {'topic': 'Cache design'},
                     'purpose': 'research_development',
                     'report_material_policy': REPORT_MATERIAL_POLICY,
                     'report_repair_progress_policy': policy}
    draft = {'title': 'Cache design', 'summary': [], 'modules': [
        {'module_id': 'landscape', 'paragraphs': [
            {'text': BASE, 'kind': 'observation', 'citations': [1]}]}]}
    content, record = assemble_module_report(json.dumps(draft), configuration, 1)
    return configuration, content, record


def verdicts(content, *, incomplete=False):
    claims = extract_claims(content)
    for claim in claims:
        failed = any(before in claim['text'] for before, _ in EDITS)
        claim.update(status='unverifiable' if failed else 'supported',
                     verification_required=True, reason='Source measurement', excerpts=[])
    return {'claims': claims, 'needs_review': any(c['status'] != 'supported' for c in claims),
            'audit_incomplete': incomplete, 'budget_incomplete': False}


def run_repair(monkeypatch, *, policy=POLICY, first_edit=None, interrupted=False):
    configuration, content, record = setup_report(policy)
    calls, candidates = [], []

    def edit(**kwargs):
        text = kwargs['record']['modules'][0]['paragraphs'][0]['text']
        quote, replacement = first_edit if first_edit else next(pair for pair in EDITS if pair[0] in text)
        calls.append((quote, replacement))
        return json.dumps({'repairs': [{'paragraph_id': 'landscape:paragraphs:0',
            'edits': [{'quote': quote, 'replacement': replacement}]}]})

    def audit(content, *args, **kwargs):
        return verdicts(content, incomplete=interrupted and len(calls) == 1)

    monkeypatch.setattr('app.report_revision._reader_edit_response', edit)
    monkeypatch.setattr('app.report_revision.audit_report', audit)
    budget = SimpleNamespace(execution_control=object(), available=lambda _: 100000)
    kwargs = dict(configuration=configuration, statistics=None, evidence=[], client=object(),
                  model='fixture-model', budget=budget, deadline=None, citation_count=1,
                  on_candidate=lambda raw, **value: candidates.append(deepcopy(value)))
    result = revise_report_claims(content, record, verdicts(content), **kwargs)
    return result, calls, candidates, kwargs


@pytest.mark.parametrize('correct_count', ['64', '6'])
def test_same_paragraph_improvements_continue_until_remaining_claims_are_supported(monkeypatch, correct_count):
    monkeypatch.setattr(__name__ + '.EDITS', [('96', correct_count), *EDITS[1:]])
    (content, record, audit), calls, _, _ = run_repair(monkeypatch)
    assert audit['needs_review'] is False
    assert calls == EDITS
    assert audit['repair_outcome'] == 'resolved'
    assert record['repair_rounds'][0]['confirmed_progress'] is True
    assert record['repair_rounds'][1]['confirmed_progress'] is True
    assert f'exactly {correct_count} entries' in content and '80' in content and '20' in content


@pytest.mark.parametrize('edit', [
    ('public benchmark', 'published benchmark'),
    ('The cache contains exactly 96 entries for the experiment. ', ''),
])
def test_supported_side_edits_and_deletions_do_not_authorize_more_repairs(monkeypatch, edit):
    (_, record, audit), calls, _, _ = run_repair(monkeypatch, first_edit=edit)
    assert len(calls) == 1
    assert audit['needs_review'] is True
    assert audit['repair_outcome'] == 'no_progress'
    assert record['repair_rounds'][0]['confirmed_progress'] is False


def test_incomplete_audit_resumes_original_candidate_before_next_semantic_edit(monkeypatch):
    (content, record, audit), calls, candidates, kwargs = run_repair(monkeypatch, interrupted=True)
    assert calls == EDITS[:1]
    assert audit['repair_outcome'] == 'awaiting_audit'
    candidate = next(value for value in reversed(candidates)
                     if value.get('stage') == 'claim_revision_before_audit')
    saved = candidate['record']
    assert saved['repair_rounds'][0]['status'] == 'awaiting_audit'
    monkeypatch.setattr('app.report_revision.audit_report', lambda text, *args, **kw: verdicts(text))
    _, resumed, completed = revise_report_claims(content, saved, verdicts(content), **kwargs)
    assert calls == EDITS
    assert completed['needs_review'] is False
    assert len(resumed['repair_rounds']) == 3


def test_existing_v2_root_keeps_its_whole_paragraph_progress_contract(monkeypatch):
    (_, record, audit), calls, _, _ = run_repair(monkeypatch, policy=LEGACY)
    assert calls == EDITS[:1]
    assert audit['repair_outcome'] == 'no_progress'
    assert record['repair_rounds'][0]['progress_policy'] == LEGACY
