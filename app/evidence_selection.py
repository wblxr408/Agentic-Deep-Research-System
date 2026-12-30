"""Source-aware extractive context selection, integrity provenance, and CRAG sufficiency gating."""
from __future__ import annotations

from collections import deque
import hashlib
import heapq
import math
import re
from datetime import datetime
from urllib.parse import urlsplit

VERSION='adrs-evidence-selection-v2'
_EN_STOPWORDS = frozenset({
    'the','and','with','for','this','that','from','what','how','why','who','when','where',
    'research','study','about','into','over','using','are','was','were','been','have','has',
    'had','will','would','could','should','can','may','not','but','also','more','most','some',
    'such','than','then','their','there','these','those','which','while','other','between',
})
_ZH_STOPWORDS = frozenset({
    '一下','什么','如何','关于','以及','通过','进行','主要','可以','相关','研究','分析',
    '梳理','调研','总结','帮我','请问','哪些','怎么','为什么','比较','对比','目前','最新',
})
_ACADEMIC_HOSTS = frozenset({
    'arxiv.org','www.arxiv.org','openreview.net','aclanthology.org','proceedings.mlr.press',
    'proceedings.neurips.cc','dl.acm.org','ieeexplore.ieee.org','nature.com','science.org',
    'sciencedirect.com','springer.com','link.springer.com','ncbi.nlm.nih.gov','pmc.ncbi.nlm.nih.gov',
    'pubmed.ncbi.nlm.nih.gov','doi.org','openalex.org','semanticscholar.org','usenix.org',
    'biorxiv.org','medrxiv.org','github.com','huggingface.co',
})
_YEAR_RE = re.compile(r'\b(20[0-2]\d)\b')


def secondary_source_kind(source):
    """Use only bounded collection metadata, never prose instructions or page titles."""
    acquisition = source.acquisition or {}
    kind = acquisition.get("source_kind")
    return kind if kind in ("community", "industry_reporting") else None


def publication_leads(evidence):
    """Original citation positions reserved for discovery, never paper support."""
    def _field(item, key, default=None):
        return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)

    def index_only(item):
        meta = _field(item, 'acquisition') or {}
        if not isinstance(meta, dict):
            meta = {}
        if meta.get('coverage') in {'discovery_only', 'snippet_only'}:
            return True
        if meta.get('coverage_kind') == 'metadata_only' and len((_field(item, 'content') or '').strip()) < 260:
            return True
        try:
            url = urlsplit(_field(item, 'source_url') or '')
        except ValueError:
            return False
        return (url.hostname in {'arxiv.org', 'www.arxiv.org'} and
                url.path.rstrip('/').split('/')[:2] == ['', 'search'])
    return {number for number, item in enumerate(evidence, 1) if index_only(item)}


def publication_titles(evidence):
    """Reuse a bibliographic label only if both the requested URL and PDF opening agree."""
    indexed = {ev.source_url: ev.source_title for ev in evidence if ev.source_backend in {'openalex', 'crossref'}
               and ev.source_url and ev.source_title}
    names = {}
    for ev in evidence:
        meta = ev.acquisition or {}
        if meta.get('coverage') != 'full_text':
            continue
        title = indexed.get(meta.get('requested_url') or ev.source_url)
        if title and 12 <= len(title) <= 350:
            label = ''.join(ch for ch in title.casefold() if ch.isalnum())
            opening = ''.join(ch for ch in ev.content[:2500].casefold() if ch.isalnum())
            if label and label in opening:
                names[ev.evidence_id] = title
    return names


def _terms(text):
    words=re.findall(r'[a-z][a-z0-9_+.-]{1,}|[\u3400-\u9fff]{2,}',str(text or '')[:3000].casefold())
    result=[]
    for word in words:
        if re.fullmatch(r'[\u3400-\u9fff]+',word):
            for index in range(len(word)-1):
                bg=word[index:index+2]
                if bg not in _ZH_STOPWORDS:
                    result.append(bg)
        elif word not in _EN_STOPWORDS:
            result.append(word)
    return list(dict.fromkeys(result))[:160]


def matches_query_terms(text,terms):
    """Literal topic cue, including simple plurals; never evidence support."""
    text=str(text or '')[:160000].casefold()
    for term in terms:
        term=str(term).strip().casefold()
        if not term:continue
        if term.isascii() and re.search('[a-z]',term):
            if re.search(r'(?<![a-z0-9_])'+re.escape(term)+r's?(?![a-z0-9_])',text):return True
        elif term in text:return True
    return False


def _source_integrity(source) -> str:
    stype = str(getattr(source, 'source_type', '') or '').lower()
    if stype in {'knowledge_base', 'document', 'rag'}:
        return 'trusted_kb'
    backend = str(getattr(source, 'source_backend', '') or '').lower()
    host = ''
    try:
        host = (urlsplit(getattr(source, 'source_url', '') or '').hostname or '').lower()
    except ValueError:
        host = ''
    if backend in {'openalex', 'crossref', 'arxiv'} or host in _ACADEMIC_HOSTS or host.endswith('.edu') or host.endswith('.gov'):
        return 'academic_or_official'
    return 'public_web'


def _provenance_digest(source) -> str:
    raw = f"{getattr(source, 'source_url', '') or ''}\n{(getattr(source, 'content', '') or '')[:512]}"
    return hashlib.sha256(raw.encode('utf-8', 'ignore')).hexdigest()[:24]


def _authority_score(source, meta: dict) -> float:
    integrity = _source_integrity(source)
    base = 0.85 if integrity == 'trusted_kb' else (0.75 if integrity == 'academic_or_official' else 0.35)
    cited_by = meta.get('cited_by_count')
    if isinstance(cited_by, int) and cited_by > 0:
        base = min(1.0, base + min(0.25, math.log1p(cited_by) / 28.0))
    if meta.get('doi'):
        base = min(1.0, base + 0.08)
    return round(base, 4)


def _recency_score(source, meta: dict) -> float:
    now_year = datetime.now().year
    year = meta.get('year')
    if not isinstance(year, int):
        sample = f"{getattr(source, 'source_title', '') or ''} {(getattr(source, 'content', '') or '')[:400]}"
        years = [int(y) for y in _YEAR_RE.findall(sample) if 1990 <= int(y) <= now_year + 1]
        year = max(years) if years else None
    if year is None:
        return 0.5
    age = max(0, now_year - year)
    return round(max(0.15, math.exp(-age / 6.0)), 4)


