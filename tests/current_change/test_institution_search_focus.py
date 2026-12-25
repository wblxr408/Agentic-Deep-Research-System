"""A public search lead must concern the institution in the original request."""
import json
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape

import pytest

from app.channels import ChannelService, CollectionRequest
from app.channels.public_search import crossref_leads


OVERVIEW = '东南大学近年 AI 系统研究的演进脉络、核心团队与代表性开源成果'
PAPERS = OVERVIEW + ' 论文 publications research papers'
ENGLISH = 'Southeast University AI systems publications 2023-2024 open source projects'


class PublicFeeds:
    def __init__(self, bing, news=()):
        self.bing, self.news = bing, news
        self.queries = []

    def read(self, owner):
        return {'configs': {'web': {'backends': ['bing-rss', 'google-news-rss']}}, 'history': []}

    def record(self, *args):
        pass

    def get(self, url, *, timeout, on_request):
        on_request()
        parts = urlsplit(url)
        keyword = parse_qs(parts.query)['q'][0]
        self.queries.append((parts.hostname, keyword))
        rows = {'www.bing.com': self.bing, 'news.google.com': self.news}[parts.hostname]
        items = ''.join(
            f'<item><title>{escape(title)}</title><link>https://example.org/{slug}</link></item>'
            for slug, title in rows
        )
        return f'<rss><channel>{items}</channel></rss>'


def collect(monkeypatch, feeds, query, limit=1):
    monkeypatch.setattr('app.model_scope.host_credentials_allowed', lambda: False)
    request = CollectionRequest(query=query, required_terms=['AI'], limit=limit)
    result = ChannelService(store=feeds, http=feeds).collect(
        request, max_calls=2, public_search_failover=True)
    assert result.call_count == len(feeds.queries) <= 2
    assert request.query == query
    return [item.url.rsplit('/', 1)[-1] for item in result.items]


@pytest.mark.parametrize(('query', 'school'), [
    (OVERVIEW, '东南大学'),
    (PAPERS, '东南大学'),
    ('请帮我调研南京大学的AI系统', '南京大学'),
    ('调研浙江大学 AI 研究的演进', '浙江大学'),
    ('北京电影学院近年AI应用研究', '北京电影学院'),
])
def test_named_school_and_required_topic_both_survive_the_one_item_cap(monkeypatch, query, school):
    feeds = PublicFeeds([('other', '同济大学 AI 系统团队论文'),
                         ('irrelevant', school + '校庆活动'),
                         ('target', school + ' AI 系统开源论文')])
    assert collect(monkeypatch, feeds, query) == ['target']
    assert feeds.queries == [('www.bing.com', query)]


def test_english_fallback_requires_the_whole_affiliation_without_case_bias(monkeypatch):
    feeds = PublicFeeds([('other', 'Elsewhere University AI systems publications'),
                         ('substring', 'SouthSoutheast University AI systems publications')],
                        [('target', 'SOUTHEAST UNIVERSITY AI systems research')])
    assert collect(monkeypatch, feeds, ENGLISH) == ['target']
    assert feeds.queries == [('www.bing.com', ENGLISH), ('news.google.com', ENGLISH)]


def test_general_and_comparative_queries_do_not_impose_one_invented_affiliation(monkeypatch):
    for query in ('调研大学 AI 教育资源', '南京大学 与东南大学的 AI 研究比较', 'public university AI systems'):
        feeds = PublicFeeds([('a', '南京大学 AI 系统'), ('b', '东南大学 AI 系统')])
        assert collect(monkeypatch, feeds, query, limit=2) == ['a', 'b']


