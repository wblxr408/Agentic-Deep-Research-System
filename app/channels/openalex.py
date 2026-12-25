"""Find publication leads by an exact institution alias and a bounded title search."""
from __future__ import annotations

import json
import re
from urllib.parse import urlencode, urlsplit

from app.channels.execution import public_url
from app.channels.models import ChannelError
from app.data_governance import sensitive_url


# Each group is required. Only alternate expressions in the same group are interchangeable.
_INFERENCE = (('inference',), ('efficient', 'acceleration', 'optimization'))
_LLM = (('llm', 'large language model'),)
_TOPICS = {
    '推理优化': _INFERENCE,
    '推理加速': (('inference',), ('acceleration',)),
    '推理优化模型': (*_INFERENCE, ('model',)),
    '模型推理优化': (*_INFERENCE, ('model',)),
    '大模型推理优化': (*_LLM, *_INFERENCE),
    '大语言模型推理优化': (*_LLM, *_INFERENCE),
    '大语言模型推理服务': (*_LLM, ('serving',)),
    '大模型推理服务': (*_LLM, ('serving',)),
    '大语言模型': _LLM,
    '机器学习': (('machine learning',),),
    '深度学习': (('deep learning',),),
    '强化学习': (('reinforcement learning',),),
    '联邦学习': (('federated learning',),),
    '自然语言处理': (('natural language processing', 'nlp'),),
    '计算机视觉': (('computer vision',),),
    '图神经网络': (('graph neural network', 'gnn'),),
    '知识图谱': (('knowledge graph',),),
}
_YEAR = re.compile(r'(?<!\d)((?:19|20)\d{2})年?(?:[-–—至到]((?:19|20)\d{2})年?)?(?!\d)')
_FORMS = {
    'acceleration': r'accelerat(?:ion|e|es|ed|ing)',
    'optimization': r'optimi[sz](?:ation|ations|e|es|ed|ing)',
    'efficient': r'efficien(?:t|cy|tly)',
}


def _request(query):
    from app.channels.public_search import university_query_target
    school = university_query_target(query)
    if not school or not query.startswith(school) or school.isascii():
        return None
    body = ''.join(query[len(school):].split()).removeprefix('的')
    years = None
    if match := _YEAR.search(body):
        years = int(match[1]), int(match[2] or match[1])
        if years[0] > years[1]:
            return None
        body = body[:match.start()] + body[match.end():]
    request = re.fullmatch(r'(.+?)(?:的?研究)?(?:论文学术成果|论文|学术成果|论文publicationsresearchpapers)', body)
    groups = _TOPICS.get(request[1]) if request else None
    return (school, groups, years) if groups else None


def supports_institution_publications(query):
    return _request(query) is not None


def institution_publication_terms(query):
    request = _request(query)
    return tuple(word for group in request[1] for term in group for word in term.split()) if request else ()


def _results(path, get, **params):
    raw = get('https://api.openalex.org/' + path + '?' + urlencode(params))
    try:
        records = json.loads(raw)['results']
    except (ValueError, TypeError, KeyError):
        raise ChannelError('invalid_output') from None
    if not isinstance(records, list):
        raise ChannelError('invalid_output')
    return [row for row in records[:params['per_page']] if isinstance(row, dict)]


def _institution_id(record):
    if isinstance(record, dict) and isinstance(record.get('id'), str):
        match = re.fullmatch(r'(?:https://openalex\.org/)?(I[1-9]\d*)', record['id'])
        if match:
            return match[1]
    return None


def _records(row, key):
    values = row.get(key)
    return [v for v in values if isinstance(v, dict)] if isinstance(values, list) else []


def _authors(work, institution_id):
    names = []
    for record in _records(work, 'authorships'):
        if not any(_institution_id(item) == institution_id for item in _records(record, 'institutions')):
            continue
        author = record.get('author')
        name = author.get('display_name') if isinstance(author, dict) else None
        name = name or record.get('raw_author_name')
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return list(dict.fromkeys(names))


def _public(url):
    if not isinstance(url, str) or not url or len(url) > 2048 or sensitive_url(url):
        return None
    try:
        public_url(url)
    except ChannelError:
        return None
    return url


def _link(work, doi):
    """Use only locations returned for this work. An OA label cannot establish link availability."""
    access = work.get('open_access')
    urls = []
    if isinstance(access, dict) and access.get('is_oa') is True:
        urls.append((access.get('oa_url'), False))
    for location in _records(work, 'locations'):
        if location.get('is_oa') is True:
            urls.extend(((location.get('pdf_url'), True), (location.get('landing_page_url'), False)))
    best = (3, doi)
    for url, pdf in urls:
        if not _public(url):
            continue
        parsed = urlsplit(url)
        if parsed.hostname in {'arxiv.org', 'www.arxiv.org'} and parsed.path.startswith('/pdf/'):
            return 0, url
        rank = 1 if pdf or parsed.path.lower().endswith('.pdf') or '/pdf/' in parsed.path else 2
        if rank < best[0]:
            best = rank, url
    return best


