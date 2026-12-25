"""Conservative, literal target extraction and investigation-kind classification."""
from __future__ import annotations

import re
from typing import Literal

InvestigationSubtype = Literal['academic_organization', 'company_profile', 'industry_survey', 'general_research']

_ACADEMIC_ORG = re.compile(
    r'大学|学院|实验室|研究院|研究所|科学院|\buniversity\b|\blaborator(?:y|ies)\b|\binstitute\b',
    re.I,
)
_GENERIC_COMPANY_PHRASE = re.compile(
    r'(?:国内|国外|全球|头部|主流|领先|知名|中小|小微|大型|中型|小型|科技|互联网|大模型|AI|人工智能|创业|上市|初创|各|多|某|哪些|这些|那些|\d+人以上|\d+人以下)'
    r'[\u3400-\u9fffA-Za-z0-9]{0,8}?(?:公司|企业|厂商)',
    re.I,
)
_SPECIFIC_COMPANY = re.compile(
    r'(?:[\u3400-\u9fff]{2,10}(?:科技|智能|网络|技术|软件|汽车|生物|医药|半导体|芯片|电子|数据)?(?:有限)?公司'
    r'|(?<![A-Za-z0-9_])(?:OpenAI|Anthropic|DeepMind|Google\s+DeepMind|NVIDIA|Microsoft(?:\s+Research)?|Meta(?:\s+AI)?|Apple|Amazon|AWS|Google|IBM|Intel|AMD|TSMC|ByteDance|Alibaba|Tencent|Baidu|Huawei|Zhipu|Moonshot|MiniMax|DeepSeek|Mistral|Cohere|xAI|Perplexity|Databricks|Snowflake)(?![A-Za-z0-9_]))',
    re.I,
)
_ORGANIZATION = re.compile(
    r'大学|学院|实验室|研究院|研究所|科学院|\buniversity\b|\blaborator(?:y|ies)\b|\binstitute\b',
    re.I,
)
_AFFILIATION = re.compile(
    r'(?:^|(?<=[，,。；;\n]))\s*(?:我(?:们)?(?:是|在|来自|就读于|就职于|任职于|毕业于)|本人(?:是|在|来自|就读于|就职于)|作为)'
    r'[^，,。；;\n]{1,30}?(?:大学|学院|实验室|研究院|研究所|公司)'
    r'(?:的?(?:学生|本科生|研究生|博士生|教师|老师|教授|员工|研究员|校友|读研|读博|就读|工作|任教))?'
    r'(?=\s*(?:[，,。；;\n]|$|想了解|请调研|帮我调研))'
)
# Repeatedly strip polite, scope, and research-verb preambles before matching a leading subject
_REQUEST_PREFIX = re.compile(
    r'^(?:'
    r'请\s*|帮我(?:们)?\s*|我(?:们)?(?:想|要|希望)\s*|想\s*'
    r'|先\s*|再\s*|顺便\s*|主要\s*|重点\s*'
    r'|(?:小范围|小规模|大规模|中等规模|全量|全景|深度|深入|详细|全面|系统(?:性)?|初步|快速|简单|简要|轻度|轻量(?:级)?)(?:地|的)?\s*'
    r'|(?:摸底|调研|研究|调查|了解|梳理|分析|对比|比较|考察|查找|评估|盘点|综述|看看|查看)(?:一下|下)?\s*'
    r'|(?:关于|针对|围绕|对)\s*'
    r')+',
    re.I,
)
# Strict boundary prevents capturing verbs/scope words inside a Chinese university name
_FORBIDDEN_IN_UNI_NAME = re.compile(
    r'^(?:我|我们|本人|作为|请|所有|各地|全国|国内|国外|全球|哪些|这些|那些|多所|一所|某|重点|一流|知名|顶尖|排名|不要|排除|除了|非|其他|先|再|帮)'
    r'|的|调研|摸底|比较|对比|分析|研究|梳理|了解|考察|查看|小规模|大规模|小范围|深度|全面|全景|初步|快速|一下|[零一二三四五六七八九十]所'
)
_UNI_LEADING = re.compile(r'([\u3400-\u9fff]{2,10}?大学)')
_CN_INSTITUTION = re.compile(
    r'(?<![\u3400-\u9fff])(?P<name>[\u3400-\u9fff]{2,10}?(?:大学|学院|研究院|研究所|实验室|科学院))'
)
_EN_UNIVERSITY = re.compile(
    r'(?<![A-Za-z0-9_])(?P<name>(?:(?:University|Institute)\s+of\s+[A-Z][A-Za-z&.\-]+(?:\s+[A-Z][A-Za-z&.\-]+){0,3}'
    r'|[A-Z][A-Za-z&.\-]+(?:\s+[A-Z][A-Za-z&.\-]+){0,3}\s+(?:University|Institute\s+of\s+Technology|Lab(?:oratory)?|College)'
    r'|MIT|CMU|Stanford|Harvard|Oxford|Cambridge|Berkeley|Caltech|ETH\s+Zurich|EPFL|Tsinghua|PKU))(?![A-Za-z0-9_])'
)
_EN_LAB_OR_COMPANY = re.compile(
    r'(?<![A-Za-z0-9_])(?P<name>OpenAI|Anthropic|Google\s+DeepMind|DeepMind|Microsoft\s+Research|Meta\s+AI|NVIDIA|Hugging\s+Face|DeepSeek|Mistral|Cohere|xAI|ByteDance|Alibaba|Tencent|Baidu|Huawei)(?![A-Za-z0-9_])'
)

