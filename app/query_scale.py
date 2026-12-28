"""Three-axis research scale semantics and bounded execution scope contracts.

Separates three previously conflated concepts:
1. Execution scope tier (Axis A): pilot / standard / comprehensive / deep_web research effort.
2. Evidence & sample caps (Axis B): explicit paper/source/webpage/word limits (e.g. "3-5篇", "搜200个网页").
3. Subject entity metrics (Axis C): attributes of the researched subject (e.g. "500人以上科技公司").

Pure deterministic module: no network, DB write, tool call or LLM invocation.
"""
from __future__ import annotations

from decimal import Decimal
import re
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from app.research_perspectives import MAX_PERSPECTIVES
from app.research_scope import ScopeRecord

MAX_QUERY_VARIANTS = 16
MAX_FETCHED_PAGES = 300
MAX_READING_BYTES = MAX_FETCHED_PAGES * 1800
MAX_DISCOVERED_URLS = 3000

VERSION = 'adrs-scope-contract-v1'
ScopeTier = Literal['pilot', 'standard', 'comprehensive', 'deep_web']
ScopeTierSource = Literal['explicit_option', 'query_deterministic', 'query_llm_parser', 'preference', 'default']
QueryLanguage = Literal['zh', 'en', 'mixed']


class WorkCountRange(ScopeRecord):
    min_works: int | None = Field(default=None, ge=1, le=50)
    max_works: int | None = Field(default=None, ge=1, le=50)
    approximate: bool = False
    raw: str = Field(default='', max_length=120)

    @model_validator(mode='after')
    def valid_bounds(self):
        if self.min_works is not None and self.max_works is not None and self.min_works > self.max_works:
            raise ValueError('work_count_bounds_reversed')
        return self


class WideWebProfile(ScopeRecord):
    target_discovered_urls: int = Field(default=45, ge=1, le=MAX_DISCOVERED_URLS)
    target_fetched_pages: int = Field(default=18, ge=1, le=MAX_FETCHED_PAGES)
    crawl_waves: int = Field(default=2, ge=1, le=6)
    queries_per_wave: int = Field(default=5, ge=1, le=16)
    max_per_domain: int = Field(default=3, ge=1, le=60)
    fetch_concurrency: int = Field(default=8, ge=1, le=32)


class ExecutionScopeContract(ScopeRecord):
    schema_version: Literal['adrs-scope-contract-v1'] = 'adrs-scope-contract-v1'
    tier: ScopeTier = 'standard'
    tier_source: ScopeTierSource = 'default'
    tier_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    tier_signals: tuple[str, ...] = Field(default=(), max_length=8)
    effective_depth: Literal['brief', 'standard', 'deep'] = 'standard'
    effective_output_length: Literal['short', 'medium', 'long'] = 'medium'
    max_sources: int = Field(default=12, ge=1, le=MAX_FETCHED_PAGES)
    target_works: WorkCountRange | None = None
    initial_search_limit: int = Field(default=3, ge=1, le=16)
    max_query_variants: int = Field(default=2, ge=1, le=MAX_QUERY_VARIANTS)
    search_top_k: int = Field(default=10, ge=1, le=30)
    max_discovery_depth: int = Field(default=3, ge=1, le=4)
    target_plan_nodes: tuple[int, int] = (4, 8)
    max_replans_cap: int = Field(default=2, ge=0, le=6)
    recommended_autonomy: Literal['single_pass', 'bounded'] = 'bounded'
    max_perspectives: int = Field(default=4, ge=0, le=MAX_PERSPECTIVES)
    followup_limit: int = Field(default=2, ge=0, le=5)
    reading_budget_bytes: int = Field(default=48_000, ge=12_000, le=MAX_READING_BYTES)
    target_discovered_urls: int = Field(default=45, ge=1, le=MAX_DISCOVERED_URLS)
    target_fetched_pages: int = Field(default=18, ge=1, le=MAX_FETCHED_PAGES)
    crawl_waves: int = Field(default=2, ge=1, le=6)
    queries_per_wave: int = Field(default=5, ge=1, le=16)
    max_per_domain: int = Field(default=3, ge=1, le=60)
    fetch_concurrency: int = Field(default=8, ge=1, le=32)
    wide_web_profile: WideWebProfile | None = None
    word_budget_hint: int | None = Field(default=None, ge=100, le=50_000)
    query_language: QueryLanguage = 'zh'
    is_academic: bool = False
    english_academic_query: str | None = Field(default=None, max_length=300)
    scope_conflict: bool = False
    authority: Literal['bounded_by_server_permissions_and_root_budget'] = 'bounded_by_server_permissions_and_root_budget'

    @field_validator('max_perspectives', mode='before')
    @classmethod
    def clamp_legacy_perspectives(cls, value):
        # Frozen v1 deep-web snapshots previously advertised up to eight.
        return MAX_PERSPECTIVES if value in (7, 8) else value

    @model_validator(mode='after')
    def sync_wide_web_profile(self):
        if self.wide_web_profile is None:
            object.__setattr__(
                self,
                'wide_web_profile',
                WideWebProfile(
                    target_discovered_urls=self.target_discovered_urls,
                    target_fetched_pages=self.target_fetched_pages,
                    crawl_waves=self.crawl_waves,
                    queries_per_wave=self.queries_per_wave,
                    max_per_domain=self.max_per_domain,
                    fetch_concurrency=self.fetch_concurrency,
                ),
            )
        else:
            p = self.wide_web_profile
            object.__setattr__(self, 'target_discovered_urls', p.target_discovered_urls)
            object.__setattr__(self, 'target_fetched_pages', p.target_fetched_pages)
            object.__setattr__(self, 'crawl_waves', p.crawl_waves)
            object.__setattr__(self, 'queries_per_wave', p.queries_per_wave)
            object.__setattr__(self, 'max_per_domain', p.max_per_domain)
            object.__setattr__(self, 'fetch_concurrency', p.fetch_concurrency)
        return self


# Alias for peer modules referencing ScaleBudgetContract
ScaleBudgetContract = ExecutionScopeContract

SCOPE_TIER_DEFAULTS: dict[ScopeTier, dict[str, Any]] = {
    'pilot': {
        'effective_depth': 'brief',
        'effective_output_length': 'short',
        'max_sources': 5,
        'initial_search_limit': 2,
        'max_query_variants': 1,
        'search_top_k': 5,
        'max_discovery_depth': 2,
        'target_plan_nodes': (2, 4),
        'max_replans_cap': 0,
        'recommended_autonomy': 'single_pass',
        'max_perspectives': 2,
        'followup_limit': 1,
        'reading_budget_bytes': 24_000,
        'target_discovered_urls': 12,
        'target_fetched_pages': 5,
        'crawl_waves': 1,
        'queries_per_wave': 2,
        'max_per_domain': 2,
        'fetch_concurrency': 4,
    },
    'standard': {
        'effective_depth': 'standard',
        'effective_output_length': 'medium',
        'max_sources': 12,
        'initial_search_limit': 3,
        'max_query_variants': 2,
        'search_top_k': 10,
        'max_discovery_depth': 3,
        'target_plan_nodes': (4, 8),
        'max_replans_cap': 1,
        'recommended_autonomy': 'bounded',
        'max_perspectives': 4,
        'followup_limit': 2,
        'reading_budget_bytes': 48_000,
        'target_discovered_urls': 45,
        'target_fetched_pages': 18,
        'crawl_waves': 2,
        'queries_per_wave': 5,
        'max_per_domain': 3,
        'fetch_concurrency': 8,
    },
    'comprehensive': {
        'effective_depth': 'deep',
        'effective_output_length': 'long',
        'max_sources': 24,
        'initial_search_limit': 4,
        'max_query_variants': 3,
        'search_top_k': 15,
        'max_discovery_depth': 3,
        'target_plan_nodes': (6, 14),
        'max_replans_cap': 3,
        'recommended_autonomy': 'bounded',
        'max_perspectives': 6,
        'followup_limit': 3,
        'reading_budget_bytes': 96_000,
        'target_discovered_urls': 120,
        'target_fetched_pages': 45,
        'crawl_waves': 3,
        'queries_per_wave': 10,
        'max_per_domain': 4,
        'fetch_concurrency': 14,
    },
    'deep_web': {
        'effective_depth': 'deep',
        'effective_output_length': 'long',
        'max_sources': 85,
        'initial_search_limit': 14,
        'max_query_variants': 6,
        'search_top_k': 25,
        'max_discovery_depth': 4,
        'target_plan_nodes': (8, 16),
        'max_replans_cap': 4,
        'recommended_autonomy': 'bounded',
        'max_perspectives': MAX_PERSPECTIVES,
        'followup_limit': 4,
        'reading_budget_bytes': 220_000,
        'target_discovered_urls': 260,
        'target_fetched_pages': 85,
        'crawl_waves': 4,
        'queries_per_wave': 14,
        'max_per_domain': 5,
        'fetch_concurrency': 20,
    },
}


