"""Reader destinations in the retained quality and ingestion views follow the current originals."""
from contextlib import asynccontextmanager
from uuid import UUID

import pytest

from app.api import research
from app.query_understanding import identity
from app.rag_corpus import current_disposition_members, declared_dispositions, disposition_scope
from app.research_quality import quality_view
from app.security.auth import Principal
from test_corpus_member_supplement import corpus


def reviewed_task():
    config, sources, result = corpus()
    config['corpus']['rag_membership']['delivery_disposition_policy'] = 'adrs-declared-work-dispositions-v1'
    evidence = [source.model_dump(mode='json') for source in sources]
    result['scope_result']['outputs'].append({'output_id': 'paper-B', 'title': 'Second cache study',
        'source_urls': [evidence[2]['source_url']], 'affiliations': []})
    result['publication_metadata']['paper-B'] = {'primary_evidence_ids': ['foreign']}
    structure = {'main_markdown': 'Both studies compare cache workloads.'}
    report_id = identity(structure)
    result['module_report'] = {'reading_structure': structure, 'declared_delivery_scope': disposition_scope(config)}
    quality = {'global_review_valid': True, 'report_content_id': report_id, 'work_coverage': [
        {'output_id': 'paper-' + suffix, 'destination': 'main', 'paragraph_ids': ['deep_dive:paragraphs:0'],
            'reason': 'Compares this workload.'} for suffix in ('A', 'B')]}
    saved = declared_dispositions(current_disposition_members(config, result, evidence), quality,
        allow_exclusion=False, report_id=report_id)
    assert saved['complete']
    result['reader_quality'] = {**quality, 'declared_dispositions': saved}
    result['corpus'] = {'declared_dispositions': saved}
    return {'organization_research': config, 'organization_result': result, 'collected_evidence': evidence}


@pytest.mark.asyncio
@pytest.mark.parametrize('surface', ['quality', 'ingestion'])
@pytest.mark.parametrize('change', ['unchanged', 'new_parse', 'new_draft'])
async def test_retained_views_revalidate_every_reported_member(surface, change, monkeypatch):
    state = reviewed_task()
    if change == 'new_parse':
        state['collected_evidence'][2]['acquisition']['parse_version_id'] = 'other-parse'
    if change == 'new_draft':
        state['organization_result']['module_report']['reading_structure']['main_markdown'] = 'A different draft.'
    if surface == 'quality':
        progress = quality_view(state, [])['corpus_progress']
    else:
        owner, session_id = str(UUID(int=12)), UUID(int=13)
        class Pool:
            @asynccontextmanager
            async def acquire(self):
                yield self

            async def fetchrow(self, query, *params):
                assert params == (str(session_id), owner)
                return {'owner_id': owner, 'state_snapshot_json': state}

        async def pool():
            return Pool()

        monkeypatch.setattr(research, 'get_db_pool', pool)
        response = await research.get_ingestion_ledger(session_id, principal=Principal(owner, 'researcher', 'session'))
        progress = response['corpus']
    if change == 'new_draft':
        assert 'declared_dispositions' not in progress
        return
    view = progress.get('declared_dispositions')
    assert view is not None
    assert view['complete'] is (change == 'unchanged')
    first, second = view['works']
    assert (first['work_id'], first['status'], first['destinations'][0]['output_id']) == ('work-A', 'reported', 'paper-A')
    assert (second['work_id'], second['status']) == ('work-B', 'reported' if change == 'unchanged' else 'unresolved')
    if change == 'new_parse':
        assert second['reason'] == 'frozen_sources_not_retained' and second['destinations'] == []
        assert state['organization_result']['reader_quality']['declared_dispositions']['complete'] is True