@pytest.mark.parametrize('query', [OVERVIEW, PAPERS])
def test_only_the_news_fallback_condenses_a_narrative_and_keeps_its_discovery_scope(monkeypatch, query):
    feeds = PublicFeeds([], [('target', '东南大学 AI 系统团队发表开源论文')])
    assert collect(monkeypatch, feeds, query) == ['target']
    original, fallback = feeds.queries
    assert original == ('www.bing.com', query)
    assert fallback[0] == 'news.google.com'
    assert len(fallback[1]) < len(query)
    terms = {'东南大学', 'AI', '系统', '团队', '开源'}
    if query == PAPERS:
        terms.add('论文')
    assert all(term in fallback[1] for term in terms)
    for qualifier in (' site:seu.edu.cn', ' 2023-2024', ' -企业', ' 仅限开源项目', ' "实验室"', ' after:2024-01-01'):
        scoped = query + qualifier
        selected = PublicFeeds([], [('target', '东南大学 AI 系统团队发表开源论文')])
        collect(monkeypatch, selected, scoped)
        assert selected.queries[-1] == ('news.google.com', scoped)


def test_an_admissions_hit_cannot_take_the_only_research_lead_slot(monkeypatch):
    class NewsArchive(PublicFeeds):
        def get(self, url, **kwargs):
            # A relevant news headline does not have to contain the literal word for "recent years".
            if urlsplit(url).hostname == 'news.google.com' and '近年' not in parse_qs(urlsplit(url).query)['q'][0]:
                self.news.append(('team', '东南大学研究团队发布 AI 推理系统'))
            return super().get(url, **kwargs)

    feeds = NewsArchive([], [('admissions', '东南大学招生扩招600人 AI 赋能拔尖人才培养')])
    assert collect(monkeypatch, feeds, OVERVIEW) == ['team']


def test_crossref_keeps_generic_university_topics_out_of_the_affiliation_filter():
    def catalogue(url):
        return json.dumps({'message': {'items': [
            {'URL': 'https://doi.org/10.1111/topic', 'title': ['AI in public universities'],
             'author': [{'affiliation': [{'name': 'Example University'}]}]},
        ]}})

    results = crossref_leads('public university AI systems publications', 1, catalogue)
    assert [item['url'] for item in results] == ['https://doi.org/10.1111/topic']


def publication(slug, date_parts, school='Southeast University'):
    return {
        'URL': f'https://doi.org/10.1111/{slug}',
        'title': ['AI systems in research projects'],
        'author': [{'affiliation': [{'name': school}]}],
        'published': {'date-parts': [date_parts]},
    }


def test_crossref_filters_the_publication_window_before_spending_the_one_lead_allowance(monkeypatch):
    class Bibliography(PublicFeeds):
        def read(self, owner):
            return {'configs': {'web': {'backends': ['crossref']}}, 'history': []}

        def get(self, url, *, timeout, on_request):
            on_request()
            params = parse_qs(urlsplit(url).query)
            self.queries.append(params)
            # Ranking can put other affiliations before every qualifying work.
            works = [publication(str(n), [2024], 'Elsewhere University') for n in range(10)]
            works.append(publication('target', [2024, 9], 'Lab, SOUTHEAST UNIVERSITY'))
            return json.dumps({'message': {'items': works[:int(params['rows'][0])]}})

    bibliography = Bibliography([])
    assert collect(monkeypatch, bibliography, ENGLISH) == ['target']
    params, = bibliography.queries
    assert params['filter'] == ['from-pub-date:2023-01-01,until-pub-date:2024-12-31']
    assert params['query.affiliation'] == ['Southeast University']
    assert params['query.title'] == ['AI systems open source projects']
    assert 'published' in params['select'][0].split(',')


def test_crossref_rechecks_publication_dates_and_author_affiliation_on_returned_works():
    works = [
        publication('wrong-school', [2024], 'SouthSoutheast University'),
        publication('before', [2022, 12, 31]),
        publication('after', [2025, 1, 1]),
        publication('impossible', [2023, 2, 29]),
        publication('unknown', []),
        {**publication('deposited', [2023]), 'published': None, 'created': {'date-parts': [[2024]]}},
        publication('first', [2023, 1, 1]),
        publication('last', [2024, 12, 31]),
        publication('annual', [2023]),
    ]
    results = crossref_leads(ENGLISH.replace('-', '–'), 10, lambda url: json.dumps({'message': {'items': works}}))
    assert [item['url'].rsplit('/', 1)[-1] for item in results] == ['first', 'last', 'annual']
