"""Thousand-URL discovery and bounded reading from the public research request."""
import pytest
from pydantic import ValidationError

from app.api.research import ResearchRequest
from app.query_scale import build_scope_contract, parse_web_page_targets
from app.query_understanding import interpret_query
from app.research_limits import recommend_limits


@pytest.mark.parametrize('pages, urls, waves', [(120, 960, 4), (240, 2400, 6), (300, 3000, 6)])
def test_preview_and_submission_keep_the_same_deep_web_workload(pages, urls, waves):
    request = ResearchRequest.model_validate({
        'query': '研究数据中心网络拥塞控制',
        'query_options': {'scope_tier': 'deep_web', 'target_source_cap': pages},
    })
    preview = interpret_query(
        request.query, request.query_options, request.delivery, owner_id='researcher',
        organization=None, skill_context={}, request_limits={},
    )['scope_contract']
    assert preview['max_per_domain'] == {120: 10, 240: 16, 300: 20}[pages]
    submitted = ResearchRequest.model_validate_json(request.model_dump_json())
    advice = recommend_limits(submitted.model_dump(mode='json'))
    assert advice['unlimited'] is True
    for scope in (preview, advice['basis']):
        assert scope['target_discovered_urls'] == urls
        assert scope['target_fetched_pages'] == scope['max_sources'] == pages
        assert scope['crawl_waves'] == waves


@pytest.mark.parametrize('query', [
    '搜索上千个网页，实际阅读240个网页',
    '搜索上千个网页，实际阅读几百页',
    'search 1,000 websites and read 240 web pages',
])
def test_discovery_and_reading_do_not_overwrite_one_another(query):
    targets = parse_web_page_targets(query)
    assert targets['requested_discovered_urls'] == 1000
    assert targets['requested_fetched_pages'] == 240
    scope = build_scope_contract(query)
    assert scope.tier == 'deep_web'
    assert (scope.target_discovered_urls, scope.target_fetched_pages) == (2400, 240)
    assert (scope.crawl_waves, scope.max_per_domain) == (6, 16)


def test_larger_scope_respects_lower_user_caps_and_ceiling():
    query = '搜索上千个网页，实际阅读240个网页'
    scope = build_scope_contract(query, '最多搜索1500个网页，最多阅读180个网页')
    assert (scope.target_discovered_urls, scope.target_fetched_pages, scope.max_sources) == (1500, 180, 180)
    scope = build_scope_contract(query, '最多搜索1000个网页')
    assert (scope.target_discovered_urls, scope.target_fetched_pages) == (1000, 240)
    scope = build_scope_contract('搜索5000个网页，阅读500个网页')
    assert (scope.target_discovered_urls, scope.target_fetched_pages) == (3000, 300)
    with pytest.raises(ValidationError):
        ResearchRequest(query=query, query_options={'scope_tier': 'deep_web', 'target_source_cap': 301})


def test_document_page_count_does_not_trigger_a_large_web_crawl():
    assert parse_web_page_targets('阅读240页技术报告，提取实验结果')['requested_fetched_pages'] is None
