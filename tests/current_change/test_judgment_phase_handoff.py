"""Check the evidence actually sent alongside a prior research judgment."""
import json
from types import SimpleNamespace

import pytest

from app.agents.analyst import AnalystAgent
from app.organization_deep_dive import READING_FIELD_POLICY
from app.research_judgments import VERSION
from test_corpus_member_supplement import corpus


@pytest.mark.parametrize('version_changed',[False,True])
def test_synthesis_keeps_verified_judgment_occurrence_or_marks_unavailable(monkeypatch,version_changed):
    configuration,sources,findings=corpus()
    configuration.update(reading_mode='all',reading_field_policy=READING_FIELD_POLICY,
        research_handoff_policy='adrs-complete-evidence-handoff-v2')
    source=sources[0]
    quote='The authors measured the same cache under both operating conditions.'
    source.content=quote+'\n'+('Other measurements were collected separately. '*36)+'\n'+quote
    source.acquisition['retained_characters']=len(source.content)
    second=source.content.rindex(quote)
    agent=AnalystAgent()
    agent._client=object()
    agent.routed_fallback=None
    agent.research_strategy={'version':VERSION}
    from app import research_context
    standard=research_context._ranges
    def windows(item,query,deep,focus=None,located_spans=None):
        if item.evidence_id=='abstract':
            if located_spans:return [('retained_field_proof',start,end) for _,start,end in located_spans]
            return [('measurement',0,len(quote)),('measurement',second,second+len(quote))]
        return standard(item,query,deep,focus,located_spans)
    monkeypatch.setattr(research_context,'_ranges',windows)
    monkeypatch.setattr('app.organization_findings.build_organization_findings',lambda *args:findings)
    delivered=[]
    def provider(client,model,fallback,**request):
        message=request['messages'][1]['content']
        manifest=agent.last_context_manifest
        judgments=[];data={}
        if 'prior_question_analysis' in message:
            delivered.append((manifest['analysis_handoff']['records'],manifest['sources']))
        elif 'Extract only the publication identities' not in message:
            if 'targeted follow-up for missing experimental fields' in request['messages'][0]['content']:
                if version_changed:
                    source.acquisition['parse_version_id']='a-different-parse-of-the-same-material'
            else:
                passages=manifest['proof_passages']['records']
                first=next(p for p in passages if p['evidence_id']=='abstract' and p['start']==0)
                chosen=next(p for p in passages if p['evidence_id']=='abstract' and p['start']==second)
                data={'technical_cards':[{'output_id':'paper-A','fields':{
                    'problem':{'text':quote,'proofs':[{'passage_id':first['passage_id']}]}}}]}
                judgments=[{'judgment_id':'conditions','kind':'inference','question':'Which conditions were compared?',
                    'conclusion':'Both conditions appear in the same study.','observations':quote,
                    'reasoning':'The repeated measurement compares operating conditions.',
                    'significance':'Conditions delimit the interpretation.',
                    'basis':[{'passage_id':chosen['passage_id']}],'related_output_ids':['paper-A']}]
        response=json.dumps({'analysis_text':'The cache comparison is described.','organization_data':data,
            'research_judgments':judgments})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=response),finish_reason='stop')]),model,False
    monkeypatch.setattr('app.agents.analyst.call_chat_with_fallback',provider)
    agent.analyze('Read every paper about cache design.',sources,organization_research=configuration)
    (records,material),=delivered
    judgment=next(row for row in records if row['kind']=='judgment_candidate')
    proof,=judgment['basis']
    if version_changed:
        assert proof['in_source_window'] is False
        assert 'start' not in proof
    else:
        assert proof['start']==second
        assert proof['in_source_window'] is True
        assert any(part['start']<=second<second+len(quote)<=part['end'] for row in material
            if row['evidence_id']=='abstract' for part in row['excerpts'])