def is_wide_web_enabled(scope_contract: ExecutionScopeContract | dict[str, Any] | None) -> bool:
    """Shared predicate for invoking multi-wave wide-web crawl (aligned with workflow-aci)."""
    if scope_contract is None:
        return False
    if isinstance(scope_contract, ExecutionScopeContract):
        return scope_contract.tier in ('comprehensive', 'deep_web') or scope_contract.target_discovered_urls >= 60
    if isinstance(scope_contract, dict):
        tier = scope_contract.get('tier')
        discovered = scope_contract.get('target_discovered_urls')
        if discovered is None and isinstance(scope_contract.get('wide_web_profile'), dict):
            discovered = scope_contract['wide_web_profile'].get('target_discovered_urls')
        return tier in ('comprehensive', 'deep_web') or (isinstance(discovered, int) and discovered >= 60)
    return False

# ==============================================================
# Axis C: Subject entity metric parsing & Axis B sample caps
# ==============================================================

_METRICS = {
    '员工人数': ('员工人数', '员工规模', '员工数', '员工', '职工人数', '雇员', 'employees', 'staff'),
    '月活用户': ('月活跃用户数', '月活跃用户', '月活用户', '月活', 'MAU'),
    '日活用户': ('日活跃用户数', '日活跃用户', '日活用户', '日活', 'DAU'),
    '用户数': ('用户规模', '用户数', '用户', 'users'),
    '年营收': ('年营业收入', '年收入', '年营收', 'annual revenue'),
    '营收': ('营业收入', '营收', 'revenue'),
    '市场规模': ('市场规模', '市场容量', 'market size'),
    '融资额': ('融资金额', '融资额', '融资'),
    '人数': ('团队人数', '团队规模', '人数', '人员规模'),
    '论文数': ('代表论文', '代表性论文', '论文数量', '论文数', '论文', '文献', 'papers', 'articles', 'publications'),
    '来源数': ('来源数', '资料数', '文献数', '参考资料', 'sources', 'references'),
    '样本量': ('样本量', '样本数', '样本', 'samples'),
    '并发请求': ('每秒请求数', 'QPS'),
}
_LABEL = {alias.casefold(): name for name, aliases in _METRICS.items() for alias in aliases}
_METRIC = '|'.join(sorted(map(re.escape, _LABEL), key=len, reverse=True))
_IMPLIED_UNIT = {
    '员工人数': '人', '人数': '人', '用户数': '人', '月活用户': '人', '日活用户': '人',
    '论文数': '篇', '来源数': '个', '并发请求': 'QPS', '样本量': '个',
}
_UNIT_LABEL = {'名': '人', '人民币': '元', '人民币元': '元', 'usd': '美元', 'cny': '元', 'qps': 'QPS'}
_CURRENCIES = {'元', '美元', '欧元', '港元'}
_UNIT_METRIC = {
    '人': '人数', '篇': '论文数', '家': '样本量', '所': '样本量', 'QPS': '并发请求',
    '条': '记录数', '台': '设备数', '例': '样本量', '份': '样本量',
}
_UNIT = r'人民币元|人民币|美元|欧元|港元|元|USD\b|CNY\b|QPS\b|人(?!工|民)|名|篇|家|所|条|台|例|份|个'
_NUMBER = (
    r'(?:\d{1,3}(?:,\d{3}){1,4}|\d{1,15})(?:\.\d{1,6})?'
    r'(?:[^\S\r\n]{0,4}(?:万亿|百万|千万|[百千万亿]|[kmb](?![a-z])))?'
    r'|[零〇一二两三四五六七八九十百千万亿]{1,15}(?:[^\S\r\n]{1,4}[百千万亿]{1,2})?'
)
_BOUND = {
    'ge': ('至少', '不低于', '不少于', '大于等于', '不小于', '达到', '以上', '及以上', '>=', '≥',
           'at least', 'or more', 'min', 'minimum', '+'),
    'gt': ('超过', '多于', '高于', '大于', '>', 'more than', 'over'),
    'le': ('至多', '最多', '不高于', '不超过', '小于等于', '不大于', '以下', '及以下', '以内', '<=', '≤',
           'at most', 'up to', 'max', 'maximum', 'or fewer', 'or less', 'no more than', 'top'),
    'lt': ('少于', '低于', '小于', '不足', '<', 'less than', 'under', 'fewer than'),
}
_SIGN = {word: op for op, words in _BOUND.items() for word in words}
_COMPARE = '|'.join(sorted(map(re.escape, (w for w in _SIGN if w not in {'+', 'max', 'min', 'or more', 'or fewer', 'or less'})), key=len, reverse=True))
_TAIL_WORDS = r'及以上|及以下|以上|以下|以内|左右|上下|\b(?:max|maximum|or\s+fewer|or\s+less|or\s+more|min|minimum)\b|\+'
_LINK = r'到|至|~|～|–|—|-|to'
_MEASURE = re.compile(
    rf'(?<![a-z0-9.,])(?=\S)(?P<cmp>{_COMPARE})?\s{{0,4}}(?P<approx>大约|约为|约|大致|about|~|≈)?\s{{0,4}}'
    rf'(?P<a>{_NUMBER})(?!\d)(?:\s{{0,4}}(?P<left_unit>{_UNIT})?\s{{0,4}}(?P<link>{_LINK})'
    rf'\s{{0,4}}(?P<b>{_NUMBER})(?!\d))?\s{{0,4}}(?P<unit>{_UNIT})?'
    rf'(?:\s{{0,4}}(?P<after>{_METRIC}))?(?:\s{{0,4}}(?P<tail>{_TAIL_WORDS}))?',
    re.I,
)
_BEFORE = re.compile(
    rf'({_METRIC})(?:规模|人数|数量|必须|要求|需|为|是|达|在|从|约|有|介于|改为|改成|更正为|调整为|[：:=、\s]){{0,6}}$',
    re.I,
)
_CONJUNCTION = re.compile(rf'[\s，,]*(?:并且|而且|且|并|同时|和|与|及|and)\s*(?:{_METRIC})?\s*', re.I)
_CORRECTION = re.compile(r'更正(?:为)?|改(?:为|成|按|用)|调整(?:为|到)|实际要|而是|instead', re.I)
_NEGATED = re.compile(r'(?:不是|并非|不要|不采用|不用|无需|不必|不进行|取消|去掉|排除|避免|非|\b(?:not|no|without|avoid|don[\'’]t|do\s+not)\s+)(?:[^，。；,;\n]{0,14})$', re.I)
_IGNORED_METRIC = re.compile(rf'(?:不按|不看|取消|忽略|不考虑|不再按)({_METRIC})', re.I)
_OPEN = re.compile(
    rf'({_METRIC}|规模)(?:均)?(?:不限|不设限|不限定|不限制)|'
    rf'(?:不限定?|不限制|不设|取消)(?:企业|公司)?({_METRIC}|规模)(?:门槛|限制)?',
    re.I,
)
_DEFER = re.compile(
    r'(?:不用|不要|无需|别|不再)追问|(?:依|按)(?:公开|资料|来源|各自)(?:披露)?口径|'
    r'不设(?:数值)?门槛|(?:跳过|略过)(?:规模|澄清|补充)|直接(?:开始)?(?:研究|调研)'
)

# Classifier exclusion: "写一份报告", "输出一份精简版PDF报告", "做一个分析" must NOT parse as 样本量=1.
_CLASSIFIER_VERB_BEFORE = re.compile(
    r'(?:写|撰写|做|给|给我|生成|输出|提供|准备|出|形成|来|整理|汇总|总结|撰写|调研|研究|分析|找|看|读)\s*(?:成|为)?\s*$'
)
_CLASSIFIER_NOUN_AFTER = re.compile(
    r'^\s*(?:关于|针对)?[^，,。；;\n]{0,18}?(?:报告|简报|摘要|总结|综述|分析|方案|指南|对比|清单|文档|研究|PPT|PDF|Markdown|HTML|精简版|简要版|完整版)',
    re.I,
)

# ==============================================================
# Axis A: Execution Scope Tier detection (ZH + EN)
# ==============================================================

_SUBJECT_NOUNS_BUSINESS = r'企业|公司|厂商|机构|组织|团队|部门|医院|学校|高校|商店|门店|银行|基金|companies|enterprises|firms|organizations|teams|startups'
_SUBJECT_NOUNS_INFRA = r'GPU集群|算力集群|GPU|集群|算力|大模型|模型|参数|数据(?:集|库|中心)?|网络|系统|电网|实验|训练|推理|基础设施|clusters?|models?|datasets?|networks?|infrastructure|benchmarks?'
_SUBJECT_NOUNS_ALL = rf'(?:{_SUBJECT_NOUNS_BUSINESS}|{_SUBJECT_NOUNS_INFRA})'

