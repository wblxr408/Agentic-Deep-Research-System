"""Deterministic query variants, orthogonal wide-web query matrices, and root-derived channel shares; no authority."""
from __future__ import annotations

import re
from math import ceil
from typing import Any

from app.channels.catalog import CATALOG, route_query
from app.query_scale import MAX_QUERY_VARIANTS

VERSION = 'adrs-query-routes-v1'

WIDE_WEB_FACETS: tuple[str, ...] = (
    'official_docs',
    'benchmarks',
    'technical_deep_dive',
    'academic_papers',
    'industry_reports',
    'engineering_cases',
    'community_critiques',
    'recent_updates',
)

# Strip execution-scale meta-instructions so faceted search queries stay laser-focused on the actual subject.
_SCOPE_META_STRIP = re.compile(
    r'(?:大规模(?:的)?(?:网站|网页|全网|互联网|网上|网络|全量|全景|系统|全面)?(?:调研|研究|扫描|搜索|搜集|梳理|普查|抓取|爬取|深潜)?'
    r'|全网(?:大规模|深度|全景|全面|广泛|百源)?(?:调研|研究|深潜|深挖|扫描|搜索|搜集|检索|梳理|摸排|普查|盘点)'
    r'|广撒网(?:式)?(?:调研|研究|搜索|扫描|检索|搜集)?'
    r'|(?:搜索?|查|扫描|爬|抓|遍历|覆盖|看|读|精读)\s*(?:几百|数百|上百|百余|超百|\d{1,4}|[一二两三四五]百)(?:\s*[-~～到至]\s*\d{1,4})?(?:\+|多|余|以上)?\s*(?:个|篇|页|家)?(?:网页|网站|页面|站点|来源)'
    r'|(?<![A-Za-z0-9_])(?:google\s+deep\s+research(?:\s+(?:style|level|scale|mode))?|deep[- ]web\s+(?:research|survey|crawl|sweep)|wide[- ]web\s+(?:research|survey|crawl)|(?:survey|search|crawl)\s+of\s+\d+\+?\s+(?:web\s*pages?|webpages?|websites?|sites?|pages?)|hundreds\s+of\s+(?:web\s*pages?|websites?|sites?))(?![A-Za-z0-9_])'
    r'|^(?:请帮我|帮我|请|我想|我要|能否|需要)\s*(?:进行|开展|做一下|做一次|做一个|写一份)?\s*)',
    re.I,
)

# Deterministic bilingual term hints so Chinese technical/research queries automatically get English facets too.
_BILINGUAL_HINTS: tuple[tuple[str, str], ...] = (
    ('多智能体架构', 'multi-agent architecture'),
    ('多智能体系统', 'multi-agent systems'),
    ('多智能体', 'multi-agent'),
    ('大语言模型', 'large language models'),
    ('大模型推理', 'LLM inference'),
    ('大模型', 'LLM'),
    ('具身智能', 'embodied AI'),
    ('多模态', 'multimodal'),
    ('检索增强生成', 'retrieval augmented generation RAG'),
    ('向量数据库', 'vector database'),
    ('智能体安全', 'AI agent security'),
    ('智能体', 'AI agent'),
    ('推理优化', 'inference optimization'),
    ('投机解码', 'speculative decoding'),
    ('强化学习', 'reinforcement learning'),
    ('开源框架', 'open source frameworks'),
    ('互联架构', 'interconnect architecture'),
    ('算力集群', 'GPU compute cluster'),
    ('量子计算', 'quantum computing'),
    ('新能源汽车', 'electric vehicles EV'),
    ('人形机器人', 'humanoid robots'),
    ('自主研究', 'deep research agent'),
    ('架构', 'architecture'),
    ('生态', 'ecosystem'),
    ('评测', 'evaluation benchmark'),
    ('基准', 'benchmark'),
    ('协议', 'protocol'),
    ('治理', 'governance'),
    ('安全', 'security'),
    ('量化', 'quantization'),
    ('微调', 'fine-tuning'),
    ('记忆', 'memory'),
    ('规划', 'planning'),
    ('编排', 'orchestration'),
    ('部署', 'deployment'),
    ('市场', 'market'),
    ('趋势', 'trends'),
)