# Boundary tokens that cannot precede a Chinese institution name as part of the name itself
_CN_BOUNDARY_PREFIX = re.compile(
    r'(?:^|[\s，,。；;！？?!（(「《“"\'：:]|(?:帮我|请|先|再|不要|排除|除了|对比|比较|调研|研究|摸底|梳理|分析|了解|考察|针对|关于|围绕|一下|小范围|小规模|大规模|深度|全面|全景|初步|快速|和|与|及|、|跟))'
    r'(?P<name>[\u3400-\u9fff]{2,10}?(?:大学|学院|研究院|研究所|实验室|科学院))'
)
_GENERIC_INST_STOP = {
    '高校大学', '知名大学', '重点大学', '一流大学', '顶尖大学', '国外大学', '国内大学', '中国大学', '美国大学',
    '多所大学', '一所大学', '研究学院', '人工智能学院', '计算机学院', '科研院所', '研究机构', '学术机构',
    '开源实验室', '重点实验室', '国家实验室', '高校实验室', 'AI实验室', '人工智能实验室',
}


def mask_affiliations(query: str) -> str:
    """Preserve offsets into the user's original text for literal mention spans."""
    return _AFFILIATION.sub(lambda match: ' ' * len(match[0]), query)


def _strip_leading_request(text: str) -> str:
    cleaned = text.strip(' \t\r\n，,。；;！？?')
    prev = None
    while cleaned != prev:
        prev = cleaned
        cleaned = _REQUEST_PREFIX.sub('', cleaned, count=1).lstrip(' \t\r\n，,。；;')
    return cleaned


def _clean_cn_name(raw: str) -> str | None:
    name = raw.strip()
    # Strip residual leading connectors or verbs if regex attached them
    name = _REQUEST_PREFIX.sub('', name)
    name = re.sub(r'^(?:在|于|从|把|将|对|向|为|和|与|及|跟|由|某|各|一所|多所)', '', name)
    if len(name) < 3 or name in _GENERIC_INST_STOP or _FORBIDDEN_IN_UNI_NAME.search(name):
        return None
    if name.endswith(('大学', '学院', '研究院', '研究所', '实验室', '科学院')):
        return name
    return None


def extract_query_entities(masked: str) -> list[dict]:
    """Extract literal institution & major research-org hints anywhere in query (verified_identity=False)."""
    if not masked or not masked.strip():
        return []
    clean = re.sub(r'https?://\S+|10\.\d{4,9}/\S+', lambda m: ' ' * len(m[0]), masked)
    found: list[dict] = []
    seen: set[str] = set()

    def add(name: str, org_type: str, start: int):
        key = name.casefold()
        if key in seen:
            return
        seen.add(key)
        found.append({'name': name, 'type': org_type, 'origin': 'query', 'start': start, 'verified_identity': False})

    # 1. Chinese universities / institutes / labs (works both leading and mid-sentence)
    for match in _CN_BOUNDARY_PREFIX.finditer(clean):
        name = _clean_cn_name(match.group('name'))
        if not name:
            continue
        org_type = (
            'university' if name.endswith(('大学', '学院'))
            else 'laboratory' if name.endswith('实验室')
            else 'institute'
        )
        add(name, org_type, match.start('name'))

    # 2. English universities / research institutes
    for match in _EN_UNIVERSITY.finditer(clean):
        name = match.group('name').strip()
        add(name, 'university', match.start('name'))

    # 3. Prominent AI/tech research companies & labs
    for match in _EN_LAB_OR_COMPANY.finditer(clean):
        name = match.group('name').strip()
        org_type = 'laboratory' if any(tok in name for tok in ('DeepMind', 'Research', 'AI')) else 'company'
        add(name, org_type, match.start('name'))

    found.sort(key=lambda item: item['start'])
    return [{k: v for k, v in item.items() if k != 'start'} for item in found[:8]]