# Execution-scope cues (never match when immediately modifying a subject noun)
_PILOT_EXEC = re.compile(
    rf'(?:小范围(?:的)?(?:调研|研究|摸底|梳理|了解|扫描|试探|评估|分析)?'
    rf'|小规模(?:的)?(?:摸底|调研|研究|梳理|试探|探索|扫描|抽样|预研|试点)'
    rf'|先(?:小规模|小范围)?摸底|摸底(?:调研|研究|一下)?'
    rf'|初步(?:调研|研究|了解|梳理|探索|评估|摸底)'
    rf'|快速(?:调研|了解|概览|摸底|扫描|梳理|上手)'
    rf'|简单(?:调研|了解|梳理|看看|汇总)'
    rf'|轻(?:度|量级?)(?:调研|研究|梳理|概览)'
    rf'|精简(?:版|报告|调研|总结)|简要(?:调研|了解|梳理|版|概览)|简明(?:说明|版|报告|概览)|一页纸(?:总结|报告)?'
    rf'|只看(?:几|少量|少数|[一二两三四五1-5](?![零〇一二两三四五六七八九十百千万\d]))|先看(?:几|少量|少数|[一二两三四五1-5](?![零〇一二两三四五六七八九十百千万\d]))'
    rf'|\b(?:small[- ]scale(?:\s+(?:quick\s+)?(?:survey|study|scan|research|review|pilot|exploration))?'
    rf'|pilot\s+(?:study|survey|scan|research|review)'
    rf'|quick\s+(?:survey|scan|overview|brief|review|summary|look)'
    rf'|lightweight\s+(?:survey|research|review|overview)'
    rf'|preliminary\s+(?:survey|study|research|scan)'
    rf'|brief\s+(?:overview|summary|survey|scan|report)'
    rf'|concise\s+(?:overview|summary|report)'
    rf'|narrow\s+scope)\b)',
    re.I,
)

_DEEP_WEB_EXEC = re.compile(
    r'(?:大规模(?:的)?(?:网站|网页|全网|互联网|网上|网络)(?:调研|研究|扫描|搜索|搜集|梳理|普查|抓取|爬取|深潜)?'
    r'|全网(?:大规模|深度|全景|全面|广泛|百源)?(?:调研|研究|深潜|深挖|扫描|搜索|搜集|检索|梳理|摸排|普查|盘点)'
    r'|全网深潜|全网深挖|百源级|百网页级'
    r'|(?:搜索?|查|看|爬|抓|扫描|收集|调研|覆盖|遍历)(?:几百|数百|上百|百余|超百|一百多|两三百|二三百|三五百|成百上千)\s*(?:个|篇|页|家)?(?:网页|网站|页面|来源|站点|网址|信源)'
    r'|(?:几百|数百|上百|百余|超百|成百上千)\s*(?:个|篇|页|家)?(?:网页|网站|页面|站点|来源|信源)'
    r'|广撒网(?:式)?(?:调研|研究|搜索|扫描|检索|搜集)?'
    r'|海量(?:网页|网站|网络资料|公开网页|信源|信息源)(?:调研|扫描|搜索|分析|研究)?'
    r'|(?<![A-Za-z0-9_])(?:google\s+deep\s+research(?:\s+(?:style|level|scale|mode))?'
    r'|deep[- ]web\s+(?:research|survey|crawl|sweep|scan|deep[- ]dive)'
    r'|wide[- ]web\s+(?:research|survey|crawl|sweep|scan)'
    r'|massive\s+web\s+(?:research|survey|crawl|sweep|scan)'
    r'|web[- ]scale\s+(?:research|survey|crawl)'
    r'|hundreds\s+of\s+(?:web\s*pages?|websites?|sites?|pages?|web\s+sources?|sources?)'
    r'|broad\s+web\s+(?:sweep|crawl|survey|search))(?![A-Za-z0-9_]))',
    re.I,
)

# Explicit numeric web-page / website target extraction (e.g. "搜200个网页", "100+ websites", "300 webpages")
_ZH_PAGE_COUNT_MAP = {
    '一百': 100, '两百': 200, '二百': 200, '三百': 300, '四百': 400, '五百': 500,
    '几百': 240, '数百': 240, '千': 1000, '一千': 1000, '两千': 2000, '二千': 2000, '三千': 3000,
}
_PAGE_COUNT = r'\d,\d{3}|\d{1,4}|' + '|'.join(_ZH_PAGE_COUNT_MAP)
_WEB_PAGE_TARGET = re.compile(
    r'(?P<leading_bound>不超过|至多|最多|少于|at most|no more than|up to|fewer than|less than|under)?\s*'
    r'(?:(?P<verb>搜索?|查|扫描|爬|抓|遍历|覆盖|调研|看|阅读|读|精读|深读|通读|细读|分析|汇总|收集|搜集|search|read|fetch)\s*)?'
    r'(?P<bound>不超过|至多|最多|少于|至少|不少于|超过|多于|约|大约|上|超|近|at least|over|around|about|up to|at most|no more than|fewer than|less than|under)?[ ]?(?<!\d)'
    rf'(?P<lo>{_PAGE_COUNT})(?:\s*(?:-|~|～|到|至|to)\s*(?P<hi>{_PAGE_COUNT}))?'
    r'(?P<plus>\+|多|余|以上|及以上)?\s*'
    r'(?:个|篇|页|家|座)?\s*'
    r'(?P<unit>网页|网站|页面|站点|网址|页(?!的?(?:论文|报告|文档|书籍|书|PDF))|web\s*pages?|webpages?|websites?|web\s+sites?|web\s+sources?|sites?|pages?)'
    r'(?![A-Za-z0-9_])',
    re.I,
)
_WEB_FETCH_VERB = re.compile(r'(?:精读|深读|细读|通读|阅读|读|fetch|read)\s*$', re.I)

_COMPREHENSIVE_EXEC = re.compile(
    rf'(?:深度(?:全景|全面|系统)?(?:的)?(?:调研|研究|分析|梳理|调查|报告|剖析)'
    rf'|全景(?:式)?(?:调研|研究|梳理|分析|报告|扫描)?'
    rf'|大规模(?:的)?(?:全量|全景|系统|全面)?(?:梳理|调研|研究|综述|扫描|分析|普查)'
    rf'|大规模(?=\s*[，,]?\s*(?:但是?|不过|同时|仅限|只看))'
    rf'|全面(?:深入|系统)(?:的)?[^，。；,;\n]{{1,12}}?(?:调研|研究|分析|综述)'
    rf'|全量(?:梳理|调研|研究|统计|分析|盘点|扫描)'
    rf'|全面(?:深入|系统)?(?:的)?(?:调研|研究|梳理|综述|分析|评估)'
    rf'|系统(?:性)?(?:梳理|调研|综述|研究|分析)'
    rf'|详尽(?:的)?(?:调研|研究|分析|报告|综述)'
    rf'|深入(?:的)?(?:调研|研究|分析|剖析|调查)'
    rf'|长程(?:调研|研究|任务)|长期(?:的)?(?:调研|研究)'
    rf'|\b(?:comprehensive|exhaustive|panoramic|deep[- ]dive|full[- ]scale'
    rf'|in[- ]depth\s+(?:research|survey|review|analysis|study|report)'
    rf'|deep\s+(?:research|survey|analysis|report)'
    rf'|systematic\s+(?:review|survey|literature\s+review)'
    rf'|large[- ]scale\s+(?:survey|review|study|analysis|research)'
    rf'|long[- ](?:running|horizon|term)\s+research'
    rf'|thorough\s+(?:survey|review|analysis|research))\b)',
    re.I,
)

# Standalone qualitative subject-scale patterns (Axis C only!)
_SUBJECT_QUAL_BUSINESS = re.compile(
    rf'(?:大|中大|中等|中小|中|小微|小)型?(?:规模)?(?:的)?(?:{_SUBJECT_NOUNS_BUSINESS})'
    rf'|(?:大规模|中等规模|小规模|规模(?:很|较|超)?[大小])(?:的)?(?:{_SUBJECT_NOUNS_BUSINESS})'
    rf'|\b(?:large|medium|mid[- ]sized|small|smb|sme|micro)[ -](?:scale\s+)?(?:{_SUBJECT_NOUNS_BUSINESS})\b',
    re.I,
)
_SUBJECT_QUAL_INFRA = re.compile(
    rf'(?:中大规模|大规模|超大规模|中等规模|中小规模|小规模|规模(?:很|较|超)?[大小])(?:的)?(?:{_SUBJECT_NOUNS_INFRA})'
    rf'|\b(?:large|medium|small|massive|mega)[- ]scale\s+(?:{_SUBJECT_NOUNS_INFRA})\b',
    re.I,
)
# Generic qualitative scale that is NOT clearly execution-scope and NOT clearly infra
_QUALITATIVE_GENERIC = re.compile(
    r'大规模|中等规模|小规模|规模(?:很|较|超)?[大小]|\b(?:large[- ]scale|large\s+companies)\b',
    re.I,
)