def _title_query(groups):
    def expression(group):
        terms = [f'"{term}"' if ' ' in term else term for term in group]
        return '(' + ' OR '.join(terms) + ')' if len(terms) > 1 else terms[0]
    return ' AND '.join(expression(group) for group in groups)


def _matches(title, groups):
    tokens = re.sub(r'[\W_]+', ' ', title.casefold())
    return all(any(re.search(r'\b' + _FORMS.get(term, re.escape(term) + 's?') + r'\b', tokens)
                   for term in group) for group in groups)


def _reconstruct_abstract(inverted_index, max_chars: int = 1600) -> str:
    """Reconstruct readable abstract text from OpenAlex abstract_inverted_index."""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ''
    positioned: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if type(pos) is int and 0 <= pos <= 10000:
                positioned.append((pos, word))
    if not positioned:
        return ''
    positioned.sort(key=lambda item: item[0])
    return ' '.join(word for _, word in positioned)[:max_chars].strip()


def _venue_name(work) -> str:
    for loc_key in ('primary_location', 'best_oa_location'):
        loc = work.get(loc_key)
        if isinstance(loc, dict):
            src = loc.get('source')
            if isinstance(src, dict) and isinstance(src.get('display_name'), str) and src['display_name'].strip():
                return src['display_name'].strip()
    return ''


def _oa_pdf_url(work) -> str | None:
    best = work.get('best_oa_location')
    if isinstance(best, dict):
        for k in ('pdf_url', 'landing_page_url'):
            cand = _public(best.get(k))
            if cand and (k == 'pdf_url' or cand.lower().endswith('.pdf') or '/pdf/' in cand):
                return cand
    for loc in _records(work, 'locations'):
        if loc.get('is_oa') is True:
            cand = _public(loc.get('pdf_url'))
            if cand:
                return cand
    return None


def _all_authors(work, limit: int = 12) -> list[str]:
    names = []
    for record in _records(work, 'authorships'):
        author = record.get('author')
        name = author.get('display_name') if isinstance(author, dict) else None
        name = name or record.get('raw_author_name')
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return list(dict.fromkeys(names))[:limit]


def _general_search_terms(query: str, english_query: str | None = None) -> tuple[str, tuple[int, int] | None]:
    years = None
    body = str(query or '').strip()
    if match := _YEAR.search(body):
        y0, y1 = int(match[1]), int(match[2] or match[1])
        if y0 <= y1:
            years = (y0, y1)
        body = (body[:match.start()] + ' ' + body[match.end():]).strip()
    if english_query and isinstance(english_query, str) and english_query.strip():
        return ' '.join(english_query.split())[:240], years
    translated: list[str] = []
    for zh_term, groups in _TOPICS.items():
        if zh_term in body:
            for g in groups:
                translated.append(g[0])
    ascii_tokens = re.findall(r'[A-Za-z][A-Za-z0-9_+.-]{1,40}', body)
    if translated or ascii_tokens:
        merged = list(dict.fromkeys([*ascii_tokens, *translated]))
        return ' '.join(merged)[:240], years
    cleaned = re.sub(r'(?:帮我|请|先|小规模|小范围|深度|全面|调研|梳理|总结|分析|研究|一下|的|最新|相关|代表性|论文|文献|综述)', ' ', body)
    cleaned = ' '.join(cleaned.split())
    return (cleaned or body)[:240], years