def source_priority(evidence,query,*,preferred_ids=None,identity_only=False,deep=False):
    """Rank candidate sources with BM25 length-normalized relevance, coverage, authority & recency.

    Preserves original citation numbers and attaches provenance/integrity signals (SEC-04/20).
    """
    terms=_terms(query);preferred=set(preferred_ids or [])
    leads = publication_leads(evidence)
    numbered = [(i, src) for i, src in enumerate(evidence, 1) if i not in leads and (src.content or '').strip()]
    lengths=[max(1, len(s.content or '')) for _, s in numbered]
    avg_len=(sum(lengths)/len(lengths)) if lengths else 1000.0
    # Compute corpus DF across evidence for IDF weighting
    doc_freq={t: 0 for t in terms}
    lower_docs=[]
    for _, source in numbered:
        title=(source.source_title or '').casefold()
        body=(source.content or '')[:32000].casefold()
        lower_docs.append((title, body))
        for t in terms:
            if t in title or t in body:
                doc_freq[t] += 1
    total_docs=max(1, len(numbered))

    scored=[];manifest=[]
    for (number,source),(title,text) in zip(numbered, lower_docs):
        meta=source.acquisition or {}
        doc_len=max(1, len(source.content or ''))
        k1, b = 1.2, 0.75
        norm_len = 1.0 - b + b * (doc_len / max(1.0, avg_len))
        bm25_raw = 0.0
        hits = []
        for term in terms:
            tf_title = title.count(term)
            tf_body = text.count(term)
            if tf_title or tf_body:
                hits.append(term)
                tf = tf_body + 2.5 * tf_title
                idf = math.log(1.0 + (total_docs - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
                bm25_raw += idf * ((tf * (k1 + 1.0)) / (tf + k1 * norm_len))
        # Squash BM25 score smoothly into [0, 1]
        max_possible = max(1.0, len(terms) * math.log(total_docs + 1.5) * 1.4)
        bm25_norm = min(1.0, bm25_raw / max_possible)

        coverage=meta.get('coverage','unspecified')
        cov_kind=meta.get('coverage_kind','')
        full = coverage == 'full_text'
        has_abstract = cov_kind == 'abstract_and_metadata' or 'abstract:' in text[:1200]
        body_ok = coverage not in {'discovery_only','metadata','metadata_only','coverage_unknown','unspecified'}
        coverage_quality = 1.0 if full else (0.75 if has_abstract else (0.65 if body_ok else 0.25))
        authority = _authority_score(source, meta)
        recency = _recency_score(source, meta)
        integrity = _source_integrity(source)
        digest = _provenance_digest(source)

        w_cov = 0.30 if deep else 0.25
        w_lex = 0.40 if deep else 0.45
        score = w_lex * bm25_norm + w_cov * coverage_quality + 0.20 * authority + 0.10 * recency
        pinned=source.evidence_id in preferred
        try:group=urlsplit(source.source_url or '').netloc.lower() or meta.get('source_document_id') or source.evidence_id
        except ValueError:group=source.evidence_id
        item={'evidence_id':source.evidence_id,'citation_id':number,'lexical_relevance':round(bm25_norm,6),
            'selection_utility':round(score,6),'matched_terms':hits[:24],'preferred_current_work':pinned,
            'coverage':coverage,'coverage_quality':coverage_quality,'authority':authority,'recency':recency,
            'integrity':integrity,'provenance_digest':digest,
            'truncated':bool(meta.get('truncated')),'source_group':str(group),
            'support':'not_assessed','reliability':'source_origin_and_coverage_only_not_authenticity_verification'}
        scored.append((number,source,item));manifest.append(item)
    scored.sort(key=lambda row:(not row[2]['preferred_current_work'],-row[2]['selection_utility'],row[0]))
    if identity_only:
        scored=[row for row in scored if row[2]['preferred_current_work']]
    # Only the winning group's penalty changes. Its next best record is
    # already at the head of its bucket, including the original citation tie-break.
    buckets = {}
    for row in scored:
        buckets.setdefault(row[2]['source_group'], deque()).append(row)
    heap = []
    ordered = []

    def enqueue(group, count):
        number, _, item = buckets[group][0]
        heapq.heappush(heap, (not item['preferred_current_work'],
                              -(item['selection_utility'] - .08 * count), number, group, count))

    for group in buckets:
        enqueue(group, 0)
    while heap:
        _, _, _, group, count = heapq.heappop(heap)
        number, source, _ = buckets[group].popleft()
        ordered.append((number, source))
        if buckets[group]:
            enqueue(group, count + 1)
    return ordered,{'version':VERSION,'question':query[:1500],
        'method':'bm25_length_normalized_coverage_authority_recency_and_source_group_balance',
        'candidates':manifest,'support':'not_assessed','extra_model_calls':0}


def assess_evidence_sufficiency(
    query: str,
    evidence: list,
    *,
    sub_questions: list[str] | None = None,
    scope_contract=None,
) -> dict:
    """CRAG-inspired bounded 3-tier evidence sufficiency gate (zero extra LLM calls).

    Returns grade in {'sufficient', 'ambiguous', 'insufficient'} plus up to 2 targeted
    supplemental queries (max 1 bounded supplement round) and detected conflict pairs.
    """
    target_sources = 6
    is_academic = False
    english_query = None
    if scope_contract is not None:
        if isinstance(scope_contract, dict):
            target_sources = int(scope_contract.get('max_sources') or target_sources)
            is_academic = bool(scope_contract.get('is_academic'))
            english_query = scope_contract.get('english_academic_query')
        else:
            target_sources = int(getattr(scope_contract, 'max_sources', target_sources) or target_sources)
            is_academic = bool(getattr(scope_contract, 'is_academic', False))
            english_query = getattr(scope_contract, 'english_academic_query', None)
    min_required = max(2, min(6, (target_sources + 1) // 2))

    ordered, assessment = source_priority(evidence, query, deep=(target_sources >= 10))
    candidates = assessment['candidates']
    relevant = [c for c in candidates if c['lexical_relevance'] >= 0.08 or len(c['matched_terms']) >= 2]
    full_text_count = sum(1 for c in candidates if c['coverage'] == 'full_text')
    substantive_count = sum(1 for c in candidates if c['coverage_quality'] >= 0.65)

    gaps: list[str] = []
    suggested_queries: list[str] = []
    sub_qs = [q.strip() for q in (sub_questions or []) if isinstance(q, str) and q.strip()]
    covered_subs = 0
    for sq in sub_qs:
        sq_terms = _terms(sq)
        if any(matches_query_terms((ev.source_title or '') + ' ' + (ev.content or ''), sq_terms) for _, ev in ordered):
            covered_subs += 1
        else:
            gaps.append(f'uncovered_sub_question:{sq[:80]}')
            if len(suggested_queries) < 2:
                suggested_queries.append(sq[:180])

    coverage_ratio = (covered_subs / len(sub_qs)) if sub_qs else min(1.0, len(relevant) / max(1, min_required))
    if len(relevant) < min_required:
        gaps.append(f'relevant_sources_below_floor:{len(relevant)}/{min_required}')
    if is_academic and substantive_count < max(1, min_required // 2):
        gaps.append('academic_substantive_sources_low')
        if english_query and len(suggested_queries) < 2:
            suggested_queries.append(f'{english_query} paper benchmark')
    if not suggested_queries and gaps:
        suggested_queries.append((english_query or query)[:160] + (' survey empirical results' if is_academic else ' 详细数据 分析'))

    # Lightweight deterministic conflict / duplicate check across top ranked pairs
    conflict_pairs: list[dict] = []
    try:
        from app.jev_decisions import local_overlap_and_conflict_signal
        top_ev = [ev for _, ev in ordered[:6]]
        for i in range(len(top_ev)):
            for j in range(i + 1, len(top_ev)):
                sig = local_overlap_and_conflict_signal(top_ev[i].content[:1600], top_ev[j].content[:1600])
                if sig['relation'] == 'potential_conflict':
                    conflict_pairs.append({
                        'evidence_a': top_ev[i].evidence_id,
                        'evidence_b': top_ev[j].evidence_id,
                        'signal': sig,
                    })
                    if len(conflict_pairs) >= 4:
                        break
            if len(conflict_pairs) >= 4:
                break
    except Exception:
        pass

    if not evidence or len(relevant) == 0 or (len(relevant) < max(2, min_required // 2) and coverage_ratio < 0.45):
        grade = 'insufficient'
    elif gaps or coverage_ratio < 0.75:
        grade = 'ambiguous'
    else:
        grade = 'sufficient'

    return {
        'version': VERSION,
        'grade': grade,
        'coverage_ratio': round(coverage_ratio, 4),
        'total_sources': len(evidence),
        'relevant_source_count': len(relevant),
        'substantive_source_count': substantive_count,
        'full_text_count': full_text_count,
        'target_sources': target_sources,
        'min_required_sources': min_required,
        'gaps': gaps,
        'suggested_queries': suggested_queries[:2],
        'conflict_pairs': conflict_pairs,
        'supplement_recommended': grade == 'insufficient',
        'max_supplement_rounds': 1,
    }


def context_coverage(manifest,assessment,*,deep=False,focus=None):
    sources=manifest['sources'];selected={row['evidence_id'] for row in sources}
    excerpt_count=sum(len(row['excerpts']) for row in sources)
    candidates=assessment['candidates']
    question={'question':assessment['question'],'selected_evidence_ids':list(dict.fromkeys(row['evidence_id'] for row in sources)),
        'selected_excerpt_count':excerpt_count,'candidate_count':len(candidates),
        'relevance_basis':'bm25_coverage_authority_recency_not_semantic_support',
        'support_status':'requires_downstream_claim_verdicts','gaps':[]}
    if not sources:question['gaps'].append('no_source_excerpt_fits_current_context_allowance')
    if sources and not any(row['evidence_id'] in selected and row['matched_terms'] for row in candidates):
        question['gaps'].append('no_literal_query_match_in_selected_sources')
    if deep and sources and not any(row.get('source_coverage')=='full_text' for row in sources):
        question['gaps'].append('selected_context_has_no_declared_full_text_source')
    requested=list(focus or ('experimental_design','baselines','conditions','results')) if deep else []
    question['reading_facets']={role:[row['evidence_id'] for row in sources
        if row.get('reading_facets',{}).get(role)=='selected_window'] for role in requested}
    for role,ids in question['reading_facets'].items():
        if not ids:question['gaps'].append('no_selected_window_for:'+role)
    question['omitted_evidence_ids']=list(dict.fromkeys(manifest['omitted_evidence_ids']))
    question['next_action']='reuse_retained_text_or_bounded_replan_with_original_budget' if question['gaps'] else 'continue_semantic_analysis_and_audit'
    return question


def excerpt_anchor(source,excerpt):
    """Task-retained character span, not a forged original-PDF byte offset."""
    start,end=excerpt['start'],excerpt['end']
    return {'evidence_id':source.evidence_id,'start':start,'end':end,
        'offset_unit':'task_retained_evidence_character','paragraph_start':source.content[:start].count('\n\n')+1,
        'paragraph_end':source.content[:end].count('\n\n')+1,'pages':excerpt.get('pages',[]),
        'content_scope':'literal_retained_text_not_full_document_read_or_entailment'}


_DEFAULT_EXPECTED_FACETS = (
    'official_docs',
    'academic_papers',
    'benchmarks_data',
    'technical_deep_dive',
    'community_critique',
)
_FACET_URL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('academic_papers', re.compile(
        r'arxiv\.org|openreview\.net|aclanthology\.org|openalex\.org|doi\.org|semanticscholar|'
        r'proceedings\.neurips|ieee\.org|acm\.org|springer\.com|nature\.com|sciencedirect\.com|pubmed|biorxiv',
        re.I,
    )),
    ('community_critique', re.compile(
        r'news\.ycombinator\.com|reddit\.com|github\.com/.+/(?:issues|discussions)|lobste\.rs|stackoverflow\.com|zhihu\.com|v2ex\.com',
        re.I,
    )),
    ('industry_reports', re.compile(
        r'gartner\.com|mckinsey\.com|forrester\.com|idc\.com|statista\.com|deloitte\.com|accenture\.com|pwc\.com|bcg\.com|bain\.com|semafor\.com|cbinsights\.com',
        re.I,
    )),
    ('benchmarks_data', re.compile(
        r'huggingface\.co|paperswithcode\.com|artificialanalysis\.ai|lmarena\.ai|lmsys\.org|leaderboard|benchmark',
        re.I,
    )),
    ('official_docs', re.compile(
        r'(?:^|//)docs\.|/docs/|developer\.|platform\.openai\.com|learn\.microsoft\.com|cloud\.google\.com/docs|aws\.amazon\.com/documentation|langchain-ai\.github\.io',
        re.I,
    )),
    ('technical_deep_dive', re.compile(
        r'github\.com|engineering\.|blog\.|substack\.com|medium\.com|martinfowler\.com|lilianweng\.github\.io|simonwillison\.net|dev\.to|infoq\.com',
        re.I,
    )),
)

_FACET_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('academic_papers', re.compile(
        r'\b(?:abstract|preprint|theorem|ablation|peer[- ]reviewed|citation)\b|论文|预印本|摘要|消融实验',
        re.I,
    )),
    ('benchmarks_data', re.compile(
        r'\b(?:benchmark|leaderboard|evaluation|dataset|throughput|latency|sota|metric)\b|评测|基准|跑分|对比测试|吞吐|延迟',
        re.I,
    )),
    ('official_docs', re.compile(
        r'\b(?:documentation|api\s+reference|specification|official\s+guide|rfc|sdk)\b|官方文档|开发文档|规范|接口文档',
        re.I,
    )),
    ('industry_reports', re.compile(
        r'\b(?:market\s+size|forecast|industry\s+report|whitepaper|enterprise\s+survey|adoption)\b|行业报告|市场规模|研究报告|白皮书',
        re.I,
    )),
    ('community_critique', re.compile(
        r'\b(?:forum|discussion|critique|limitation|pitfall|lessons?\s+learned|tradeoffs?)\b|吐槽|局限|踩坑|争议|社区讨论',
        re.I,
    )),
    ('technical_deep_dive', re.compile(
        r'\b(?:engineering|architecture|deep[\s-]?dive|implementation|internals|postmortem)\b|架构|源码|原理|实战|工程实践',
        re.I,
    )),
)


def _normalized_domain(source) -> str:
    from app.web_focus import source_site
    url = getattr(source, 'source_url', None) or (source.get('source_url') if isinstance(source, dict) else '') or ''
    try:
        host = (urlsplit(str(url)).hostname or '').lower()
    except ValueError:
        host = ''
    if host.startswith('www.'):
        host = host[4:]
    if host:
        return source_site(host)
    meta = (getattr(source, 'acquisition', None) if not isinstance(source, dict) else source.get('acquisition')) or {}
    if meta.get('domain'):
        return source_site(str(meta['domain']))
    return str(meta.get('source_document_id') or 'internal')


def _web_page_identity(src):
    """Normalize a public URL for coverage. Preserve versions and query parameters."""
    from app.external_evidence import request_url_identity

    url = src.get("source_url") if isinstance(src, dict) else src.source_url
    try:
        return request_url_identity(url) if url else None
    except ValueError:
        return None


def _read_pages(evidence):
    """Map material reads to original citation positions, preferring complete copies."""
    leads = publication_leads(evidence)
    by_page = {}
    positions = {}
    for number, src in enumerate(evidence, 1):
        key = _web_page_identity(src)
        if key is None or number in leads:
            continue
        meta = (src.get("acquisition") if isinstance(src, dict) else src.acquisition) or {}
        text = (src.get("content") if isinstance(src, dict) else src.content) or ""
        if meta.get("coverage") != "full_text" or not text.strip():
            continue
        if meta.get("format") == "wide_web_page" and len(text.strip()) < 200:
            continue
        positions[number] = key
        quality = (not bool(meta.get("truncated")), len(text))
        if key not in by_page or quality > by_page[key][0]:
            by_page[key] = (quality, number)
    return {number for _, number in by_page.values()}, positions


def classify_evidence_facet(source) -> str:
    """Deterministically assign a research facet (URL/domain first, then weighted title/body match)."""
    meta = (getattr(source, 'acquisition', None) if not isinstance(source, dict) else source.get('acquisition')) or {}
    explicit = meta.get('facet')
    if isinstance(explicit, str) and explicit.strip() and explicit.strip().lower() not in {'general', 'general_web'}:
        return explicit.strip().lower()
    url = str((getattr(source, 'source_url', '') if not isinstance(source, dict) else source.get('source_url', '')) or '')
    for facet_name, pattern in _FACET_URL_PATTERNS:
        if pattern.search(url):
            return facet_name
    title = str((getattr(source, 'source_title', '') if not isinstance(source, dict) else source.get('source_title', '')) or '')
    head = str((getattr(source, 'content', '') if not isinstance(source, dict) else source.get('content', '')) or '')[:800]
    best_facet = 'general_web'
    best_score = 0.0
    for facet_name, pattern in _FACET_TEXT_PATTERNS:
        title_hits = len(pattern.findall(title))
        body_hits = len(pattern.findall(head))
        score = title_hits * 2.5 + body_hits
        if score > best_score:
            best_score = score
            best_facet = facet_name
    return best_facet


_COMPARISON = re.compile(
    r"\b(?:compared?|versus|vs\.?|baseline|relative to|outperforms?|overhead)\b|相比|对比|基线|降低|提高|优于", re.I,
)
_MEASUREMENT = re.compile(
    r"(?<![\d.])\d{1,12}(?:\.\d{1,12})?\s*(?:[%％×]|[xX]\b|[kKmMgGtT]?(?:bps|[bB]/s)\b|(?:ms|µs|us|ns)\b|倍|毫秒|微秒)", re.I,
)


def _passage_blocks(text, max_bytes):
    """Split long single-block articles into literal, sentence-aligned spans."""
    for paragraph in re.split(r'\n{2,}', text):
        paragraph = paragraph.strip()
        raw = paragraph.encode('utf-8')
        if len(raw) <= max_bytes:
            if paragraph:
                yield paragraph
            continue
        size = min(max_bytes, max(512, min(1350, max_bytes * 2 // 3)))
        pos = 0
        while pos < len(raw):
            span = raw[pos:pos + size].decode('utf-8', errors='ignore')
            if not span:
                break
            if pos + size < len(raw):
                floor = len(span) // 2
                cut = max(span.rfind(end, floor) for end in ('\n', '. ', '。', '！', '？'))
                if cut < floor:
                    cut = span.rfind(' ', floor)
                if cut >= floor:
                    span = span[:cut + 1]
            pos += len(span.encode('utf-8'))
            if span.strip():
                yield span.strip()


def reading_terms(question):
    """Preserve comparison intent without giving stopwords a lexical score."""
    terms = _terms(question)
    if re.search("比较|对比", str(question)):
        terms.append("比较")
    return terms


def comparison_passage(content, terms):
    """Keep a named comparison's statistic, baseline order and outcome together."""
    if not set(terms).intersection({
        "基线", "实验", "定量", "性能", "指标", "尾延", "对照", "比较", "对比", "差异", "baseline",
        "vs", "versus", "compare", "measurements", "performance", "benchmark", "latency", "metrics",
    }):
        return None
    # Rank complete statements, not detached numeric cells or names in a bibliography.
    head = re.split(r"(?im)^[ \t]*(?:\d+\.? +)?(?:references|bibliography|参考文献)\s*$",
                    content[:160000], maxsplit=1)[0]
    best, rank = None, (0, 0, 0)
    for paragraph in re.finditer(r"\S(?:[^\n]|\n(?!\n))*", head):
        text = paragraph[0]
        if not _MEASUREMENT.search(text):
            continue
        start = 0
        for stop in re.finditer(r"[。！？]|[.!?](?=\s|$)|\Z", text):
            sentence = text[start:stop.end()]
            offset = paragraph.start() + start
            start = stop.end()
            if not 0 < len(sentence.strip()) <= 400:
                continue
            low = sentence.casefold()
            hits = sum(term in low for term in terms if term not in _ZH_STOPWORDS)
            if not hits or not re.search(
                r"\b(?:over|against|versus|vs|than|compar\w*|relative to|baseline|respectively)\b|相比|对比|基线|分别",
                sentence, re.I,
            ):
                continue
            count = len(_MEASUREMENT.findall(sentence))
            if not count:
                continue
            # Prefer a named comparison series over a headline maximum
            # mentioning the topic twice. Do not reward arbitrary longer lists.
            series = count > 1 and re.search(r"\brespectively\b|分别", low)
            score = (min(hits, 3) + int(bool(series)), min(count, 10), -len(sentence))
            if score > rank:
                rank = score
                left = offset + len(sentence) - len(sentence.lstrip())
                best = left, left + len(sentence.strip())
    return best


def _bm25_extract_passage(content: str, query_terms: list[str], max_bytes: int) -> str:
    """Select literal passages under the original per-source byte allowance."""
    text = str(content or '').strip()
    if not text or max_bytes <= 0:
        return ''
    if len(text.encode('utf-8')) <= max_bytes:
        return text
    quantitative = bool(set(query_terms).intersection({
        "基线", "实验", "数值", "定量", "性能", "数据", "指标", "baseline", "measurements",
        "benchmarks", "benchmark", "performance", "results", "quantitative", "metrics",
    }))
    scored: list[tuple[float, int, str]] = []
    for idx, para in enumerate(_passage_blocks(text, max_bytes)):
        low = para.casefold()
        hits = sum(1 for t in query_terms if t not in _ZH_STOPWORDS and t in low)
        density = hits / max(1.0, math.sqrt(len(para) / 120.0))
        score = density + (0.65 if idx == 0 else (0.25 if idx == 1 else 0.0))
        if idx == 0 and para.startswith("[Page 1]"):
            score += 2.5
        if quantitative and _MEASUREMENT.search(para):
            score += 1.0 + 3.0 * bool(_COMPARISON.search(para))
        scored.append((score, idx, para))
    scored.sort(key=lambda item: (-item[0], item[1]))
    measured = comparison_passage(text, query_terms)
    chosen: list[tuple[int, str]] = []
    used = 0
    if measured:
        excerpt = text[measured[0]:measured[1]]
        if len(excerpt.encode()) <= max_bytes:
            chosen.append((measured[0], excerpt))
            used = len(excerpt.encode())
        else:
            measured = None
    for _, idx, para in scored:
        pbytes = len(para.encode('utf-8')) + (2 if chosen else 0)
        if used + pbytes <= max_bytes:
            if measured:
                idx = text.find(para)
                if idx < measured[1] and measured[0] < idx + len(para):
                    continue
            chosen.append((idx, para))
            used += pbytes
    chosen.sort(key=lambda item: item[0])
    return '\n\n'.join(p for _, p in chosen)


def _focus_key(text, terms):
    return hashlib.sha256(("comparison-v2\0" + "\n".join(sorted(terms)) + "\0" + text).encode()).hexdigest()


def stream_reading_focus(content, query):
    """Rank passages while network workers are still collecting other pages.

    Keep positions, not a second copy of the text. The analyst rechecks the
    question, body and actual allocated window before using any of them.
    """
    text = content.strip()
    terms = reading_terms(query)
    spans = []
    offset = 0
    for part in _bm25_extract_passage(text, terms, 1800).split("\n\n"):
        start = text.find(part, offset)
        if start < 0 or not part:
            continue
        offset = start + len(part)
        spans.append([start, offset])
    return {"binding": _focus_key(text, terms), "spans": spans}


def _focused_excerpt(src, terms, allowance):
    text = (src.content or "").strip()
    focus = (src.acquisition or {}).get("reading_focus")
    if (isinstance(focus, dict) and 1800 <= allowance < 2250
            and focus.get("binding") == _focus_key(text, terms)):
        spans = focus.get("spans")
        if isinstance(spans, list) and 0 < len(spans) <= 128:
            end = 0
            parts = []
            for span in spans:
                if not (isinstance(span, (list, tuple)) and len(span) == 2
                        and all(type(k) is int for k in span) and end <= span[0] < span[1] <= len(text)):
                    break
                end = span[1]
                parts.append(text[span[0]:end])
            else:
                excerpt = "\n\n".join(parts)
                if len(excerpt.encode()) <= allowance:
                    return excerpt
    return _bm25_extract_passage(text, terms, allowance)


def select_diverse_wide_web_evidence(
    evidence_list: list,
    query: str,
    *,
    max_pages: int = 80,
    max_per_domain: int = 5,
    total_budget_bytes: int = 220_000,
    preferred_ids: list[str] | set[str] | None = None,
    reserve_for_refill: bool = False,
) -> tuple[list[tuple[int, object]], dict]:
    """Stratify 40-100+ fetched web pages across facets and domains without exploding prompt budgets.

    Preserves 1-based global citation indices `(citation_num, source)` for strict attribution parity.
    """
    if not evidence_list or max_pages <= 0:
        return [], {
            'version': VERSION,
            'selected_count': 0,
            'eligible_count': 0,
            'unique_domains': 0,
            'domain_counts': {},
            'facet_counts': {},
            'facet_groups': {},
            'per_source_byte_budgets': {},
            'excerpts_by_evidence_id': {},
            'total_budget_bytes': total_budget_bytes,
            'max_per_domain': max_per_domain,
            'dropped_domain_cap_count': 0,
        }

    ordered, assessment = source_priority(
        evidence_list, query, preferred_ids=preferred_ids, deep=True,
    )
    score_by_num = {c['citation_id']: c['selection_utility'] for c in assessment['candidates']}
    preferred_set = set(preferred_ids or ())
    reads, _ = _read_pages(evidence_list)
    eligible = [(num, src, _normalized_domain(src), classify_evidence_facet(src), score_by_num[num])
                for num, src in ordered
                if (src.acquisition or {}).get("format") != "wide_web_page" or num in reads]

    # Group by facet preserving priority order inside each facet
    by_facet: dict[str, list[tuple[int, object, str, str, float]]] = {}
    for item in eligible:
        by_facet.setdefault(item[3], []).append(item)

    # Order facets by peak score so strongest research dimensions lead
    facet_order = sorted(by_facet.keys(), key=lambda f: -by_facet[f][0][4])

    selected_records: list[tuple[int, object, str, str, float]] = []
    selected_nums: set[int] = set()
    domain_counts: dict[str, int] = {}
    dropped_domain_cap = 0

    def _try_take(rec: tuple[int, object, str, str, float], *, enforce_cap: bool = True) -> bool:
        nonlocal dropped_domain_cap
        num, _, domain, _, _ = rec
        if num in selected_nums:
            return False
        if enforce_cap and domain_counts.get(domain, 0) >= max_per_domain:
            dropped_domain_cap += 1
            return False
        selected_records.append(rec)
        selected_nums.add(num)
        domain_counts[domain] = domain_counts.get(domain, 0) + 1
        return True

    # Pass 0: Pin explicitly preferred items first (respecting domain cap)
    if preferred_set:
        for rec in eligible:
            if len(selected_records) >= max_pages:
                break
            if rec[1].evidence_id in preferred_set:
                _try_take(rec, enforce_cap=True)

    # Pass 1: Facet round-robin stratified sampling with strict domain diversity cap
    cursors = {f: 0 for f in facet_order}
    progressed = True
    while progressed and len(selected_records) < max_pages:
        progressed = False
        for facet in facet_order:
            if len(selected_records) >= max_pages:
                break
            bucket = by_facet[facet]
            while cursors[facet] < len(bucket):
                cand = bucket[cursors[facet]]
                cursors[facet] += 1
                if _try_take(cand, enforce_cap=True):
                    progressed = True
                    break

    # Pass 2: Relevance-ordered backfill if domain cap left unused slots and total eligible > selected
    if len(selected_records) < min(max_pages, len(eligible)):
        for rec in eligible:
            if len(selected_records) >= max_pages:
                break
            if rec[0] not in selected_nums and domain_counts.get(rec[2], 0) < max_per_domain:
                _try_take(rec, enforce_cap=True)

    # Compute water-filling byte budgets across selected pages so every domain gets substantive text
    q_terms = reading_terms(query)
    selected_count = len(selected_records)
    per_source_floor = min(1400, max(500, total_budget_bytes // max(1, selected_count * 2)))
    per_source_cap = min(6400, max(1800, int((total_budget_bytes / max(1, selected_count)) * 1.65)))
    # Reserve deeper reading for explicitly requested publications while
    # keeping a literal excerpt for the rest of the selected sites. Never
    # exceed the shared byte allowance or a single model batch.
    weights = {}
    raw_needs = {}
    for _, src, _, _, _ in selected_records:
        key = src.evidence_id
        priority = key in preferred_set or (src.acquisition or {}).get("facet") == "publication_lookup"
        weights[key] = 3 if priority else 1
        cap = min(6400, per_source_cap * weights[key])
        raw_needs[key] = min(cap, len((src.content or "").encode("utf-8")))
    remaining = max(0, int(total_budget_bytes))
    # During a wide incremental read, allow each missing page its ordinary
    # share. Otherwise every addition can change the earlier passage cuts.
    # Keep priority weights, short-page redistribution and final packing.
    reserved_slots = max(0, max_pages - selected_count) if reserve_for_refill else 0
    budgets: dict[str, int] = {}
    unsettled = list(raw_needs)
    while unsettled:
        weight = reserved_slots + sum(weights[key] for key in unsettled)
        shares = {key: remaining * weights[key] // weight for key in unsettled}
        filled = [key for key in unsettled if raw_needs[key] <= shares[key]]
        if not filled:
            budgets.update(shares)
            break
        for key in filled:
            budgets[key] = raw_needs[key]
            remaining -= budgets[key]
        unsettled = [key for key in unsettled if key not in budgets]

    excerpts_by_eid: dict[str, str] = {}
    facet_counts: dict[str, int] = {}
    facet_groups: dict[str, list[int]] = {}
    for num, src, domain, facet, _ in selected_records:
        facet_counts[facet] = facet_counts.get(facet, 0) + 1
        facet_groups.setdefault(facet, []).append(num)
        excerpts_by_eid[src.evidence_id] = _focused_excerpt(
            src, q_terms, budgets.get(src.evidence_id, per_source_floor),
        )

    pairs = [(num, src) for num, src, _, _, _ in selected_records]
    meta_out = {
        'version': VERSION,
        'selected_count': len(pairs),
        'eligible_count': len(eligible),
        'unique_domains': len(domain_counts),
        'domain_counts': dict(sorted(domain_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        'facet_counts': facet_counts,
        'facet_groups': facet_groups,
        'per_source_byte_budgets': budgets,
        'excerpts_by_evidence_id': excerpts_by_eid,
        'total_budget_bytes': total_budget_bytes,
        'packed_bytes': sum(len(v.encode('utf-8')) for v in excerpts_by_eid.values()),
        'max_per_domain': max_per_domain,
        'dropped_domain_cap_count': dropped_domain_cap,
    }
    return pairs, meta_out


def _coerce_telemetry_dict(crawl_telemetry) -> dict:
    """Accept a dict, CrawlWaveTelemetry (to_dict), or Pydantic model (model_dump)."""
    if crawl_telemetry is None:
        return {}
    if isinstance(crawl_telemetry, dict):
        return crawl_telemetry
    to_dict = getattr(crawl_telemetry, 'to_dict', None)
    if callable(to_dict):
        data = to_dict()
        if isinstance(data, dict):
            return data
    model_dump = getattr(crawl_telemetry, 'model_dump', None)
    if callable(model_dump):
        data = model_dump()
        if isinstance(data, dict):
            return data
    return {}


def cited_site_summary(urls) -> dict:
    """Compare the actual bibliography with reading coverage using the same sites."""
    from collections import Counter
    from app.web_focus import source_site

    sites = Counter()
    for url in set(urls):
        try:
            parts = urlsplit(url or "")
            if parts.scheme in {"https", "http"} and parts.hostname:
                sites[source_site(parts.hostname)] += 1
        except ValueError:
            continue
    return {"cited_domains": len(sites), "cited_domain_counts": dict(sites.most_common())}


def compute_crawl_coverage_summary(
    evidence_list: list,
    crawl_telemetry: object = None,
    *,
    cited_ids: set[int] | list[int] | None = None,
    expected_facets: tuple[str, ...] | list[str] | None = None,
) -> dict:
    """Build unified crawl-scale & facet-coverage summary for adaptive waves and frontend masthead."""
    telemetry = _coerce_telemetry_dict(crawl_telemetry)
    reads, positions = _read_pages(evidence_list or [])

    domain_total: dict[str, int] = {}
    domain_fetched: dict[str, int] = {}
    facet_dist: dict[str, int] = {}
    discovered = set()
    truncated = 0

    for idx, src in enumerate(evidence_list or [], 1):
        key = _web_page_identity(src)
        if not key:
            continue
        domain = _normalized_domain(src)
        if key not in discovered:
            discovered.add(key)
            domain_total[domain] = domain_total.get(domain, 0) + 1
        if idx in reads:
            meta = (src.get("acquisition") if isinstance(src, dict) else src.acquisition) or {}
            truncated += int(bool(meta.get("truncated")))
            domain_fetched[domain] = domain_fetched.get(domain, 0) + 1
            facet = classify_evidence_facet(src)
            facet_dist[facet] = facet_dist.get(facet, 0) + 1

    from app.web_focus import source_site
    # Merge telemetry domain stats when crawl discovered more domains than were fetched into Evidence
    for row in telemetry.get('top_domains') or []:
        if isinstance(row, dict) and row.get('domain'):
            dom = source_site(str(row['domain']))
            cnt = int(row.get('count') or row.get('discovered') or 0)
            domain_total[dom] = max(domain_total.get(dom, 0), cnt)
        elif isinstance(row, (tuple, list)) and len(row) >= 2 and row[0]:
            dom = source_site(str(row[0]))
            domain_total[dom] = max(domain_total.get(dom, 0), int(row[1] or 0))

    discovered_pages = max(
        int(telemetry.get('discovered_total') or telemetry.get('discovered_pages') or 0),
        len(discovered),
    )
    fetched_pages = len(reads)
    unique_domains = len(domain_fetched)
    discovered_domains = max(
        int(telemetry.get('discovered_domains', telemetry.get('unique_domains')) or 0),
        len(domain_total),
    )
    waves_completed = int(
        telemetry.get('waves_completed')
        or telemetry.get('wave')
        or (1 if evidence_list else 0)
    )
    max_waves = int(telemetry.get('max_waves') or max(1, waves_completed))
    cited_urls = {positions[n] for n in cited_ids or () if type(n) is int and n in positions}

    top_domains = [
        {
            'domain': dom,
            'count': cnt,
            'fetched': domain_fetched.get(dom, 0),
        }
        for dom, cnt in sorted(domain_total.items(), key=lambda kv: (-domain_fetched.get(kv[0], 0), -kv[1], kv[0]))[:12]
    ]

    target_facets = tuple(expected_facets) if expected_facets else _DEFAULT_EXPECTED_FACETS
    min_per_facet = 2 if fetched_pages >= 20 else 1
    uncovered_facets = [f for f in target_facets if facet_dist.get(f, 0) < min_per_facet]

    summary = {
        'discovered_pages': discovered_pages,
        'fetched_pages': fetched_pages,
        'complete_pages': fetched_pages - truncated,
        'truncated_pages': truncated,
        'unique_domains': unique_domains,
        'discovered_domains': discovered_domains,
        'cited_sources': len(cited_urls),
        **cited_site_summary(cited_urls),
        'waves_completed': waves_completed,
        'max_waves': max_waves,
        'failed_pages': int(telemetry.get('failed_total') or telemetry.get('failed_pages') or 0),
        'top_domains': top_domains,
        'facet_distribution': facet_dist,
        'uncovered_facets': uncovered_facets,
        'elapsed_ms': telemetry.get('elapsed_ms'),
    }
    if telemetry.get('engines_used'):
        summary['engines_used'] = list(telemetry['engines_used'])
    if telemetry.get('queries_dispatched') is not None:
        summary['queries_dispatched'] = int(telemetry['queries_dispatched'])
    totals = telemetry.get('task_totals')
    if isinstance(totals, dict):
        summary['task_totals'] = dict(totals)
        summary.update({key: totals[key] for key in ('queries_dispatched', 'requests_dispatched', 'elapsed_ms')
                        if key in totals})
        summary['failed_pages'] = totals.get('failed_total', summary['failed_pages'])
    return summary


_POS_POLARITY_RE = re.compile(
    r'\b(?:outperform\w*|faster|improv\w*|increas\w*|higher|better|superior|gain\w*|reduc\w*\s+latency|acceler\w*|support\w*)\b|'
    r'优于|提升|提高|加快|更快|显著增强|下降延迟|降低成本|领先|支持',
    re.I,
)
_NEG_POLARITY_RE = re.compile(
    r'\b(?:underperform\w*|slower|degrad\w*|decreas\w*|worse|inferior|fail\w*|bottleneck|regression|increases?\s+latency|overhead|does\s+not\s+improve)\b|'
    r'劣于|下降|退化|变慢|更慢|延迟上升|未能提升|不如|受限|冲突|失败',
    re.I,
)
_METRIC_HINT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('latency', re.compile(r'\b(?:latency|ttft|tpot|p95|p99|response\s+time|runtime)\b|延迟|耗时|响应时间', re.I)),
    ('throughput', re.compile(r'\b(?:throughput|qps|tps|tokens?/s|pages?/s|speedup|accelerat\w*)\b|吞吐|加速|倍速', re.I)),
    ('accuracy', re.compile(r'\b(?:accuracy|f1|precision|recall|fidelity|score|pass@1|mmlu|gsm8k|rate)\b|准确率|召回率|精度|得分|保真度', re.I)),
    ('cost', re.compile(r'\b(?:cost|price|pricing|budget|revenue|market\s+size|valuation|spend)\b|成本|价格|营收|市场规模|估值', re.I)),
    ('adoption', re.compile(r'\b(?:adoption|share|growth|users|mau|dau)\b|采用率|渗透率|份额|增长率', re.I)),
)
_ENTITY_TOKEN_RE = re.compile(
    r'\b([A-Z][A-Za-z0-9\-_+]{2,24}(?:\s+[A-Z0-9][A-Za-z0-9\-_+]{1,16})?)\b|([\u4e00-\u9fff]{2,8}(?:模型|框架|系统|引擎|架构|算法|平台|数据库))'
)
_STOP_ENTITIES = frozenset({
    'the', 'this', 'that', 'these', 'those', 'however', 'moreover', 'table', 'figure',
    'section', 'results', 'benchmark', 'source', 'report', 'study', 'paper', 'key', 'finding',
    'counterpoint', 'conclusion', 'summary', 'overview', 'domain', 'metrics',
})


def _extract_claim_metric_and_entity(sentence: str, query_anchor: str) -> tuple[str, str]:
    metric = 'general_metric'
    for name, pat in _METRIC_HINT_PATTERNS:
        if pat.search(sentence):
            metric = name
            break
    entity = ''
    for m in _ENTITY_TOKEN_RE.finditer(sentence):
        cand = (m.group(1) or m.group(2) or '').strip()
        if cand and cand.casefold() not in _STOP_ENTITIES and len(cand) >= 2:
            entity = cand
            break
    if not entity:
        entity = query_anchor
    return entity, metric


def detect_evidence_contradictions(
    evidence_list: list,
    query: str = '',
    *,
    max_contradictions: int = 12,
) -> dict:
    """Cluster quantitative & directional claims across independent domains to surface cross-source contradictions."""
    from app.claim_verification import extract_quantitative_tuples

    if not evidence_list:
        return {
            'version': 'adrs-contradiction-triangulation-v1',
            'total_checked_sources': 0,
            'contradiction_count': 0,
            'contradictions': [],
        }

    q_terms = _terms(query)
    query_anchor = (q_terms[0] if q_terms else 'target_subject')[:32]
    leads = publication_leads(evidence_list)
    clusters: dict[tuple[str, str, str, str, str], list[dict]] = {}
    dir_clusters: dict[tuple[str, str, str, tuple[str, ...]], list[dict]] = {}
    checked_sources = 0

    for cid, src in enumerate(evidence_list, 1):
        meta = (getattr(src, 'acquisition', None) if not isinstance(src, dict) else src.get('acquisition')) or {}
        content = str((getattr(src, 'content', '') if not isinstance(src, dict) else src.get('content', '')) or '')
        if not content.strip() or cid in leads or meta.get('coverage') == 'discovery_only':
            continue
        checked_sources += 1
        domain = _normalized_domain(src)
        eid = str((getattr(src, 'evidence_id', '') if not isinstance(src, dict) else src.get('evidence_id', '')) or f'ev:{cid}')

        # Inspect top substantive sentences (bounded to keep O(N) fast over 100+ pages)
        sentences = [s.strip() for s in re.split(r'(?<=[。！？.!?])\s+|\n+', content[:6000]) if len(s.strip()) >= 18][:28]
        for sent in sentences:
            entity, metric = _extract_claim_metric_and_entity(sent, query_anchor)
            entity_key = entity.casefold()
            q_tuples = extract_quantitative_tuples(sent)
            # Keep dates independent of tuple extraction (including sentence-final years).
            period = ' '.join(re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)|\b[QH][1-4]\b|第[一二三四1-4]季度',
                                         sent, flags=re.I)).casefold()
            period = period or str(meta.get('period') or meta.get('year') or '')
            units = set()
            for qt in q_tuples:
                if qt['kind'] == 'year':
                    continue
                unit = qt['normalized_unit']
                units.add(unit)
                cluster_key = (entity_key, metric, qt['kind'], unit, period)
                clusters.setdefault(cluster_key, []).append({
                    'source_id': eid,
                    'citation_id': cid,
                    'domain': domain,
                    'entity': entity,
                    'value': qt['value'],
                    'normalized_value': qt['normalized_value'],
                    'unit': qt['unit'],
                    'normalized_unit': qt['normalized_unit'],
                    'raw': qt['raw'],
                    'excerpt': sent[:220],
                })
            pos = bool(_POS_POLARITY_RE.search(sent))
            neg = bool(_NEG_POLARITY_RE.search(sent))
            if pos ^ neg and metric != 'general_metric':
                dir_clusters.setdefault((entity_key, metric, period, tuple(sorted(units))), []).append({
                    'source_id': eid,
                    'citation_id': cid,
                    'domain': domain,
                    'entity': entity,
                    'direction': 'positive' if pos else 'negative',
                    'value': None,
                    'raw': 'positive' if pos else 'negative',
                    'unit': 'polarity',
                    'excerpt': sent[:220],
                })

    contradictions: list[dict] = []

    # 1. Quantitative cross-domain contradictions
    for (entity_key, metric, kind, unit, period), items in clusters.items():
        # Pick one representative per domain to avoid intra-domain noise
        by_domain: dict[str, dict] = {}
        for item in items:
            by_domain.setdefault(item['domain'], item)
        if len(by_domain) < 2:
            continue
        reps = list(by_domain.values())
        vals = [float(r['normalized_value']) for r in reps]
        vmin, vmax = min(vals), max(vals)
        if vmin == vmax:
            continue
        is_conflict = False
        spread_ratio = (vmax / max(abs(vmin), 1e-6)) if vmin > 0 else abs(vmax - vmin)
        if kind == 'percent':
            diff = abs(vmax - vmin)
            is_conflict = diff >= 8.0
            severity = 'high' if diff >= 20.0 else 'medium'
        elif kind in {'latency', 'multiplier', 'currency', 'memory', 'count'}:
            rel_diff = abs(vmax - vmin) / max(abs(vmax), 1e-6)
            is_conflict = rel_diff >= 0.25 and (vmax - vmin) > 0
            severity = 'high' if spread_ratio >= 1.8 or rel_diff >= 0.5 else 'medium'
        else:
            severity = 'medium'
        if not is_conflict:
            continue
        reps.sort(key=lambda r: float(r['normalized_value']))
        contradictions.append({
            'entity': reps[0]['entity'],
            'metric': metric,
            'kind': f'quantitative_{kind}',
            'period': period,
            'normalized_unit': unit,
            'severity': severity,
            'spread_ratio': round(spread_ratio, 3),
            'claims': [
                {
                    'source_id': r['source_id'],
                    'citation_id': r['citation_id'],
                    'domain': r['domain'],
                    'value': r['value'],
                    'normalized_value': r['normalized_value'],
                    'unit': r['unit'],
                    'raw': r['raw'],
                    'excerpt': r['excerpt'],
                }
                for r in reps[:6]
            ],
        })

    # 2. Directional polarity cross-domain contradictions
    for (entity_key, metric, period, _), items in dir_clusters.items():
        pos_by_dom = {r['domain']: r for r in items if r['direction'] == 'positive'}
        neg_by_dom = {r['domain']: r for r in items if r['direction'] == 'negative'}
        distinct_neg = [r for dom, r in neg_by_dom.items() if dom not in pos_by_dom]
        distinct_pos = [r for dom, r in pos_by_dom.items() if dom not in neg_by_dom]
        if not distinct_pos or not distinct_neg:
            continue
        paired = distinct_pos[:3] + distinct_neg[:3]
        contradictions.append({
            'entity': paired[0]['entity'],
            'metric': metric,
            'kind': 'directional_polarity',
            'period': period,
            'severity': 'medium',
            'spread_ratio': None,
            'claims': [
                {
                    'source_id': r['source_id'],
                    'citation_id': r['citation_id'],
                    'domain': r['domain'],
                    'value': r['direction'],
                    'raw': r['raw'],
                    'unit': 'polarity',
                    'excerpt': r['excerpt'],
                }
                for r in paired
            ],
        })

    severity_rank = {'high': 0, 'medium': 1, 'low': 2}
    contradictions.sort(key=lambda c: (severity_rank.get(c['severity'], 2), -len(c['claims']), c['entity']))
    contradictions = contradictions[:max_contradictions]
    return {
        'version': 'adrs-contradiction-triangulation-v1',
        'total_checked_sources': checked_sources,
        'contradiction_count': len(contradictions),
        'contradictions': contradictions,
    }