_TARGET = re.compile(
    r'市场规模|市场容量|规模(?:是|有|为)?(?:多少|多大|几何)|规模如何|(?:查明|估算|估计|核实).{0,24}(?<![大小中])规模|market size|how (?:large|big)',
    re.I,
)
_APPROX_SMALL_WORKS = re.compile(
    r'(?:只看|先看|先挑|精选|挑选|看)\s*(?:几|少量|少数|三五|两三)\s*(?:篇|份|个)?(?:代表(?:性)?(?:论文|文献|文章|报告|成果|作品|来源)?|论文|文献|报告|资料|来源)'
    r'|\b(?:a\s+few|a\s+handful\s+of|several|just\s+a\s+few)\s+(?:key\s+|representative\s+|top\s+)?(?:papers?|sources?|articles?|reports?|studies)\b',
    re.I,
)
_WORD_BUDGET = re.compile(
    r'(?:不超过|至多|最多|控制在|约|大约)?\s*(\d{3,5})\s*(?:字|词|words?)\s*(?:以内|以下|左右|max|maximum|or\s+less)?'
    r'|(?:under|at\s+most|max|maximum|within|around|about)\s*(\d{3,5})\s*words?\b',
    re.I,
)
_ACADEMIC_CUES = re.compile(
    r'论文|文献|学术|顶会|期刊|综述|预印本|开源框架|基准|评测|算法|模型架构|推理优化|高校|大学|实验室|研究院|研究所'
    r'|\b(?:papers?|arxiv|publications?|literature|survey|benchmark|citations?|acl|emnlp|naacl|iclr|neurips|icml|sigir|cvpr|osdi|sosp|vldb|sigmod|university|laboratory|research\s+group)\b',
    re.I,
)

_SAMPLE_METRICS = {'样本量', '论文数', '来源数'}
_PREVIEW_LIMIT = 12
_MULTIPLIER = {
    '百': 100, '千': 1000, '万': 10000, '百万': 10**6, '千万': 10**7, '亿': 10**8,
    '万亿': 10**12, 'k': 1000, 'm': 10**6, 'b': 10**9,
}
_DIGIT = {**dict(zip('零一二三四五六七八九', range(10))), '〇': 0, '两': 2}


def detect_query_language(text: str) -> QueryLanguage:
    cjk = len(re.findall(r'[\u3400-\u9fff]', text or ''))
    latin = len(re.findall(r'[A-Za-z]{2,}', text or ''))
    if cjk == 0:
        return 'en'
    if latin == 0:
        return 'zh'
    if cjk >= 4 and latin >= 4:
        return 'mixed'
    return 'zh' if cjk >= latin else 'en'


def detect_is_academic(text: str) -> bool:
    return bool(_ACADEMIC_CUES.search(text or ''))


def _is_negated_in_clause(text: str, start: int) -> bool:
    clause_start = max(text.rfind(sep, 0, start) for sep in ('，', '。', '！', '？', '；', ',', ';', '!', '?', '\n')) + 1
    prefix = text[clause_start:start]
    return bool(_NEGATED.search(prefix))


def _parse_page_number(token: str | None) -> int | None:
    if not token:
        return None
    cleaned = token.strip().replace(',', '')
    if cleaned in _ZH_PAGE_COUNT_MAP:
        return _ZH_PAGE_COUNT_MAP[cleaned]
    if cleaned.isdigit():
        return int(cleaned)
    return None


def _scope_text(query: str, extra: str) -> str:
    # Normalize only the classifier input. Measurements retain original offsets.
    text = (query or '') + ('\n' + extra if extra else '')
    return re.sub(r'\s+', lambda match: '\n' if '\n' in match[0] else ' ', text)


def parse_web_page_targets(query: str, extra: str = '') -> dict[str, Any]:
    """Extract explicit numeric webpage/website discovery or fetch targets (e.g. '搜200个网页', '300 webpages')."""
    text = _scope_text(query, extra)
    clean = re.sub(r'https?://[^\s，。；]+|10\.\d{4,9}/\S+', ' ', text)
    discovered_target: int | None = None
    fetched_target: int | None = None
    discovery_cap = fetch_cap = None
    signals: list[str] = []

    for match in _WEB_PAGE_TARGET.finditer(clean):
        if _is_negated_in_clause(clean, match.start()):
            continue
        unit_text = (match.group('unit') or '').strip().lower()
        # Avoid matching "100 pages of a PDF book" or "10-page report" unless web/site cue or large multi-page search
        if unit_text in {'页', 'page', 'pages'} and not re.search(
            r'网页|网站|站点|网址|\b(?:crawl|search|scrape|sweep|scan|web|internet|online|sites?|urls?|sources?)\b',
            clean[max(0, match.start() - 32):match.end() + 24],
            re.I,
        ):
            continue
        lo = _parse_page_number(match.group('lo'))
        hi = _parse_page_number(match.group('hi'))
        val = hi if hi is not None else lo
        if val is None or val <= 0:
            continue
        raw = match[0].strip()
        prefix = clean[max(0, match.start() - 12):match.start()]
        is_fetch_only = bool(_WEB_FETCH_VERB.search(prefix) or _WEB_FETCH_VERB.fullmatch(match['verb'] or ''))
        bound = (match['bound'] or match['leading_bound'] or '').casefold()
        strict = bound in {'少于', 'under', 'less than', 'fewer than'}
        if strict or bound in {'不超过', '最多', '至多', 'up to', 'at most', 'no more than'}:
            cap = max(1, val - int(strict))
            if is_fetch_only:
                fetch_cap = min(fetch_cap or cap, cap)
            else:
                discovery_cap = min(discovery_cap or cap, cap)
            signals.append(raw)
            continue
        if is_fetch_only:
            fetched_target = max(fetched_target or 0, val)
            signals.append(raw)
        elif val >= 30:
            # Plus suffix ("100+ websites", "200多个网页") signals at least that scale
            adjusted = int(val * 1.15) if match.group('plus') and val >= 100 else val
            discovered_target = max(discovered_target or 0, min(MAX_DISCOVERED_URLS, adjusted))
            signals.append(raw)

    return {
        'discovery_cap': discovery_cap,
        'fetch_cap': fetch_cap,
        'requested_discovered_urls': discovered_target,
        'requested_fetched_pages': fetched_target,
        'signals': list(dict.fromkeys(signals))[:4],
    }


def parse_execution_scope(query: str, extra: str = '') -> dict[str, Any]:
    """Axis A: detect explicit execution scope tier (pilot / comprehensive / deep_web) with negation & subject guards."""
    text = _scope_text(query, extra)
    clean = re.sub(r'https?://[^\s，。；]+|10\.\d{4,9}/\S+', ' ', text)
    pilot_signals: list[str] = []
    comp_signals: list[str] = []
    deep_web_signals: list[str] = []

    for match in _PILOT_EXEC.finditer(clean):
        if _is_negated_in_clause(clean, match.start()):
            continue
        # Guard against "小规模企业" etc. if matched loosely
        after = clean[match.end():match.end() + 12]
        if match[0].strip() in {'小规模', 'small-scale', 'small scale'} and re.match(rf'^\s*(?:的)?(?:{_SUBJECT_NOUNS_ALL})', after, re.I):
            continue
        pilot_signals.append(match[0].strip())

    for match in _DEEP_WEB_EXEC.finditer(clean):
        if _is_negated_in_clause(clean, match.start()):
            continue
        deep_web_signals.append(match[0].strip())

    web_targets = parse_web_page_targets(query, extra)
    web_bounds = {k: v for k, v in web_targets.items() if k != 'signals'}
    req_discovered = web_targets['requested_discovered_urls']
    req_fetched = web_targets['requested_fetched_pages']
    if (req_discovered is not None and req_discovered >= 100) or (req_fetched is not None and req_fetched >= 50):
        deep_web_signals.extend(web_targets['signals'])
    elif (req_discovered is not None and req_discovered >= 60) or (req_fetched is not None and req_fetched >= 30):
        comp_signals.extend(web_targets['signals'])

    for match in _COMPREHENSIVE_EXEC.finditer(clean):
        if _is_negated_in_clause(clean, match.start()):
            continue
        after = clean[match.end():match.end() + 12]
        if match[0].strip() in {'大规模', 'large-scale', 'large scale'} and re.match(rf'^\s*(?:的)?(?:{_SUBJECT_NOUNS_ALL})', after, re.I):
            continue
        comp_signals.append(match[0].strip())

    pilot_signals = list(dict.fromkeys(pilot_signals))
    deep_web_signals = list(dict.fromkeys(deep_web_signals))
    comp_signals = list(dict.fromkeys(comp_signals))

    broad_signals = list(dict.fromkeys([*deep_web_signals, *comp_signals]))
    if pilot_signals and broad_signals:
        return {
            'tier': 'standard',
            'source': 'query_deterministic',
            'confidence': 0.45,
            'signals': tuple((*pilot_signals[:4], *broad_signals[:4])),
            'conflict': True,
            'pilot_signals': pilot_signals,
            'comprehensive_signals': comp_signals,
            'deep_web_signals': deep_web_signals,
            **web_bounds,
        }
    if deep_web_signals:
        return {
            'tier': 'deep_web',
            'source': 'query_deterministic',
            'confidence': 0.94,
            'signals': tuple(broad_signals[:8]),
            'conflict': False,
            'pilot_signals': [],
            'comprehensive_signals': comp_signals,
            'deep_web_signals': deep_web_signals,
            **web_bounds,
        }
    if pilot_signals:
        return {
            'tier': 'pilot',
            'source': 'query_deterministic',
            'confidence': 0.9 if len(pilot_signals) >= 1 else 0.75,
            'signals': tuple(pilot_signals[:8]),
            'conflict': False,
            'pilot_signals': pilot_signals,
            'comprehensive_signals': [],
            'deep_web_signals': [],
            **web_bounds,
        }
    if comp_signals:
        return {
            'tier': 'comprehensive',
            'source': 'query_deterministic',
            'confidence': 0.9,
            'signals': tuple(comp_signals[:8]),
            'conflict': False,
            'pilot_signals': [],
            'comprehensive_signals': comp_signals,
            'deep_web_signals': [],
            **web_bounds,
        }
    return {
        'tier': None,
        'source': 'default',
        'confidence': 0.85,
        'signals': (),
        'conflict': False,
        'pilot_signals': [],
        'comprehensive_signals': [],
        'deep_web_signals': [],
        **web_bounds,
    }