_FACET_TEMPLATES_ZH: dict[str, tuple[str, ...]] = {
    'official_docs': ('官方文档 规格说明 技术文档', 'GitHub 开源仓库 文档 API 规范', '官方发布说明 架构文档'),
    'benchmarks': ('基准评测 性能对比 指标数据', '量化评估 延迟 吞吐 准确率 对比', '公开排行榜 消融实验 基准测试'),
    'technical_deep_dive': ('核心架构 技术原理 深度解析', '系统设计 关键机制 实现细节', '底层瓶颈 优化策略 源码剖析'),
    'academic_papers': ('顶会论文 arXiv 综述 研究进展', '学术文献 方法对比 实验结论', '前沿论文 理论框架 形式化分析'),
    'industry_reports': ('行业报告 白皮书 市场格局 落地趋势', '厂商布局 商业化进展 生态全景', '权威机构 分析报告 数据统计'),
    'engineering_cases': ('生产实践 工程博客 落地案例', '大规模部署 架构演进 实战经验', '最佳实践 踩坑总结 运维经验'),
    'community_critiques': ('局限性 挑战 争议 社区讨论', '失败模式 风险 权衡 痛点分析', '反面观点 瓶颈 替代方案对比'),
    'recent_updates': ('最新进展 2025 2026 版本更新 路线图', '新发布 演进方向 前沿动态', '近期突破 生态变化 最新实践'),
}

_FACET_TEMPLATES_EN: dict[str, tuple[str, ...]] = {
    'official_docs': ('official documentation specification GitHub', 'architecture specification developer docs', 'official reference guide API design'),
    'benchmarks': ('benchmark evaluation comparison metrics', 'latency throughput accuracy leaderboard', 'empirical benchmark ablation study'),
    'technical_deep_dive': ('architecture deep dive design patterns', 'system implementation internals mechanism', 'orchestration scaling optimization deep dive'),
    'academic_papers': ('arxiv survey paper research', 'ACL ICLR NeurIPS SIGIR paper', 'systematic literature review methodology'),
    'industry_reports': ('industry report whitepaper market adoption', 'ecosystem landscape enterprise trends', 'analyst report market forecast'),
    'engineering_cases': ('production case study engineering blog', 'lessons learned deployment at scale', 'real-world architecture postmortem'),
    'community_critiques': ('limitations tradeoffs critiques failure modes', 'challenges bottlenecks Reddit HackerNews discussion', 'alternatives comparison drawbacks'),
    'recent_updates': ('latest updates 2025 2026 release roadmap', 'state of the art recent breakthroughs', 'new releases emerging standards'),
}