def _format_work_lead(work, *, institution_id: str | None = None, school: str = '', display_name: str = ''):
    title = work.get('title')
    year = work.get('publication_year')
    if not isinstance(title, str) or not title.strip():
        return None
    authors = _authors(work, institution_id) if institution_id else _all_authors(work)
    if institution_id and not authors:
        return None
    doi = _public(work.get('doi'))
    if doi and not doi.startswith('https://doi.org/10.'):
        doi = None
    rank, url = _link(work, doi)
    if not url:
        return None
    origin = _public(work.get('id'))
    venue = _venue_name(work)
    cited_by = work.get('cited_by_count') if isinstance(work.get('cited_by_count'), int) else None
    abstract = _reconstruct_abstract(work.get('abstract_inverted_index'))
    oa_pdf = _oa_pdf_url(work)
    topics = [t.get('display_name') for t in _records(work, 'topics')[:5] if isinstance(t.get('display_name'), str)]
    header_fields = [
        title, school, display_name, ', '.join(authors[:12]),
        venue, str(year) if type(year) is int else '',
        f'Cited by: {cited_by}' if cited_by is not None else '',
        doi, 'OpenAlex', origin,
    ]
    header = ' · '.join(dict.fromkeys(item for item in header_fields if item))
    content = f'{header}\nAbstract: {abstract}' if abstract else header
    lead = {
        'title': title,
        'url': url,
        'content': content,
        'metadata': {
            'source_channel': 'openalex',
            'authors': authors[:12],
            'year': year if type(year) is int else None,
            'venue': venue or None,
            'doi': doi,
            'cited_by_count': cited_by,
            'oa_pdf_url': oa_pdf,
            'is_oa': bool((work.get('open_access') or {}).get('is_oa')),
            'topics': topics,
            'openalex_id': origin,
            'coverage_kind': 'abstract_and_metadata' if abstract else 'metadata_only',
        },
    }
    return rank, cited_by or 0, lead


_WORKS_SELECT = (
    'id,title,doi,open_access,best_oa_location,primary_location,'
    'authorships,publication_year,cited_by_count,abstract_inverted_index,topics,locations'
)


def general_openalex_leads(query, limit, get, *, year_range=None, english_query=None):
    """General academic search across OpenAlex works (ZH/EN, multi-institution, any topic)."""
    if limit <= 0:
        return []
    search_text, detected_years = _general_search_terms(query, english_query=english_query)
    if not search_text:
        return []
    years = year_range or detected_years
    params = {'search': search_text, 'select': _WORKS_SELECT, 'per_page': min(25, max(10, limit * 2))}
    if years:
        y0, y1 = years
        params['filter'] = 'publication_year:' + (str(y0) if y0 == y1 else f'{y0}-{y1}')
    works = _results('works', get, **params)
    candidates = []
    for idx, work in enumerate(works):
        year = work.get('publication_year')
        if years and (type(year) is not int or not years[0] <= year <= years[1]):
            continue
        formatted = _format_work_lead(work)
        if not formatted:
            continue
        rank, cited_by, lead = formatted
        candidates.append((idx, rank, -cited_by, lead))
    leads = {}
    for _, _, _, item in sorted(candidates, key=lambda row: (row[0] // 5, row[1], row[2])):
        leads.setdefault(item['url'], item)
        if len(leads) >= limit:
            break
    return list(leads.values())[:limit]


def openalex_leads(query, limit, get, *, english_query=None, scope_contract=None):
    if limit <= 0:
        return []
    if english_query is None and scope_contract is not None:
        english_query = (
            scope_contract.get('english_academic_query')
            if isinstance(scope_contract, dict)
            else getattr(scope_contract, 'english_academic_query', None)
        )
    request = _request(query)
    if not request:
        return general_openalex_leads(query, limit, get, english_query=english_query)
    school, groups, years = request
    schools = _results('institutions', get, search=school,
                       select='id,display_name,display_name_alternatives,works_count', per_page=5)
    exact = {}
    for row in schools:
        name = row.get('display_name')
        aliases = row.get('display_name_alternatives')
        if isinstance(name, str) and (name == school or isinstance(aliases, list) and school in aliases):
            inst_id = _institution_id(row)
            if inst_id:
                exact[inst_id] = (name, int(row.get('works_count') or 0))
    if not exact:
        return general_openalex_leads(query, limit, get, year_range=years, english_query=english_query)
    institution_id, (display_name, _) = max(exact.items(), key=lambda kv: kv[1][1])
    filters = [f'institutions.id:{institution_id}', 'title.search:' + _title_query(groups)]
    if years:
        filters.append('publication_year:' + (str(years[0]) if years[0] == years[1] else f'{years[0]}-{years[1]}'))
    works = _results('works', get, filter=','.join(filters), select=_WORKS_SELECT, per_page=20)
    candidates = []
    for work in works:
        title, year = work.get('title'), work.get('publication_year')
        if not isinstance(title, str) or not _matches(title, groups):
            continue
        if years and (type(year) is not int or not years[0] <= year <= years[1]):
            continue
        formatted = _format_work_lead(work, institution_id=institution_id, school=school, display_name=display_name)
        if not formatted:
            continue
        rank, cited_by, lead = formatted
        candidates.append((rank, -cited_by, lead))
    leads = {}
    for _, _, item in sorted(candidates, key=lambda row: (row[0], row[1])):
        leads.setdefault(item['url'], item)
    if not leads:
        return general_openalex_leads(query, limit, get, year_range=years, english_query=english_query)
    return list(leads.values())[:limit]
