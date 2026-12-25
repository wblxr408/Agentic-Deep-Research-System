"""The chapter writer receives the retained passage that justified an argument."""
import json
from types import SimpleNamespace

import pytest

from app.organization_purpose import REPORT_MATERIAL_POLICY
from app.report_composition import compose_sections


QUOTE = 'Accuracy was 80%.'
TEXT = f'Single-machine baseline. {QUOTE}\n\nIndependent method on eight machines. {QUOTE}'
SECOND = TEXT.rindex(QUOTE)


class RequestRecorded(Exception):
    """Stop after observing the real chapter request at its transport boundary."""


def chapter_packet(proof, text=TEXT):
    packets = {}

    def capture(**request):
        for message in request['messages'][1:]:
            data = message['content'].split('\n', 1)[1]
            value, _ = json.JSONDecoder().raw_decode(data)
            packets.update(value)
        raise RequestRecorded

    source = SimpleNamespace(evidence_id='paper', source_url='https://example.org/paper',
        content=text, acquisition={'coverage':'full_text','parse_version_id':'v2'})
    findings = {'research_judgments':{'records':[{'judgment_id':'j1','basis':[{'evidence_id':'paper','quote':QUOTE,**proof}],
        'content_placement':{'owner_module':'deep_dive','reason':'Explain the experiment'}}]}}
    with pytest.raises(RequestRecorded):
        compose_sections(question='How did the method perform?', analysis='', statistics=None,
            configuration={'modules':['deep_dive'],'report_material_policy':REPORT_MATERIAL_POLICY},
            findings=findings, evidence=[source], system_prompt='', model='test',
            client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=capture))),
            budget=SimpleNamespace(available=lambda stage:1_000_000), on_section=None)
    return packets


def test_chapter_receives_the_analysis_window_even_when_the_source_repeats_the_quote():
    packet = chapter_packet({'start':SECOND,'end':SECOND+len(QUOTE),'parse_version_id':'v2'})
    proof = packet['judgments'][0]['basis'][0]
    assert (proof['start'], proof['end']) == (SECOND, SECOND+len(QUOTE))
    assert [part['text'] for part in packet['sources'][0]['excerpts']] == [
        'Independent method on eight machines. '+QUOTE]


@pytest.mark.parametrize('proof',[
    {'start':SECOND+1,'end':SECOND+1+len(QUOTE)},
    {'start':SECOND,'end':SECOND+len(QUOTE),'parse_version_id':'v1'},
    {},
])
def test_unusable_anchors_leave_a_gap_instead_of_an_unrelated_source_window(proof):
    packet = chapter_packet(proof)
    assert not packet['sources']
    assert any(gap['evidence_id']=='paper' for gap in packet['missing_proofs'])
    basis = packet['judgments'][0]['basis'][0]
    assert 'quote' not in basis and 'start' not in basis and 'end' not in basis
    assert basis.get('proof_location')!='sources.excerpts'


def test_an_older_proof_without_offsets_can_still_resolve_a_unique_literal():
    text='Independent method. '+QUOTE
    packet=chapter_packet({},text)
    proof=packet['judgments'][0]['basis'][0]
    assert (proof['start'],proof['end'])==(text.index(QUOTE),len(text))
    assert packet['sources'][0]['excerpts'][0]['text']==text
