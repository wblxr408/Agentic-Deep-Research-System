"""Supplement a missing field from another retained original in the frozen work."""
import json
import pytest
from types import SimpleNamespace
from uuid import UUID

from app.agents.analyst import AnalystAgent
from app.graph.state import Evidence
from app.organization_deep_dive import build_technical_cards
from app.organization_purpose import REPORT_MATERIAL_POLICY
from app.research_scope import retained_source_uri


def corpus():
    members, evidence = [], []
    for number, key, work, kind, sentence in [
        (1, 'abstract', 'work-A', 'abstract', 'The study addresses cache synchronization.'),
        (2, 'full', 'work-A', 'fulltext', 'The experimental design used a rotating cache.'),
        (3, 'foreign', 'work-B', 'fulltext', 'A separate study measured a different cache.'),
        (4, 'stale', 'work-A', 'fulltext', 'An obsolete version reports an earlier design.'),
    ]:
        source_id = str(UUID(int=number))
        url = retained_source_uri(source_id)
        members.append(dict(source_id=source_id, source_url=url, work_id=work, record_kind=kind,
                            source_content_version='content-'+key, parse_version_id='parse-current',
                            source_access_revision=1, name='Cache study'))
        sentence += (' The cache study records each trial separately, alongside the workload and comparison group.' * 5)
        evidence.append(Evidence(evidence_id=key, content=sentence, source_title='Cache study',
            source_url=url, source_type='knowledge_base', collected_by='rag',
            acquisition=dict(source_document_id=source_id, source_content_version='content-'+key,
                parse_version_id='old' if key=='stale' else 'parse-current', source_access_revision=1,
                source_access_snapshot={'source_id':source_id}, corpus_scope_id='scope-A',
                research_record={'work_id':work,'kind':kind}, format='internal_source',
                retained_characters=len(sentence), complete_retained_artifact=True,
                coverage='full_text' if kind=='fulltext' else 'abstract')))
    configuration = dict(modules=['deep_dive'], scope={'topic':'Cache study','entities':[]},
        publication_metadata_policy='adrs-publication-fields-v4', report_material_policy=REPORT_MATERIAL_POLICY,
        corpus={'collection_mode':'rag_corpus','rag_membership':{'version':'adrs-rag-membership-v1',
               'scope_id':'scope-A','supplement_policy':'adrs-frozen-work-fulltext-supplement-v1','members':members}})
    findings = {'scope_result':{'outputs':[{'output_id':'paper-A','title':'Cache study',
        'source_urls':[members[0]['source_url']], 'affiliations':[]}]},
        'publication_metadata':{'paper-A':{'evidence_ids':['abstract'],'primary_evidence_ids':['abstract']}}}
    return configuration, evidence, findings


@pytest.mark.parametrize('one_window',[False,True])
def test_targeted_analyst_request_reads_current_sibling_and_retains_its_proof(monkeypatch,one_window):
    configuration, evidence, findings = corpus()
    agent = AnalystAgent()
    if one_window:
        # The first source was already read in the initial phase. Both fulltexts
        # identify the same edition. Only one can enter this follow-up packet.
        members = configuration['corpus']['rag_membership']['members']
        members[0]['record_kind'] = evidence[0].acquisition['research_record']['kind'] = 'fulltext'
        evidence[0].acquisition['coverage'] = 'full_text'
        for index, representation in enumerate(('abs','pdf')):
            url = f'https://arxiv.org/{representation}/2501.12345v1'
            members[index]['source_url'] = evidence[index].source_url = url
        findings['scope_result']['outputs'][0]['source_urls'] = [evidence[0].source_url]
        agent.context_expansion_bytes = 10000
    agent._client = object()
    agent.routed_fallback = None
    # The accepted publication identity is supplied by the upstream extractor.
    monkeypatch.setattr('app.organization_findings.build_organization_findings', lambda *args: findings)
    dispatched = []

    def provider(client, model, fallback, **request):
        manifest = agent.last_context_manifest
        passages = manifest['proof_passages']['records']
        followup = 'targeted follow-up for missing experimental fields' in request['messages'][0]['content']
        extraction = 'Extract only the publication identities' in request['messages'][1]['content']
        organization = {}
        if not extraction:
            dispatched.append((followup, {p['evidence_id'] for p in passages}))
            field = 'experimental_design' if followup else 'problem'
            source = 'full' if followup else 'abstract'
            passage = next((p for p in passages if p['evidence_id']==source), None)
            fields = {field:{'text':passage['quote'],'proofs':[{'passage_id':passage['passage_id']}]}} if passage else {}
            organization = {'technical_cards':[{'output_id':'paper-A','fields':fields}]}
        message = SimpleNamespace(content=json.dumps({'analysis_text':'Cache analysis.','organization_data':organization}))
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason='stop')]), model, False

    monkeypatch.setattr('app.agents.analyst.call_chat_with_fallback', provider)
    agent.analyze('Read every paper about cache design.', evidence, organization_research=configuration)
    assert any(followup and 'full' in ids and not {'foreign','stale'} & ids for followup, ids in dispatched)
    field = agent.last_organization_data['technical_cards'][0]['fields']['experimental_design']
    assert field['proofs'] == [{'evidence_id':'full','quote':evidence[1].content}]
    item = agent.last_workflow['corpus_progress']['items']['paper-A']
    assert item['source_bindings']['full']['parse_version_id'] == 'parse-current'
    if one_window:
        assert dispatched == [(False, {'abstract'}), (True, {'full'})]