def _number(raw):
    """Return an exact magnitude and its explicit range-sharing multiplier."""
    raw = ''.join(raw.split()).replace(',', '').lower()
    if raw[0].isdigit():
        part = raw.rstrip('百千万亿kmb')
        multiplier = _MULTIPLIER.get(raw[len(part):], 1)
        return Decimal(part) * multiplier, multiplier
    total = group = 0
    digit = None
    for token in raw:
        if token in _DIGIT:
            digit = (digit or 0) * 10 + _DIGIT[token]
        elif token in '十百千':
            group += (digit if digit is not None else 1) * {'十': 10, '百': 100, '千': 1000}[token]
            digit = None
        else:
            part = group + (digit or 0)
            if token == '万':
                total += (part or 1) * 10000
            else:
                total = (total + part or 1) * 10**8
            group, digit = 0, None
    shared = max((v for k, v in _MULTIPLIER.items() if raw.endswith(k)), default=1)
    return Decimal(total + group + (digit or 0)), shared


def _wire(number):
    if number is None:
        return None
    return int(number) if number == int(number) else float(number)


def _unit(label):
    return _UNIT_LABEL.get(label.casefold(), label)


def _measurements(text):
    """Split incompatible range endpoints so both remain visible for correction."""
    for match in _MEASURE.finditer(text):
        if match['left_unit'] and match['unit'] and _unit(match['left_unit']) != _unit(match['unit']):
            left = _MEASURE.fullmatch(text, match.start(), match.end('left_unit'))
            right = _MEASURE.fullmatch(text, match.start('b'), match.end())
            if left and right:
                yield left
                yield right
            continue
        yield match


def _is_grammatical_classifier(match, before: str, after: str, a: Decimal, unit: str) -> bool:
    """Reject Chinese singular grammatical classifiers like '写一份报告', '做一个分析'."""
    if match['b'] or match['cmp'] or match['tail']:
        return False
    if a != 1 or unit not in {'份', '篇', '个', '家', '所'}:
        return False
    if match['after'] and match['after'].casefold() in _LABEL:
        # e.g. "一篇论文" in "只看一篇论文" is still a sample cap if preceded by "只看/最多"
        if re.search(r'(?:只看|先看|仅看|最多|至多|至少|超过)\s*$', before):
            return False
    return bool(_CLASSIFIER_VERB_BEFORE.search(before) or _CLASSIFIER_NOUN_AFTER.match(after))


def _measurement(match, before, after, source):
    if before.endswith(('数', '几', '好几')) and match['a'][0] in '十百千万亿':
        return None
    named = _BEFORE.search(before)
    metric = _LABEL.get((match['after'] or (named[1] if named else '')).casefold())
    unit = match['unit'] or match['left_unit'] or _IMPLIED_UNIT.get(metric)
    if not unit or (not match['unit'] and not match['after'] and re.match(r'[年月日号季%％]|[-./]\d', after)):
        return None
    unit = _unit(unit)
    if unit in _CURRENCIES:
        if metric in _IMPLIED_UNIT:
            metric = None
        metric = metric or '金额'
    elif unit == '个' and metric in _IMPLIED_UNIT:
        unit = _IMPLIED_UNIT[metric]
    else:
        if unit in _UNIT_METRIC and _IMPLIED_UNIT.get(metric) != unit:
            metric = _UNIT_METRIC[unit]
    if not metric:
        return None
    a, magnitude = _number(match['a'])
    if _is_grammatical_classifier(match, before, after, a, unit):
        return None
    cmp_raw = (match['cmp'] or '').strip().casefold()
    tail_raw = re.sub(r'\s+', ' ', (match['tail'] or '').strip().casefold())
    op = _SIGN.get(cmp_raw or tail_raw, 'eq')
    lo, hi = a, a
    if match['b']:
        hi, shared = _number(match['b'])
        if not match['left_unit'] and magnitude == 1 and shared > 1 and a <= hi / shared:
            lo *= shared
    elif op in ('gt', 'ge'):
        hi = None
    elif op in ('lt', 'le'):
        lo = None
    if max(lo or 0, hi or 0) > 2**53 - 1:
        return None
    return {
        'metric': metric, 'unit': unit, 'source': source, 'raw': match[0].strip(),
        'start': match.start() + len(match[0]) - len(match[0].lstrip()),
        'end': match.start() + len(match[0].rstrip()),
        'lower': _wire(lo), 'upper': _wire(hi),
        'lower_inclusive': lo is not None and op != 'gt',
        'upper_inclusive': hi is not None and op != 'lt',
        'approximate': bool(match['approx'] or tail_raw in ('左右', '上下')),
    }


_EN_COUNTS = dict(zip(
    'one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split(),
    range(1, 21),
))
_EN_WORK_COUNT = re.compile(
    rf'\b(?P<bound>only |at most |up to |at least |more than )?(?P<count>{"|".join(_EN_COUNTS)}) '
    r'(?:(?:key|representative|top|research) )?(?:papers?|sources?|articles?|reports?|studies|works?)\b',
    re.I,
)


def parse_sample_constraints(query: str, extra: str = '', values: list[dict] | None = None) -> dict[str, Any]:
    """Axis B: extract bounded paper/source work counts and report word-budget hints."""
    text = _scope_text(query, extra)
    work_range: WorkCountRange | None = None

    # Check explicit numeric work/source limits first from parsed measurements
    sample_rows = [
        row for row in (values or [])
        if row.get('metric') in {'论文数', '来源数'}
        and (row.get('upper') is not None and row['upper'] <= 50 or row.get('lower') is not None and row['lower'] <= 50)
    ]
    # Filter out subject-level thresholds like "发表超过100篇论文的高校" (upper is None and lower > 30)
    for row in sample_rows:
        lo, hi = row.get('lower'), row.get('upper')
        if hi is None and lo is not None and lo > 25:
            continue
        # Only treat as execution sample cap when upper is bounded OR small range/exact count <= 24
        if hi is not None and 1 <= hi <= 30:
            min_w = int(lo) if lo is not None and 1 <= lo <= hi else None
            max_w = int(hi)
            # In "只看5篇" / "5 papers max", exact upper bound caps reading volume
            if re.search(r'(?:只看|先看|仅看|最多|至多|不超过|top|max|at\s+most|up\s+to)', text[:row.get('start', 0) + len(row.get('raw', '')) + 8], re.I) and min_w == max_w:
                min_w = None
            work_range = WorkCountRange(min_works=min_w, max_works=max_w, approximate=bool(row.get('approximate')), raw=row.get('raw', '')[:120])
            break

    if work_range is None:
        for match in _EN_WORK_COUNT.finditer(text):
            bound = (match['bound'] or '').strip().casefold()
            if bound in {'at least', 'more than'} or _is_negated_in_clause(text, match.start()):
                continue
            count = _EN_COUNTS[match['count'].casefold()]
            work_range = WorkCountRange(min_works=None if bound else count, max_works=count, raw=match[0])
            break

    if work_range is None:
        approx_match = _APPROX_SMALL_WORKS.search(text)
        if approx_match and not _is_negated_in_clause(text, approx_match.start()):
            work_range = WorkCountRange(min_works=3, max_works=5, approximate=True, raw=approx_match[0].strip()[:120])

    word_budget_hint: int | None = None
    word_match = _WORD_BUDGET.search(text)
    if word_match and not _is_negated_in_clause(text, word_match.start()):
        raw_num = word_match[1] or word_match[2]
        if raw_num:
            val = int(raw_num)
            if 100 <= val <= 50_000:
                word_budget_hint = val

    return {'target_works': work_range, 'word_budget_hint': word_budget_hint}


