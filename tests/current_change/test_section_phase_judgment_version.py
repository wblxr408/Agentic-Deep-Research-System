"""A chapter must not inherit a phase proof after the retained parse changes."""
import json
from types import SimpleNamespace

import pytest

from app.report_composition import compose_sections
from app.research_context import evidence_context
from app.research_judgments import build_judgments
from test_corpus_member_supplement import corpus


def test_changed_parse_marks_phase_judgment_missing_in_actual_section_request():
    configuration,sources,_=corpus()
    configuration['research_handoff_policy']='adrs-complete-evidence-handoff-v2'
    source=sources[1]
    _,context=evidence_context([source],'Which cache was measured?',deep=True,max_bytes=16000)
    quote=source.content.split('. ',1)[0]+'.'
    value={'judgment_id':'cache','kind':'inference','question':'Which cache was measured?',
        'conclusion':'The design specified the cache.','observations':quote,
        'reasoning':'The experimental setup identifies the cache.','significance':'Interpret the result in that setting.',
        'basis':[{'evidence_id':source.evidence_id,'quote':quote}],
        'content_placement':{'owner_module':'deep_dive','reason':'Explain the experiment.'}}
    view=build_judgments([value],[source.model_dump(mode='json')],context,configuration=configuration)
    assert len(view['records'])==1
    source.acquisition['parse_version_id']='a-replacement-parse'
    packet={}
    class Delivered(Exception):
        pass
    def capture(**request):
        for msg in request['messages'][1:]:
            payload,_=json.JSONDecoder().raw_decode(msg['content'].split('\n',1)[1])
            packet.update(payload)
        raise Delivered
    with pytest.raises(Delivered):
        compose_sections(question=value['question'],analysis='',configuration=configuration,
            findings={'research_judgments':view},evidence=[source],statistics=None,system_prompt='',
            client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture))),
            model='test',budget=SimpleNamespace(available=lambda stage:100000),on_section=None)
    assert packet['judgments'][0]['basis'][0]['proof_location']=='unavailable'
    assert packet['missing_proofs']==[{'evidence_id':'full','reason':'retained_proof_source_binding_changed'}]
    assert packet['sources']==[]