def test_technical_card_locates_only_the_current_fulltext_of_the_accepted_work():
    configuration, evidence, findings = corpus()
    fields = {field:{'text':source.content,'proofs':[{'evidence_id':source.evidence_id,'quote':source.content}]}
              for field,source in zip(('experimental_design','conditions','baselines'),evidence[1:])}
    card = build_technical_cards(configuration, findings, [s.model_dump(mode='json') for s in evidence],
        {'technical_cards':[{'output_id':'paper-A','fields':fields}]})['cards'][0]
    proofs = card['fields']['experimental_design']['proofs']
    assert [(p['evidence_id'],p['start'],p['end']) for p in proofs] == [('full',0,len(evidence[1].content))]
    assert not card['fields']['conditions']['proofs']
    assert not card['fields']['baselines']['proofs']


def test_excluded_member_cannot_supply_another_members_experiment():
    configuration, evidence, findings = corpus()
    findings['pending_records'] = [{'kind':'publication','id':'excluded-edition',
        'reason_code':'publication_date_out_of_scope','proposed_record':{'title_proof':{'evidence_id':'full'}}}]
    fields = {'experimental_design':{'text':evidence[1].content,
              'proofs':[{'evidence_id':'full','quote':evidence[1].content}]}}
    view = build_technical_cards(configuration, findings, [s.model_dump(mode='json') for s in evidence],
        {'technical_cards':[{'output_id':'paper-A','fields':fields}]})
    assert not view['cards'][0]['fields']['experimental_design']['proofs']


def test_shared_public_locator_preserves_frozen_primary_and_rejects_foreign_stale_and_linked_records():
    configuration, evidence, findings = corpus()
    shared = 'https://publish.example/papers/cache'
    for member, source in zip(configuration['corpus']['rag_membership']['members'], evidence):
        member['source_url'] = shared
        source.source_url = shared
    findings['scope_result']['outputs'][0]['source_urls'] = [shared]
    document_url = 'https://publish.example/papers/other-supplement.pdf'
    evidence[2].acquisition['document_links'] = [document_url]
    evidence.append(Evidence(evidence_id='unlinked', source_type='web', collected_by='browser', source_url=document_url,
        content='The appendix reports a different benchmark.',
        acquisition={'coverage':'full_text','scientific_sections':[{'label':'Methods'}],'full_text_basis':'publisher'}))
    evidence.append(evidence[-1].model_copy(update={'evidence_id':'independent','source_url':shared}))
    fields = {field:{'text':source.content,'proofs':[{'evidence_id':source.evidence_id,'quote':source.content}]}
              for field, source in zip(('problem','experimental_design','conditions','baselines','results','limitations'), evidence)}
    view = build_technical_cards(configuration, findings, [s.model_dump(mode='json') for s in evidence],
        {'technical_cards':[{'output_id':'paper-A','fields':fields}]})
    located = {key:row['proofs'][0]['evidence_id'] for key,row in view['cards'][0]['fields'].items() if row['proofs']}
    assert located == {'problem':'abstract','experimental_design':'full','limitations':'independent'}


@pytest.mark.parametrize('primary_url,full_url,edition', [
    ('https://arxiv.org/abs/2501.12345v1','https://arxiv.org/pdf/2501.12345v2',None),
    ('https://arxiv.org/abs/2501.12345','https://arxiv.org/pdf/2501.12345v2','v1'),
    ('https://arxiv.org/abs/2501.12345v1','https://arxiv.org/pdf/2501.54321v1',None),
    ('https://doi.org/10.5555/work-a','https://dx.doi.org/10.5555/work-b',None),
])
def test_fulltext_locator_and_frozen_publication_version_must_agree(primary_url,full_url,edition):
    configuration, evidence, findings = corpus()
    for member, source, url in zip(configuration['corpus']['rag_membership']['members'],evidence,(primary_url,full_url)):
        member['source_url'] = source.source_url = url
    findings['scope_result']['outputs'][0]['source_urls'] = [primary_url]
    if edition:
        findings['publication_metadata']['paper-A'].update(work_id='arxiv:2501.12345',version=edition,
            version_sources=[{'arxiv_id':'2501.12345','version':edition,'evidence_id':'abstract'}])
    fields = {'experimental_design':{'text':evidence[1].content,
              'proofs':[{'evidence_id':'full','quote':evidence[1].content}]}}
    view = build_technical_cards(configuration,findings,[s.model_dump(mode='json') for s in evidence],
        {'technical_cards':[{'output_id':'paper-A','fields':fields}]})
    assert not view['cards'][0]['fields']['experimental_design']['proofs']


def test_two_distinct_unversioned_fulltexts_cannot_resolve_one_abstracts_missing_field():
    configuration, evidence, findings = corpus()
    members = configuration['corpus']['rag_membership']['members']
    evidence[3].acquisition['parse_version_id'] = members[3]['parse_version_id']
    fields = {'experimental_design':{'text':evidence[1].content,
              'proofs':[{'evidence_id':'full','quote':evidence[1].content}]}}
    view = build_technical_cards(configuration,findings,[s.model_dump(mode='json') for s in evidence],
        {'technical_cards':[{'output_id':'paper-A','fields':fields}]})
    assert not view['cards'][0]['fields']['experimental_design']['proofs']
