"""The selected reading window, including its occurrence, follows a field into writing."""
import json
from types import SimpleNamespace

import pytest

from app.agents.analyst import AnalystAgent
from app.organization_deep_dive import READING_FIELD_POLICY, reconcile_retained_technical
from app.research_context import reading_source_spans
from app.research_judgments import VERSION, handoff_spans
from test_corpus_member_supplement import corpus


@pytest.fixture
def run(monkeypatch):
    configuration, sources, findings = corpus()
    configuration.update(reading_mode='all',reading_field_policy=READING_FIELD_POLICY,
                         research_handoff_policy='adrs-complete-evidence-handoff-v2')
    agent = AnalystAgent()
    agent._client = object()
    agent.routed_fallback = None
    agent.research_strategy = {'version':VERSION}
    repeated = 'The experiment recorded a fixed cooling interval.'
    hidden = 'The control unit used a different calibration protocol.'
    full = sources[1]
    full.content = repeated + '\n'+hidden+'\n' + ('Additional apparatus details. '*50) + '\n'+repeated
    full.acquisition['retained_characters'] = len(full.content)
    second = full.content.rindex(repeated)
    import app.research_context as context
    ranges = context._ranges

    # A deterministic retrieval choice. Both equal passages are visible in the
    # follow-up, with distinct request-local IDs. The calibration line is absent.
    def windows(source, query, deep, focus=None, located_spans=None):
        if source.evidence_id == 'full' and focus:
            return [('evaluation',0,len(repeated)), ('evaluation',second,second+len(repeated))]
        return ranges(source,query,deep,focus,located_spans)
    monkeypatch.setattr(context,'_ranges',windows)
    monkeypatch.setattr('app.organization_findings.build_organization_findings',lambda *args: findings)
    calls = []

    def provider(client, model, fallback, **request):
        message = request['messages'][1]['content']
        manifest = agent.last_context_manifest
        if 'Extract only the publication identities' in message:
            data = {}
        elif 'prior_question_analysis' in message:
            calls.extend(manifest['analysis_handoff']['records'])
            data = {'interpretations':[], 'module_summaries':[]}
        else:
            passages = manifest['proof_passages']['records']
            followup = 'targeted follow-up for missing experimental fields' in request['messages'][0]['content']
            if followup:
                match = next(p for p in passages if p['evidence_id']=='full' and p['start']==second)
                fields = {'experimental_design':{'text':repeated,'proofs':[{'passage_id':match['passage_id']}]},
                          'results':{'text':hidden,'proofs':[{'evidence_id':'full','quote':hidden}]}}
            else:
                match = next(p for p in passages if p['evidence_id']=='abstract')
                fields = {'problem':{'text':match['quote'],'proofs':[{'passage_id':match['passage_id']}]}}
            data = {'technical_cards':[{'output_id':'paper-A','fields':fields}]}
        value = json.dumps({'analysis_text':'Cache analysis.','organization_data':data,'research_judgments':[]})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value),finish_reason='stop')]),model,False

    monkeypatch.setattr('app.agents.analyst.call_chat_with_fallback',provider)
    agent.analyze('Read every paper about cache design.',sources,organization_research=configuration)
    view = reconcile_retained_technical(configuration,findings,[s.model_dump(mode='json') for s in sources],agent.last_workflow)
    return agent, sources, view, calls, repeated, second


def test_unseen_literal_does_not_close_a_field_gap(run):
    agent, _, view, _, _, _ = run
    assert 'results' in agent.last_workflow['corpus_progress']['items']['paper-A']['missing_fields']
    assert not view['cards'][0]['fields']['results']['proofs']


def test_checkpoint_rebuild_retains_single_batch_and_exact_followup_passage(run):
    _, _, view, _, repeated, second = run
    fields = view['cards'][0]['fields']
    assert fields['problem']['proofs']
    assert fields['experimental_design']['proofs'][0]['start'] == second
    assert fields['experimental_design']['proofs'][0]['quote'] == repeated


def test_synthesis_and_writing_preserve_the_selected_occurrence(run):
    agent, sources, view, records, repeated, second = run
    bundle = next(row for row in records if row['kind']=='technical_evidence_bundle')
    proof_id, = bundle['fields']['experimental_design']['proof_ids']
    assert next(row['start'] for row in bundle['proofs'] if row['proof_id']==proof_id) == second
    assert ('complete_technical_record',second,second+len(repeated)) in handoff_spans({'records':records},sources)['full']
    spans = reading_source_spans(view,sources,agent.last_workflow)
    assert [p for p in spans['full'] if p[0]=='experimental_design'] == [('experimental_design',second,second+len(repeated))]


def test_writing_does_not_recover_unchecked_raw_quotes_when_cards_are_unavailable(run):
    agent, sources, _, _, _, _ = run
    assert reading_source_spans(None,sources,agent.last_workflow) == {}