def _same_dimension(left, right):
    return left['unit'] == right['unit'] or {left['unit'], right['unit']} <= _CURRENCIES


def _join_bounds(previous, row, raw):
    """Only combine explicit lower/upper conjunctions in the same utterance."""
    if previous['metric'] != row['metric'] or previous['unit'] != row['unit']:
        return None
    low, high = (previous, row) if previous['upper'] is None else (row, previous)
    if low['upper'] is not None or high['lower'] is not None:
        return None
    return {
        **low, 'upper': high['upper'], 'upper_inclusive': high['upper_inclusive'],
        'approximate': low['approximate'] or high['approximate'], 'raw': raw[previous['start']:row['end']],
        'start': previous['start'], 'end': row['end'],
    }


def _conflict(values, text):
    compare = re.search(r'比较|对比|分别|或者|(?:\d|人|元)或|versus|compare|\bvs\b', text, re.I)
    for row in values:
        if row['lower'] is not None and row['upper'] is not None and (
            row['lower'] > row['upper']
            or row['lower'] == row['upper'] and not (row['lower_inclusive'] and row['upper_inclusive'])
        ):
            return True
        if compare or row['approximate'] or row['lower'] is None:
            continue
        for other in values:
            if (row['metric'], row['unit']) != (other['metric'], other['unit']) or other['approximate'] or other['upper'] is None:
                continue
            if row['source'] == other['source'] and row['upper'] is not None and other['lower'] is not None:
                continue
            if row['lower'] > other['upper'] or (
                row['lower'] == other['upper'] and not (row['lower_inclusive'] and other['upper_inclusive'])
            ):
                return True
    return False


def _research_metrics(text, dimensions):
    metrics = []
    if re.search(r'市场规模|市场容量|market size', text, re.I) and '市场规模' not in dimensions:
        metrics.append('市场规模')
    for word, metric in (('员工规模', '员工人数'), ('团队规模', '人数'), ('用户规模', '用户数')):
        if word in text and metric not in dimensions and _TARGET.search(text):
            metrics.append(metric)
    if not metrics and not dimensions and _TARGET.search(text) and not _SUBJECT_QUAL_BUSINESS.search(text):
        metrics.append('规模')
    return metrics


def _detect_subject_qualitative(clean: str, exec_scope: dict[str, Any]) -> tuple[str | None, str | None]:
    """Axis C: distinguish business vs infrastructure qualitative subject scale, honoring negations."""
    for match in _SUBJECT_QUAL_INFRA.finditer(clean):
        if not _is_negated_in_clause(clean, match.start()):
            return 'infrastructure', match[0].strip()
    for match in _SUBJECT_QUAL_BUSINESS.finditer(clean):
        if not _is_negated_in_clause(clean, match.start()):
            return 'business', match[0].strip()
    # Only fall back to generic qualitative scale if it wasn't already classified as execution scope!
    if not exec_scope.get('tier') and not exec_scope.get('conflict'):
        for match in _QUALITATIVE_GENERIC.finditer(clean):
            if _is_negated_in_clause(clean, match.start()):
                continue
            return 'generic', match[0].strip()
    return None, None


def _extract_quantities_and_mask(query: str, extra: str) -> tuple[list[dict], list[dict], str, bool]:
    values: list[dict] = []
    unresolved: list[dict] = []
    masked = list(query)
    opened = False
    for source, raw in (('query', query), ('additional_constraints', extra)):
        clean = re.sub(r'https?://[^\s，。；]+|10\.\d{4,9}/\S+', lambda m: ' ' * len(m[0]), raw)
        ignored = {_LABEL[m[1].casefold()] for m in _IGNORED_METRIC.finditer(clean)}
        if ignored:
            values = [old for old in values if old['metric'] not in ignored]
        last = 0
        for match in _measurements(clean):
            before = clean[last:match.start()]
            row = _measurement(match, before, clean[match.end():], source)
            if row is None:
                continue
            last = match.end()
            if source == 'query':
                masked[match.start():match.end()] = ' ' * len(match[0])
            if _NEGATED.search(before):
                continue
            correction = _CORRECTION.search(before) or re.match(r'\s*为准', clean[match.end():])
            previous = values[-1] if values and values[-1]['source'] == source else None
            conjunction = previous and _CONJUNCTION.fullmatch(before)
            linked = previous and re.fullmatch(_LINK, before.strip(), re.I)
            if row['metric'] in {'人数', '金额'} and not _BEFORE.search(before):
                candidates = set()
                if (conjunction or linked) and _same_dimension(previous, row):
                    candidates = {previous['metric']}
                elif source == 'additional_constraints' or correction or re.fullmatch(r'[\s,，、]*', before):
                    candidates = {old['metric'] for old in values if _same_dimension(old, row)}
                if len(candidates) == 1:
                    row['metric'] = next(iter(candidates))
                elif len(candidates) > 1 and correction:
                    unresolved.append({**row, 'candidate_metrics': sorted(candidates)})
                    continue
            if correction:
                values = [old for old in values if old['metric'] != row['metric']]
                unresolved = [item for item in unresolved if row['metric'] not in item['candidate_metrics']]
            elif linked and previous['unit'] != row['unit']:
                row['mixed_unit_range'] = True
            elif conjunction and (joined := _join_bounds(previous, row, raw)):
                values[-1] = joined
                continue
            values.append(row)
        for marker in _OPEN.finditer(clean):
            opened = True
            dimension = _LABEL.get((marker[1] or marker[2]).casefold())
            if dimension:
                discard = {'员工人数', '人数'} if dimension == '人数' else {dimension}
            else:
                discard = {row['metric'] for row in values} - _SAMPLE_METRICS
            values = [
                row for row in values
                if row['metric'] not in discard or (row['source'] == source and row['start'] >= marker.end())
            ]
    return values, unresolved, ''.join(masked), opened


