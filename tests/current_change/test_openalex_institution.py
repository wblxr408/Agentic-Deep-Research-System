"""Institution-scoped discovery through the existing metered public channel."""
import json
from urllib.parse import parse_qs, urlsplit

SCHOOL = {'id': 'https://openalex.org/I712', 'display_name': 'Southeast University',
          'display_name_alternatives': ['东南大学']}
QUERY = '东南大学 推理优化研究 论文 学术成果'
TITLE = 'Accelerating Inference for Compact Models'
PDF = 'https://arxiv.org/pdf/2302.00001v2'


def work(number, *, title=TITLE, year=2024, school=SCHOOL, pdf=None):
    return {'id': f'https://openalex.org/W{number}', 'title': title, 'publication_year': year,
            'doi': f'https://doi.org/10.5555/{number}',
            'authorships': [{'author': {'display_name': 'Han Wu'}, 'institutions': [school]}],
            'open_access': {'is_oa': bool(pdf), 'oa_url': pdf}}


class Catalogue:
    def __init__(self, institutions, works):
        self.institutions, self.works = institutions, works
        self.calls = []

    def get(self, url):
        link = urlsplit(url)
        assert (link.scheme, link.netloc) == ('https', 'api.openalex.org')
        params = parse_qs(link.query)
        self.calls.append((link.path, params))
        return json.dumps({'results': {'/institutions': self.institutions, '/works': self.works}[link.path]})

    def collect(self, query=QUERY, limit=4):
        from app.channels.openalex import openalex_leads
        return openalex_leads(query, limit, self.get)


def test_two_requests_verify_the_schools_author_and_prioritize_the_actual_open_pdf():
    different = {**SCHOOL, 'id': 'https://openalex.org/I713'}
    paper = work(4, pdf='https://example.org/article/4')
    paper['locations'] = [{'is_oa': True, 'pdf_url': PDF}]
    catalogue = Catalogue([{'id':'https://openalex.org/I201','display_name':'东南大学附属医院'}, SCHOOL],
                          [work(1, school=different, pdf='https://example.org/foreign.pdf'),
                           work(2, title='Energy-efficient Power Systems'), work(3), paper])
    response = catalogue.collect(limit=1)
    assert [item['url'] for item in response] == [PDF]
    assert response[0]['title'] == TITLE
    assert all(piece in response[0]['content'] for piece in ('Han Wu', '东南大学', 'Southeast University', '2024'))
    assert len(catalogue.calls) == 2
    assert catalogue.calls[0][1]['search'] == ['东南大学']
    filters = catalogue.calls[1][1]['filter'][0].split(',')
    assert 'institutions.id:I712' in filters
    assert len(filters) == 2
    assert all(term in filters[1] for term in ('inference', 'optimization', 'acceleration', 'efficient'))


def test_ambiguous_school_never_binds_a_work_to_the_first_search_result():
    catalogue = Catalogue([SCHOOL, {**SCHOOL, 'id': 'https://openalex.org/I899'}], [work(10)])
    response = catalogue.collect('东南大学 推理优化 论文 学术成果')
    assert response == []
    assert [path for path, _ in catalogue.calls] == ['/institutions']


def test_another_institution_and_topic_preserve_year_limits_and_require_actual_links():
    school = {'id': 'https://openalex.org/I112', 'display_name': 'Example University',
              'display_name_alternatives': ['示例大学']}
    def candidate(number, year):
        return work(number, title='Machine Learning for Discovery', year=year, school=school)
    missing = candidate(73, 2021)
    missing.update(doi=None, open_access={'is_oa':True,'oa_url':'https://127.0.0.1/file.pdf'})
    catalogue = Catalogue([school], [candidate(72, 2019), missing, candidate(74, 2020), candidate(75, 2021),
                                     candidate(76, 2022), candidate(77, None)])
    response = catalogue.collect('示例大学 机器学习 2020-2021 论文 学术成果')
    assert [row['url'] for row in response] == ['https://doi.org/10.5555/74', 'https://doi.org/10.5555/75']
    assert 'publication_year:2020-2021' in catalogue.calls[1][1]['filter'][0].split(',')


def test_topic_without_trailing_research_propagates_its_english_focus_but_never_drops_constraints():
    from app.channels.openalex import institution_publication_terms, supports_institution_publications
    short = '东南大学 推理优化 论文 学术成果'
    assert supports_institution_publications(short)
    assert 'inference' in institution_publication_terms(short)
    for query in (short + ' site:example.org', '东南大学 近五年推理优化 论文 学术成果',
                  '东南大学 图像推理优化且只限端侧 论文 学术成果', '比较两所大学 推理优化 论文 学术成果',
                  '东南大学 推理优化研究 研究团队 作者主页'):
        catalogue = Catalogue([SCHOOL], [work(12)])
        assert not supports_institution_publications(query)
        assert catalogue.collect(query) == []
        assert catalogue.calls == []