def _clean_topic_stem(query: str) -> str:
    cleaned = _SCOPE_META_STRIP.sub(' ', query or '')
    cleaned = re.sub(r'[，,。；;！!？?]+', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if len(cleaned) < 4:
        return (query or '').strip()
    return cleaned[:160]


def _english_topic_stem(stem: str, understanding: dict[str, Any] | None = None) -> str:
    snapshot = understanding or {}
    scope_contract = snapshot.get('scope_contract') or {}
    if isinstance(scope_contract.get('english_academic_query'), str) and scope_contract['english_academic_query'].strip():
        return scope_contract['english_academic_query'].strip()[:160]
    if not re.search(r'[\u3400-\u9fff]', stem):
        return stem[:160]
    parts: list[str] = []
    # Preserve ASCII technical acronyms/identifiers (e.g. KV-cache, LLM, MCP, A2A, RAG, 2025)
    ascii_tokens = re.findall(r'[A-Za-z][A-Za-z0-9_./+-]{1,}|(?:19|20)\d{2}', stem)
    parts.extend(ascii_tokens)
    remaining = stem
    for zh, en in _BILINGUAL_HINTS:
        if zh in remaining:
            parts.append(en)
            remaining = remaining.replace(zh, ' ')
    # Preserve entity ASCII aliases if present in frozen slots
    for ent in (snapshot.get('slots') or {}).get('entities', []):
        for alias in (ent.get('name'), *(ent.get('aliases') or ())):
            if isinstance(alias, str) and alias.isascii() and alias.strip():
                parts.append(alias.strip())
    deduped = list(dict.fromkeys(p.strip() for p in parts if p and p.strip()))
    if deduped:
        return ' '.join(deduped)[:160]
    return stem[:160]


def build_wide_web_query_matrix(
    query: str,
    understanding: dict[str, Any] | None = None,
    *,
    wave: int = 1,
    limit: int | None = None,
    uncovered_facets: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Generate an orthogonal multi-facet ZH+EN query matrix for comprehensive / deep_web sweeps.

    Pure deterministic, no extra LLM calls, no authority expansion. Respects non-public data_class.
    """
    original = (query or '').strip()
    if not original:
        return []
    channel, operation, _ = route_query(original)
    snapshot = understanding or {}
    data_class = (snapshot.get('network_context') or {}).get('data_class') or (
        (snapshot.get('data_governance') or {}).get('initial_class') or 'public'
    )
    if data_class != 'public' or operation == 'read' or channel != 'web':
        return [{'query': original, 'facet': 'official_docs', 'language': 'zh' if re.search(r'[\u3400-\u9fff]', original) else 'en', 'wave': max(1, int(wave)), 'reason': 'original_plan_query'}]

    scope_contract = snapshot.get('scope_contract') or {}
    tier = scope_contract.get('tier', 'standard')
    default_limit = int(
        scope_contract.get('queries_per_wave')
        or {'pilot': 2, 'standard': 5, 'comprehensive': 10, 'deep_web': 14}.get(tier, 5)
    )
    target_count = max(1, min(16, int(limit if limit is not None else default_limit)))

    stem = _clean_topic_stem(original)
    has_zh = bool(re.search(r'[\u3400-\u9fff]', stem))
    en_stem = _english_topic_stem(stem, snapshot)
    slots = snapshot.get('slots') or {}
    window = slots.get('time_window') or {}
    year_hint = ''
    if window.get('start_date') and window.get('end_date') and not re.search(r'(?<!\d)(?:19|20)\d{2}(?!\d)', stem):
        start_y, end_y = str(window['start_date'])[:4], str(window['end_date'])[:4]
        year_hint = start_y if start_y == end_y else f'{start_y} {end_y}'

    entities = [
        item['name'] for item in slots.get('entities', [])
        if isinstance(item, dict) and item.get('name') and not _contains(stem, item['name'])
    ][:2]
    entity_prefix = (' '.join(entities) + ' ') if entities else ''

    # Prioritize uncovered facets when invoked for Wave 2..N adaptive drill-down
    ordered_facets: list[str] = []
    for f in (uncovered_facets or ()):
        if f in WIDE_WEB_FACETS and f not in ordered_facets:
            ordered_facets.append(f)
    for f in WIDE_WEB_FACETS:
        if f not in ordered_facets:
            ordered_facets.append(f)

    wave_idx = max(0, int(wave) - 1)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(q: str, facet: str, lang: str, reason: str) -> None:
        normalized = re.sub(r'\s+', ' ', q).strip()[:280]
        if not normalized:
            return
        v_chan, v_op, _ = route_query(normalized)
        if (v_chan, v_op) != ('web', 'search'):
            return
        key = normalized.casefold()
        if key in seen:
            return
        seen.add(key)
        candidates.append({
            'query': normalized,
            'facet': facet,
            'language': lang,
            'wave': max(1, int(wave)),
            'reason': reason,
        })

    # Pass 1: Cover all orthogonal facets in primary query language (Wave 1 always preserves clean stem/original first)
    primary_lang = 'zh' if has_zh else 'en'
    primary_templates = _FACET_TEMPLATES_ZH if has_zh else _FACET_TEMPLATES_EN
    for idx, facet in enumerate(ordered_facets):
        if len(candidates) >= target_count:
            break
        tpls = primary_templates[facet]
        mod = tpls[wave_idx % len(tpls)]
        if wave == 1 and idx == 0 and not uncovered_facets:
            q_text = f'{entity_prefix}{stem} {year_hint} {mod}'.strip()
        else:
            q_text = f'{entity_prefix}{stem} {year_hint} {mod}'.strip()
        _add(q_text, facet, primary_lang, f'wide_web_facet:{facet}')

    # Pass 2: Cross-lingual English expansion (when primary is Chinese) or secondary-angle English drill-down
    # Ensures comprehensive (10) & deep_web (14-16) achieve maximum global web domain diversity!
    cross_facets = (
        'academic_papers',
        'benchmarks',
        'official_docs',
        'technical_deep_dive',
        'engineering_cases',
        'community_critiques',
        'industry_reports',
        'recent_updates',
    )
    en_base = en_stem if en_stem else stem
    for facet in [*ordered_facets[:4], *(f for f in cross_facets if f not in ordered_facets[:4])]:
        if len(candidates) >= target_count:
            break
        tpls = _FACET_TEMPLATES_EN[facet]
        mod = tpls[(wave_idx + (0 if has_zh else 1)) % len(tpls)]
        q_text = f'{en_base} {year_hint} {mod}'.strip()
        _add(q_text, facet, 'en', f'wide_web_cross_lingual:{facet}' if has_zh else f'wide_web_angle2:{facet}')

    # Pass 3: If still below target_count (e.g. target_count == 16), add secondary primary-language drill-down angles
    for facet in ordered_facets:
        if len(candidates) >= target_count:
            break
        tpls = primary_templates[facet]
        mod = tpls[(wave_idx + 1) % len(tpls)]
        q_text = f'{entity_prefix}{stem} {year_hint} {mod}'.strip()
        _add(q_text, facet, primary_lang, f'wide_web_depth2:{facet}')

    return candidates[:target_count]


def _term_pattern(term):
    expression = re.escape(term)
    if term and term[0].isascii() and term[0].isalnum():
        expression = r'(?<![A-Za-z0-9_])' + expression
    if term and term[-1].isascii() and term[-1].isalnum():
        expression += r'(?![A-Za-z0-9_])'
    return expression


def _contains(text, term):
    return bool(re.search(_term_pattern(term), text, re.I))


def search_route(
    query,
    understanding,
    *,
    channels=None,
    remaining_calls,
    remaining_seconds,
    remaining_nodes=1,
    max_results=10,
    web_only=False,
):
    """Original first. Every returned variant still needs source-policy admission."""
    original = query.strip()
    channel, operation, value = route_query(original)
    explicit = operation == 'read' or original.partition(':')[0].strip().lower() in CATALOG or channel != 'web'
    snapshot = understanding or {}
    options = snapshot.get('query_rewriting') or {'max_variants': 1, 'term_aliases': {}}
    slots = snapshot.get('slots') or {}
    scope_contract = snapshot.get('scope_contract') or {}
    candidates = [{'query': original, 'reason': 'original_plan_query'}]
    if not explicit:
        # Later nonpublic evidence may narrow the original public query plan.
        if (snapshot.get('network_context') or {}).get('data_class', 'public') == 'public':
            terms = [term for term in options.get('scale_terms', ()) if term not in value]
            if terms:
                candidates.append({'query': ' '.join([value, *terms]), 'reason': 'public_scale_criteria'})
        names = [
            item['name']
            for item in slots.get('entities', [])
            if not any(_contains(value, name) for name in [item['name'], *item.get('aliases', [])])
        ]
        window = slots.get('time_window') or {}
        # Include up to 4 missing entities for multi-entity comparisons instead of truncating at 2
        additions = names[:4] if snapshot.get('query_type') == 'comparison' else names[:2]
        if window and not re.search(r'(?<!\d)(?:19|20)\d{2}(?!\d)', value):
            additions = [*additions, window['start_date'][:4] + ' ' + window['end_date'][:4]]
        # Explicit aliases are query alternatives, not proof of entity identity.
        for term, aliases in options.get('term_aliases', {}).items():
            group = [term, *aliases]
            matched = next((item for item in group if _contains(value, item)), None)
            if matched:
                for alias in group:
                    if alias == matched:
                        continue
                    candidates.append({
                        'query': re.sub(_term_pattern(matched), lambda _: alias, value, flags=re.I),
                        'reason': 'explicit_term_alias',
                        'term': matched,
                        'alias': alias,
                    })
        if additions:
            candidates.append({'query': ' '.join([value, *additions]), 'reason': 'frozen_entity_time_context'})
        if (
            scope_contract.get('tier') in ('comprehensive', 'deep_web')
            and (snapshot.get('network_context') or {}).get('data_class', 'public') == 'public'
        ):
            matrix_limit = int(scope_contract.get('queries_per_wave') or (14 if scope_contract.get('tier') == 'deep_web' else 10))
            for item in build_wide_web_query_matrix(value, snapshot, wave=1, limit=matrix_limit):
                candidates.append({
                    'query': item['query'],
                    'reason': item['reason'],
                    'facet': item['facet'],
                    'language': item['language'],
                })
    unique = []
    seen = set()
    rejected = []
    for item in candidates:
        key = item['query'].casefold()
        variant_channel, variant_operation, _ = route_query(item['query'])
        if (variant_channel, variant_operation) != (channel, operation):
            rejected.append({**item, 'rejection': 'query_variant_changed_transport'})
            continue
        if unique and len(item['query']) > 1800:
            rejected.append({**item, 'rejection': 'expanded_query_too_long'})
            continue
        if key not in seen and item['query'] and (not unique or len(item['query']) <= 1800):
            unique.append(item)
            seen.add(key)

    calls = max(0, min(int(remaining_calls), ceil(max(0, int(remaining_calls)) / max(1, remaining_nodes))))
    variant_capacity = (
        max(1, calls // 3)
        if (snapshot.get('source_followup') or {}).get('version')
        in {'adrs-discovery-handoff-v1', 'adrs-discovery-handoff-v2', 'adrs-discovery-handoff-v3'}
        else calls
    )
    followup = (snapshot.get('research_strategy') or {}).get('source_followup') or snapshot.get('source_followup') or {}
    if channel == 'web' and operation == 'search' and followup.get('provider_fallback_before_expansion'):
        variant_capacity = max(1, calls // 3)

    # Honor ExecutionScopeContract caps (pilot -> 1 variant, top_k=5; standard -> 2, top_k=10; comprehensive -> 3, top_k=15; deep_web -> 6..16, top_k=25)
    configured_variants = int(options.get('max_variants', 1))
    scope_variant_cap = scope_contract.get('max_query_variants')
    tier = scope_contract.get('tier')
    if isinstance(scope_variant_cap, int) and scope_variant_cap >= 1:
        if tier == 'pilot':
            effective_variant_limit = min(configured_variants, scope_variant_cap)
        elif tier == 'deep_web':
            effective_variant_limit = max(1, min(MAX_QUERY_VARIANTS, max(configured_variants, scope_variant_cap)))
        else:
            effective_variant_limit = max(1, min(8, max(configured_variants, scope_variant_cap) if tier == 'comprehensive' else configured_variants))
    else:
        effective_variant_limit = configured_variants

    scope_top_k = scope_contract.get('search_top_k')
    if isinstance(scope_top_k, int) and scope_top_k >= 1:
        if tier == 'pilot':
            effective_top_k = min(int(max_results), int(scope_top_k))
        elif tier == 'deep_web':
            effective_top_k = max(int(max_results), int(scope_top_k))
        else:
            effective_top_k = int(max_results)
    else:
        effective_top_k = int(max_results)

    count = min(MAX_QUERY_VARIANTS, effective_variant_limit, variant_capacity, calls, len(unique)) if remaining_seconds > 0 else 0
    variants = unique[:count]
    requested = [channel] if explicit else list(channels or [channel])
    selected = []
    skipped = []
    for name in requested:
        reason = (
            'source_scope_requires_web_transport'
            if web_only and name != 'web'
            else 'unsupported_channel_operation'
            if name not in CATALOG or operation not in CATALOG[name].operations
            else None
        )
        if reason:
            skipped.append({'channel': name, 'reason': reason})
        elif name not in selected:
            selected.append(name)
    # Each selected channel needs at least one real request.
    available = calls // max(1, len(variants))
    for name in selected[available:]:
        skipped.append({'channel': name, 'reason': 'original_call_share_insufficient'})
    selected = selected[:available]
    return {
        'version': VERSION,
        'original_query': original,
        'variants': variants,
        'omitted_variants': unique[count:],
        'rejected_variants': rejected,
        'explicit_transport': explicit,
        'channels': selected,
        'skipped_channels': skipped,
        'max_calls': calls,
        'timeout_seconds': max(0, float(remaining_seconds)) / max(1, remaining_nodes),
        'top_k': min(30, max(1, effective_top_k)),
        'variant_limit': effective_variant_limit,
        'representation': {
            'lexical': 'literal_terms_and_explicit_aliases',
            'learned_sparse': 'internal_opt_in_only_external_channels_receive_text_queries',
            'dense': 'internal_retrieval_only_when_explicitly_enabled',
            'behavioral': 'no_authorized_behavior_dataset_or_model',
        },
        'authority': 'existing_owner_channels_source_policy_and_root_budget',
    }