def build_scope_contract(
    query: str,
    extra: str = '',
    *,
    explicit_tier: Literal['auto', 'pilot', 'standard', 'comprehensive', 'deep_web'] = 'auto',
    explicit_depth: Literal['auto', 'brief', 'standard', 'deep'] = 'auto',
    explicit_output_length: Literal['short', 'medium', 'long'] | None = None,
    explicit_source_cap: int | None = None,
    explicit_work_count: int | None = None,
    explicit_max_variants: int | None = None,
    explicit_max_replans: int | None = None,
    query_type: str = 'exploration',
    organization: dict | None = None,
    modules: list[str] | tuple[str, ...] = (),
    llm_refinement: dict[str, Any] | None = None,
    _values: list[dict] | None = None,
) -> ExecutionScopeContract:
    """Single source of truth for execution scope tier, source caps, rounds, wide-web profile, depth & reading budget."""
    text = _scope_text(query, extra)
    values = _values
    if values is None:
        values, _, _, _ = _extract_quantities_and_mask(query or '', extra or '')
    exec_scope = parse_execution_scope(query or '', extra or '')
    sample = parse_sample_constraints(query or '', extra or '', values)
    target_works: WorkCountRange | None = sample['target_works']
    word_budget_hint: int | None = sample['word_budget_hint']

    llm = llm_refinement or {}
    if target_works is None and (llm.get('target_work_min') or llm.get('target_work_max')):
        lo = llm.get('target_work_min')
        hi = llm.get('target_work_max') or lo
        if lo and hi and lo <= hi:
            target_works = WorkCountRange(min_works=lo, max_works=hi, approximate=True, raw='semantic_parser')
        elif hi:
            target_works = WorkCountRange(min_works=None, max_works=hi, approximate=True, raw='semantic_parser')
    if explicit_work_count is not None:
        target_works = WorkCountRange(min_works=None, max_works=max(1, min(50, int(explicit_work_count))), raw=f'explicit:{explicit_work_count}')

    # Resolve tier with strict priority: explicit UI/API option > explicit depth > query deterministic > sample cap > LLM > default
    signals: list[str] = list(exec_scope['signals'])
    tier: ScopeTier = 'standard'
    tier_source: ScopeTierSource = 'default'
    confidence = float(exec_scope['confidence'])
    scope_conflict = bool(exec_scope['conflict'])

    if explicit_tier != 'auto':
        tier, tier_source, confidence, scope_conflict = explicit_tier, 'explicit_option', 1.0, False
        signals = [f'explicit_tier:{explicit_tier}', *signals]
    elif explicit_depth == 'brief':
        tier, tier_source, confidence, scope_conflict = 'pilot', 'explicit_option', 1.0, False
        signals = ['explicit_depth:brief', *signals]
    elif explicit_depth == 'deep' or 'deep_dive' in (modules or ()):
        if exec_scope['tier'] == 'deep_web' and not scope_conflict:
            tier, tier_source, confidence, scope_conflict = 'deep_web', 'query_deterministic', float(exec_scope['confidence']), False
            signals = ['explicit_depth:deep' if explicit_depth == 'deep' else 'module:deep_dive', *signals]
        else:
            tier, tier_source, confidence, scope_conflict = 'comprehensive', 'explicit_option', 1.0, False
            signals = ['explicit_depth:deep' if explicit_depth == 'deep' else 'module:deep_dive', *signals]
    elif exec_scope['tier'] in ('pilot', 'comprehensive', 'deep_web') and not scope_conflict:
        tier = exec_scope['tier']
        tier_source = 'query_deterministic'
        confidence = float(exec_scope['confidence'])
    elif ((target_works and target_works.raw != 'semantic_parser'
           and target_works.max_works is not None and target_works.max_works <= 5)
          or (explicit_source_cap is not None and explicit_source_cap <= 5)):
        tier, tier_source, confidence = 'pilot', 'query_deterministic', 0.85
        if target_works and target_works.raw:
            signals.append(target_works.raw)
    elif llm.get('scope_tier') in ('pilot', 'standard', 'comprehensive', 'deep_web'):
        tier = llm['scope_tier']
        tier_source = 'query_llm_parser'
        confidence = float(llm.get('confidence', 0.8))
        scope_conflict = False
    elif target_works and target_works.max_works is not None and target_works.max_works <= 5:
        tier, tier_source, confidence = 'pilot', 'query_llm_parser', float(llm.get('confidence', 0.8))
    elif explicit_output_length == 'short' or (word_budget_hint is not None and word_budget_hint <= 1500):
        tier, tier_source, confidence = 'pilot', 'query_deterministic' if word_budget_hint else 'preference', 0.85
        if word_budget_hint:
            signals.append(f'{word_budget_hint}字以内')
    elif explicit_output_length == 'long':
        tier, tier_source, confidence = 'comprehensive', 'preference', 0.85
    elif query_type == 'fact' and not organization:
        tier, tier_source, confidence = 'pilot', 'query_deterministic', 0.85
        signals.append('fact_lookup')

    # If pilot + explicit small work cap coexist, record the work cap in signals for UI transparency
    if target_works and target_works.raw and target_works.raw not in signals:
        signals.append(target_works.raw)

    defaults = SCOPE_TIER_DEFAULTS[tier]

    # Effective depth & output_length respect explicit user settings
    effective_depth: Literal['brief', 'standard', 'deep'] = (
        explicit_depth if explicit_depth != 'auto' else defaults['effective_depth']
    )
    effective_output_length: Literal['short', 'medium', 'long'] = (
        explicit_output_length if explicit_output_length in ('short', 'medium', 'long') else defaults['effective_output_length']
    )

    # Discovery and reading are separate targets. A discovery request alone
    # keeps the existing 120-page reading ceiling.
    target_discovered_urls = int(defaults['target_discovered_urls'])
    target_fetched_pages = int(defaults['target_fetched_pages'])
    crawl_waves = int(defaults['crawl_waves'])
    queries_per_wave = int(defaults['queries_per_wave'])
    max_per_domain = int(defaults['max_per_domain'])
    fetch_concurrency = int(defaults['fetch_concurrency'])
    initial_search_limit = int(defaults['initial_search_limit'])
    reading_budget_bytes = int(defaults['reading_budget_bytes'])

    req_discovered = exec_scope.get('requested_discovered_urls')
    req_fetched = exec_scope.get('requested_fetched_pages')
    if tier in ('comprehensive', 'deep_web') and isinstance(req_discovered, int):
        target_discovered_urls = max(target_discovered_urls, min(MAX_DISCOVERED_URLS, req_discovered))
        if target_discovered_urls >= 300:
            target_fetched_pages = min(120, max(target_fetched_pages, int(round(target_discovered_urls * 0.32))))
            queries_per_wave = min(16, max(queries_per_wave, 15))
            initial_search_limit = min(16, max(initial_search_limit, queries_per_wave))
            crawl_waves = min(5, max(crawl_waves, 5 if target_discovered_urls >= 350 else 4))
            reading_budget_bytes = min(280_000, max(reading_budget_bytes, 250_000))
    if tier in ('comprehensive', 'deep_web') and isinstance(req_fetched, int):
        target_fetched_pages = max(target_fetched_pages, min(MAX_FETCHED_PAGES, req_fetched))
        target_discovered_urls = max(target_discovered_urls, target_fetched_pages * 3)

    # Bound max_sources by tier, target_works, llm hint, and explicit cap
    max_sources = max(int(defaults['max_sources']), target_fetched_pages) if tier == 'deep_web' else int(defaults['max_sources'])
    if target_works and target_works.max_works is not None:
        # Honor "3-5篇" strictly without inflating a pilot request to 12 sources
        if tier == 'pilot':
            max_sources = max(1, min(max_sources, target_works.max_works))
            target_fetched_pages = min(target_fetched_pages, max_sources)
        elif tier != 'deep_web':
            max_sources = max(1, min(max_sources, max(target_works.max_works, 6)))
    if llm.get('target_source_cap') is not None and explicit_source_cap is None:
        max_sources = max(1, min(max_sources, int(llm['target_source_cap'])))
    if explicit_source_cap is not None:
        max_sources = max(1, min(MAX_FETCHED_PAGES, int(explicit_source_cap)))
        if tier == 'pilot' or max_sources < target_fetched_pages:
            target_fetched_pages = max(1, min(target_fetched_pages, max_sources))
        elif tier in ('comprehensive', 'deep_web') and max_sources > target_fetched_pages:
            target_fetched_pages = max_sources
            target_discovered_urls = max(target_discovered_urls, target_fetched_pages * 3)

    # Large public reading runs lose candidates to dead URLs, paywalls,
    # near-duplicates and off-topic results. Keep the original request caps.
    if exec_scope['fetch_cap'] is not None:
        target_fetched_pages = min(target_fetched_pages, exec_scope['fetch_cap'])
        max_sources = min(max_sources, target_fetched_pages)
    if tier == 'deep_web' and target_fetched_pages >= 100:
        multiplier = 8
        if target_fetched_pages > 120:
            multiplier = 10
            crawl_waves = 6
            fetch_concurrency = 28
            queries_per_wave = 16
            reading_budget_bytes = max(reading_budget_bytes, target_fetched_pages * 1800)
        target_discovered_urls = min(MAX_DISCOVERED_URLS, max(target_discovered_urls, multiplier * target_fetched_pages))
        # Reserve room for independent sites even when one archive responds first.
        max_per_domain = max(10, target_fetched_pages // 15)
    if exec_scope['discovery_cap'] is not None:
        target_discovered_urls = min(target_discovered_urls, exec_scope['discovery_cap'])
        target_fetched_pages = min(target_fetched_pages, target_discovered_urls)
        max_sources = min(max_sources, target_fetched_pages)

    max_query_variants = int(defaults['max_query_variants'])
    if explicit_max_variants is not None:
        max_query_variants = max(1, min(MAX_QUERY_VARIANTS, int(explicit_max_variants)))

    max_replans_cap = int(defaults['max_replans_cap'])
    if explicit_max_replans is not None:
        max_replans_cap = max(0, min(6, int(explicit_max_replans)))

    max_perspectives = 0 if query_type == 'fact' and tier == 'pilot' else int(defaults['max_perspectives'])
    followup_limit = 0 if query_type == 'fact' and tier == 'pilot' else int(defaults['followup_limit'])

    english_academic_query = None
    if isinstance(llm.get('english_academic_query'), str) and llm['english_academic_query'].strip():
        english_academic_query = llm['english_academic_query'].strip()[:300]

    return ExecutionScopeContract(
        tier=tier,
        tier_source=tier_source,
        tier_confidence=round(confidence, 3),
        tier_signals=tuple(dict.fromkeys(s for s in signals if s))[:8],
        effective_depth=effective_depth,
        effective_output_length=effective_output_length,
        max_sources=max_sources,
        target_works=target_works,
        initial_search_limit=initial_search_limit,
        max_query_variants=max_query_variants,
        search_top_k=int(defaults['search_top_k']),
        max_discovery_depth=int(defaults['max_discovery_depth']),
        target_plan_nodes=tuple(defaults['target_plan_nodes']),
        max_replans_cap=max_replans_cap,
        recommended_autonomy='single_pass' if max_replans_cap == 0 else defaults['recommended_autonomy'],
        max_perspectives=max_perspectives,
        followup_limit=followup_limit,
        reading_budget_bytes=reading_budget_bytes,
        target_discovered_urls=target_discovered_urls,
        target_fetched_pages=target_fetched_pages,
        crawl_waves=crawl_waves,
        queries_per_wave=queries_per_wave,
        max_per_domain=max_per_domain,
        fetch_concurrency=fetch_concurrency,
        word_budget_hint=word_budget_hint,
        query_language=detect_query_language(query or ''),
        is_academic=detect_is_academic(text),
        english_academic_query=english_academic_query,
        scope_conflict=scope_conflict,
    )


def resolve_scope_contract(payload: dict[str, Any]) -> ExecutionScopeContract:
    """Convenience single-source resolver for request payloads (used by research_limits, planning_control, etc.)."""
    options = payload.get('query_options') or {}
    organization = payload.get('organization_research') or {}
    modules = organization.get('modules') or options.get('modules') or ()
    query = str(payload.get('query') or '')
    extra = str(options.get('additional_constraints') or '')
    explicit_fields = payload.get('delivery_explicit_fields')
    raw_length = payload.get('output_length')
    explicit_length = None
    if raw_length in ('short', 'medium', 'long'):
        if explicit_fields is not None:
            if 'output_length' in explicit_fields:
                explicit_length = raw_length
        elif raw_length != 'medium':
            explicit_length = raw_length
    explicit_variants = options.get('max_query_variants')
    if explicit_variants == 2:
        explicit_variants = None
    planning_policy = payload.get('planning_policy') or {}
    explicit_replans = planning_policy.get('max_replans')
    return build_scope_contract(
        query,
        extra,
        explicit_tier=options.get('scope_tier') or 'auto',
        explicit_depth=options.get('depth') or 'auto',
        explicit_output_length=explicit_length,
        explicit_source_cap=options.get('target_source_cap'),
        explicit_work_count=options.get('target_work_count'),
        explicit_max_variants=explicit_variants,
        explicit_max_replans=explicit_replans,
        query_type=options.get('query_type') or 'exploration',
        organization=organization or None,
        modules=modules,
    )


def scope_scale_mirror(contract: ExecutionScopeContract) -> dict[str, Any]:
    """Forward-compatible projection fields mirrored on slots.scale (aligned with card-deck-ui)."""
    return {
        'scope_tier': contract.tier,
        'target_source_cap': contract.max_sources,
        'recommended_rounds': contract.max_replans_cap + 1,
        'inferred_signals': list(contract.tier_signals),
        'confidence': contract.tier_confidence,
        'target_discovered_urls': contract.target_discovered_urls,
        'target_fetched_pages': contract.target_fetched_pages,
        'crawl_waves': contract.crawl_waves,
        'queries_per_wave': contract.queries_per_wave,
        'max_per_domain': contract.max_per_domain,
        'fetch_concurrency': contract.fetch_concurrency,
    }


def interpret_scale(
    query: str,
    extra: str = '',
    *,
    scope_contract: ExecutionScopeContract | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Return a backward-compatible preview scale contract and masked text for date parsing."""
    values, unresolved, time_query, opened = _extract_quantities_and_mask(query or '', extra or '')
    text = (query or '') + '\n' + (extra or '')
    clean = re.sub(r'https?://[^\s，。；]+|10\.\d{4,9}/\S+', lambda m: ' ' * len(m[0]), text)
    exec_scope = parse_execution_scope(query or '', extra or '')
    sample = parse_sample_constraints(query or '', extra or '', values)
    contract = scope_contract or build_scope_contract(query or '', extra or '', _values=values)

    ambiguous = {metric for row in unresolved for metric in row['candidate_metrics']}
    if ambiguous:
        values = [row for row in values if row['metric'] not in ambiguous]
    dimensions = {row['metric'] for row in values} - _SAMPLE_METRICS
    goals = _research_metrics(text, dimensions)
    deferred = _DEFER.search(text) or (extra or '').strip() in {'不限', '暂不限定', '跳过'}
    subject_domain, subject_phrase = _detect_subject_qualitative(clean, exec_scope)

    blocking = False
    kind = 'subject_scale'
    if any(row.get('mixed_unit_range') for row in values):
        status, message, blocking = 'conflict', '同一区间用了不同单位，请统一两端的单位或币种，系统不自行换算。', True
    elif _conflict(values, text):
        status, message, blocking = 'conflict', '同一指标的上下限没有交集，请更正数值，或用“改为…”明确新口径。', True
    elif exec_scope['conflict'] and contract.tier_source != 'explicit_option':
        status = 'needs_definition'
        kind = 'execution_scope'
        message = '问题中同时出现轻量/小范围与深度/全量表达，当前暂按标准范围处理，可在上方一键切换研究规模。'
    elif deferred and (ambiguous or (subject_domain is not None and not dimensions)):
        status, message = 'open', '未定义的规模指标不设门槛。沿用资料披露的定义，标注口径差异。'
    elif ambiguous:
        status = 'needs_definition'
        message = f"“{unresolved[0]['raw']}”要调整的是{'还是'.join(sorted(ambiguous))}？若直接研究，这些指标暂不设门槛。"
    elif opened and not dimensions:
        status, message = 'open', '不按规模设置筛选门槛。'
    elif subject_domain == 'infrastructure' and not dimensions:
        status = 'open'
        message = f'“{subject_phrase}”将按来源披露的算力/节点/参数口径研究并标注差异，不设默认门槛。'
    elif subject_domain in {'business', 'generic'} and not dimensions:
        status = 'needs_definition'
        message = (
            f'“{subject_phrase}”若需限定筛选门槛，可补充人数或营收范围；若直接研究，将按来源披露口径并标注差异。'
            if subject_domain == 'business'
            else f'“{subject_phrase}”未指定数值口径；若直接研究，将按来源披露口径保留差异。'
        )
    elif goals:
        status, message = 'research', '核对对象、地区、年份、指标、单位和来源，证据不足时保留缺口。'
    elif values and (dimensions or contract.tier != 'deep_web'):
        status = 'specified'
        kind = 'sample_cap' if not dimensions and sample['target_works'] else 'subject_scale'
        if kind == 'sample_cap':
            tier_label = {
                'pilot': '小范围摸底',
                'standard': '标准研究',
                'comprehensive': '深度全景',
                'deep_web': '全网深潜（百源级）',
            }[contract.tier]
            message = f'已识别为{tier_label}（最多读取 {contract.max_sources} 个来源，建议 {contract.max_replans_cap + 1} 轮），按限定篇幅与样本上限执行。'
        else:
            message = '按用户给定的口径核对来源、单位和统计期。约数保留不确定性，筛选条件和样本目标需由资料核实。'
    elif contract.tier != 'standard' or sample['target_works'] or sample['word_budget_hint']:
        status = 'specified'
        kind = 'execution_scope'
        tier_label = {
            'pilot': '小范围摸底',
            'standard': '标准研究',
            'comprehensive': '深度全景',
            'deep_web': '全网深潜（百源级）',
        }[contract.tier]
        if contract.tier == 'deep_web':
            message = (
                f'已按“{tier_label}”展开研究范围：目标发现约 {contract.target_discovered_urls} 个网页、'
                f'精读 {contract.target_fetched_pages} 篇、{contract.crawl_waves} 轮并发扫源'
                f'（每轮 {contract.queries_per_wave} 组正交检索）。'
            )
        else:
            parts = [f'已按“{tier_label}”收敛研究范围：最多读取 {contract.max_sources} 个来源']
            if contract.tier == 'comprehensive':
                parts.append(f'宽网发现目标 {contract.target_discovered_urls} 网页 / 精读 {contract.target_fetched_pages} 篇')
            if contract.target_works:
                tw = contract.target_works
                bound_str = (
                    f'{tw.min_works}-{tw.max_works}' if tw.min_works and tw.max_works and tw.min_works != tw.max_works
                    else f'≤{tw.max_works}' if tw.max_works else f'≥{tw.min_works}'
                )
                parts.append(f'目标重点文献 {bound_str} 篇')
            parts.append('单轮直出' if contract.max_replans_cap == 0 else f'最多补证 {contract.max_replans_cap} 轮')
            message = '，'.join(parts) + '。'
    else:
        return None, time_query

    if goals:
        message = '、'.join(goals) + '是待查结果。' + message
    omitted = max(0, len(values) - _PREVIEW_LIMIT)
    if omitted:
        message += f'预览另有 {omitted} 条未展开，研究以完整原文为准。'

    payload = {
        'status': status,
        'kind': kind,
        'blocking': blocking,
        'subject_domain': subject_domain,
        'quantities': values[:_PREVIEW_LIMIT],
        'message': message,
        'omitted_count': omitted,
        'research_metrics': goals,
        'unresolved': unresolved[:_PREVIEW_LIMIT],
        **scope_scale_mirror(contract),
    }
    return payload, time_query


def scale_search_terms(scale: dict[str, Any] | None) -> list[str]:
    """Public query literals only. Never surface supplemental text or synthetic noise prefixes."""
    if not scale or scale.get('status') not in {'specified', 'research'}:
        return []
    terms: list[str] = []
    for row in scale.get('quantities') or ():
        if row.get('source') != 'query' or row.get('metric') in _SAMPLE_METRICS:
            continue
        raw = str(row.get('raw') or '').strip()
        if not raw:
            continue
        match = _MEASURE.fullmatch(raw)
        if match:
            # Avoid injecting synthetic "人数500人以上"; keep natural surface phrasing
            terms.append(raw)
        elif row.get('lower') is not None and row.get('upper') is not None:
            terms.append(f"{row['lower']}-{row['upper']}{row['unit']}")
    return list(dict.fromkeys(terms))[:2]
