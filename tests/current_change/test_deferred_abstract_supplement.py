"""Follow-up requests spend a reading phase only on works with eligible material."""
import json
from types import SimpleNamespace

import pytest

from app.agents.analyst import AnalystAgent
from app.organization_deep_dive import READING_FIELD_POLICY, task_reading_progress
from test_corpus_member_supplement import corpus


@pytest.mark.parametrize('mode',['only_abstract','mixed','abstract_field_missing'])
def test_dispatches_only_works_and_fields_with_eligible_source_text(monkeypatch,mode):
    configuration,sources,findings=corpus()
    sources=[item for item in sources if item.evidence_id!='full']
    configuration.update(reading_mode='all',reading_field_policy=READING_FIELD_POLICY)
    if mode=='abstract_field_missing':configuration['required_reading_fields']=['method_overview']
    if mode=='mixed':
        findings['scope_result']['outputs'].append({'output_id':'paper-B','title':'Second cache study',
            'affiliations':[],'source_urls':[sources[1].source_url]})
        findings['publication_metadata']['paper-B']={'evidence_ids':['foreign'],'primary_evidence_ids':['foreign']}
    agent=AnalystAgent()
    agent._client=object()
    agent.routed_fallback=None
    agent.context_expansion_bytes=32000
    calls=[]
    monkeypatch.setattr('app.organization_findings.build_organization_findings',lambda *args:findings)

    def provider(client,model,fallback,**request):
        system=request['messages'][0]['content']
        data={}
        if 'Extract only the publication identities' not in request['messages'][1]['content']:
            seed,_=json.JSONDecoder().raw_decode(system.split("<untrusted_data source='retained_publication_records'>\n",1)[1])
            followup='reading_focus' in seed
            outputs=[row['output_id'] for row in seed['outputs']]
            selected={row['evidence_id'] for row in agent.last_context_manifest['sources']}
            calls.append((followup,outputs,selected,seed.get('missing_fields_by_output') or {}))
            cards=[]
            for key in outputs:
                ref='abstract' if key=='paper-A' else 'foreign'
                proof=next((p for p in agent.last_context_manifest['proof_passages']['records'] if p['evidence_id']==ref),None)
                if proof:
                    field='problem' if not followup else 'method_overview' if key=='paper-A' else 'results'
                    cards.append({'output_id':key,'fields':{field:{'text':proof['quote'],'proofs':[{'passage_id':proof['passage_id']}]}}})
            data['technical_cards']=cards
        msg=json.dumps({'analysis_text':'The cache study is described.','organization_data':data})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=msg),finish_reason='stop')]),model,False

    monkeypatch.setattr('app.agents.analyst.call_chat_with_fallback',provider)
    agent.analyze('Read every paper about cache design.',sources,organization_research=configuration)
    followups=[row for row in calls if row[0]]
    items=agent.last_workflow['corpus_progress']['items']
    item=items['paper-A']
    if mode=='abstract_field_missing':
        assert len(followups)==1 and followups[0][1:]==(['paper-A'],{'abstract'},{'paper-A':['method_overview']})
        assert 'method_overview' in item['located_fields'] and 'results' in item['missing_fields']
    else:
        if mode=='only_abstract':
            assert len(calls)==1 and not followups
            assert 'question:deep_dive:conditions:1' not in agent.last_workflow['attempts']
        else:
            assert len(followups)==1 and followups[0][1:3]==(['paper-B'],{'foreign'})
            assert 'results' in items['paper-B']['located_fields']
        assert item['supplementation']['status']=='deferred'
        assert item['supplementation']['reason']=='no_admissible_fulltext'
        assert item['supplementation']['dispatched'] is False
        assert 'results' in item['missing_fields'] and 'problem' in item['located_fields']
        progress=task_reading_progress(agent.last_workflow,configuration=configuration,
            evidence=[s.model_dump(mode='json') for s in sources])
        assert progress['unresolved_supplementation_works']==(2 if mode=='mixed' else 1)
