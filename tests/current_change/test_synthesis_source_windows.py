"""Exercise the actual post-reading synthesis request with a deterministic provider."""
import json
from types import SimpleNamespace

import pytest

from app.agents.analyst import AnalystAgent
from test_corpus_member_supplement import corpus


def packet(message, name):
    return json.loads(message.split(f"<untrusted_data source='{name}'>\n", 1)[1].split('\n</untrusted_data>', 1)[0])


@pytest.mark.parametrize('allowance,primary_full,expected', [
    (10000,False,{'full'}), (10000,True,{'full'}), (24000,False,{'abstract','full'})])
def test_synthesis_receives_selected_card_originals_and_marks_unseen_proofs(monkeypatch, allowance, primary_full, expected):
    configuration, evidence, findings = corpus()
    # This task has already acquired both versions. Keep the broader work
    # identity as originally extracted from the abstract.
    evidence = evidence[:2]
    if primary_full:
        # The initial primary also contains full text, but the second source
        # provided the experiment that the first reading could not locate.
        evidence[0].acquisition.update(coverage='full_text', research_record={'work_id':'work-A','kind':'fulltext'})
        configuration['corpus']['rag_membership']['members'][0]['record_kind'] = 'fulltext'
        for source, member, representation in zip(evidence, configuration['corpus']['rag_membership']['members'], ('abs','pdf')):
            member['source_url'] = source.source_url = f'https://arxiv.org/{representation}/2501.12345v1'
        findings['scope_result']['outputs'][0]['source_urls'] = [evidence[0].source_url]
    outputs = findings['scope_result']['outputs']
    configuration.update(modules=['landscape'], _post_reading_synthesis=True,
                         research_handoff_policy='adrs-complete-evidence-handoff-v2')
    agent = AnalystAgent()
    agent._client = object()
    agent.routed_fallback = None
    agent.context_expansion_bytes = allowance
    delivered = []

    def provider(client, model, fallback, **request):
        message = request['messages'][1]['content']
        delivered.append((packet(message, 'external_evidence'), packet(message, 'prior_question_analysis')))
        response = json.dumps({'analysis_text':'The design is described in the original.','organization_data':{}})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=response), finish_reason='stop')]), model, False

    monkeypatch.setattr('app.agents.analyst.call_chat_with_fallback', provider)
    fields = {key: {'text': 'This field needs its original source.',
                    'proofs':[{'evidence_id':source.evidence_id,'quote':source.content.split('. ')[0]+'.'}]}
              for key, source in zip(('problem','experimental_design'), evidence)}
    seed = {'outputs':outputs, 'publication_metadata':findings['publication_metadata'],
            '_analysis_handoff':{'technical':{'paper-A':{'fields':fields}},'judgments':[],'prior_records':[]}}
    agent.analyze('Compare the cache design.',evidence,organization_research=configuration,_phase='question',_seed=seed)
    (material,handoff), = delivered
    sources = {source['evidence_id']:source for source in material['sources']}
    assert set(sources) == expected
    assert sources['full']['citation_id'] == 2
    assert any(evidence[1].content.split('. ')[0] in part['quote'] for part in sources['full']['excerpts'])
    bundle, = handoff['records']
    for proof in bundle['proofs']:
        assert proof['in_source_window'] is (proof['evidence_id'] in expected)
    assert sources['full']['assigned_output_ids'] == ['paper-A']