def university_subject(masked: str) -> tuple[list[str], str]:
    """Extract named university/academic subjects without swallowing leading verbs or scale modifiers."""
    if not masked or not masked.strip():
        return [], ''
    # Try clause by clause (handles preambles like "不要用小规模数据，请深度调研北京大学大模型推理")
    clauses = [c.strip() for c in re.split(r'[，,。；;！？?\n]', masked) if c.strip()]
    for clause in clauses:
        text = _strip_leading_request(clause)
        names: list[str] = []
        cursor = text
        while len(names) < 8:
            match = _UNI_LEADING.match(cursor)
            if not match:
                break
            cleaned = _clean_cn_name(match.group(1))
            if not cleaned:
                names = []
                break
            names.append(cleaned)
            cursor = cursor[match.end():].lstrip()
            if not cursor.startswith(('和', '与', '、', '及')) or not _UNI_LEADING.match(cursor[1:].lstrip()):
                break
            cursor = cursor[1:].lstrip()
        if not names:
            continue
        if cursor and not cursor.startswith(('的', '在', '关于', '近', '有', '是', '，', ',', '。', '；', ';')):
            # Allow direct topic right after university name (e.g. "北京大学大模型推理")
            if not re.match(r'^[\u3400-\u9fffA-Za-z0-9]', cursor):
                continue
        topic = re.split(r'[，,。；;！？?\n]', cursor, maxsplit=1)[0]
        topic = re.sub(r'^(?:的|在|关于)', '', topic).strip()
        topic = re.sub(r'(?:方面|领域)?的?(?:研究|调研|研究进展|研究现状)$', '', topic).strip()
        if topic.startswith(('是', '有')) or len(topic) > 160 or '://' in topic:
            topic = ''
        return list(dict.fromkeys(names)), topic

    # Fallback: extract English universities (e.g. "对比MIT和Stanford在AI安全方面的最新论文")
    en_unis = [item['name'] for item in extract_query_entities(masked) if item['type'] == 'university']
    if en_unis:
        topic = ''
        topic_match = re.search(r'(?:在|关于|\bon\b|\bin\b|\babout\b)\s*([^，,。；;！？?\n]{2,120})', masked, re.I)
        if topic_match:
            topic = re.sub(r'(?:方面|领域)?的?(?:最新)?(?:论文|研究|调研|进展)$', '', topic_match[1]).strip()
            if len(topic) > 160 or '://' in topic:
                topic = ''
        return list(dict.fromkeys(en_unis))[:8], topic
    return [], ''


def organization_question(query: str) -> bool:
    """True only for academic/institutional profiling, NOT generic industry phrases like '头部大模型公司'."""
    masked = mask_affiliations(query or '')
    if _ACADEMIC_ORG.search(masked):
        return True
    # Strip generic company descriptions before checking for specific named company
    stripped = _GENERIC_COMPANY_PHRASE.sub(' ', masked)
    if _SPECIFIC_COMPANY.search(stripped):
        # Only treat named company as academic organization_question if explicitly asked for papers/labs/teams
        if re.search(r'论文|发表|学术|实验室|研究团队|科研|publications?|papers?|research\s+(?:lab|team)', masked, re.I):
            return True
    return False


def classify_investigation(
    query: str,
    *,
    organization: dict | None = None,
    entities: list[dict] | tuple[dict, ...] = (),
    purpose: str | None = None,
) -> tuple[Literal['organization_and_work', 'question_and_evidence'], InvestigationSubtype]:
    """Distinguish academic organization profiling from commercial/industry or general research."""
    if organization:
        return 'organization_and_work', 'academic_organization'
    masked = mask_affiliations(query or '')
    academic_entities = [e for e in entities if e.get('type') in {'university', 'laboratory', 'institute'}]
    company_entities = [e for e in entities if e.get('type') == 'company']
    if academic_entities or organization_question(query):
        return 'organization_and_work', 'academic_organization'
    if purpose in {'research_development', 'cooperation_discovery'} and entities:
        return 'organization_and_work', 'company_profile' if company_entities else 'academic_organization'
    if company_entities:
        return 'question_and_evidence', 'company_profile'
    if _GENERIC_COMPANY_PHRASE.search(masked) or re.search(r'行业|市场|格局|竞品|对比|market|landscape|comparison', masked, re.I):
        return 'question_and_evidence', 'industry_survey'
    return 'question_and_evidence', 'general_research'
