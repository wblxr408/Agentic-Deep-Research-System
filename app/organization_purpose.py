"""Research questions and bounded report assembly, independent of preference weights."""
from __future__ import annotations

import json
import re
from html import escape
from typing import Annotated, Literal

from pydantic import Field
from app.research_scope import ScopeRecord

ResearchPurpose = Literal['research_development', 'cooperation_discovery', 'comprehensive']
ResearchModule = Literal['landscape', 'evolution', 'relationships', 'deep_dive', 'validation', 'actions']
POLICY_VERSION = 'adrs-analysis-modules-v1'
LEGACY_REPORT_MATERIAL_POLICY = 'adrs-owned-chapter-input-v1'
REPORT_MATERIAL_POLICY = 'adrs-owned-chapter-input-v2-conclusion-ownership'
REPORT_MATERIAL_POLICIES = {LEGACY_REPORT_MATERIAL_POLICY, REPORT_MATERIAL_POLICY}
REPORT_ASSEMBLY_POLICY = 'adrs-batched-report-assembly-v1'
EDITORIAL_PARTITION_POLICY = 'adrs-editorial-paragraph-packets-v1'
LEGACY_READER_IMPACT_POLICY = 'adrs-inline-reader-impact-v1'
READER_IMPACT_POLICY = 'adrs-inline-reader-impact-v2-model-consequence'
READER_IMPACT_POLICIES = {LEGACY_READER_IMPACT_POLICY, READER_IMPACT_POLICY}
RESEARCH_REVIEW_POLICY = 'adrs-research-readiness-v1'
MAX_ASSEMBLED_PARAGRAPHS = 2048
REPORT_WRITING_GUIDANCE = '''
面向报告读者的写作要求：
用自然、连贯的研究报告语言直接陈述发现、解释和建议，技术术语按读者理解需要说明。
开头直接给出有依据的核心判断。范围与资料方法集中放在附录一处，仅当范围改变核心判断时在开头简要说明；具体实验数字注明论文或作者的报告及适用条件。
在结论处交代真正影响判断的材料限制，不反复写“不能保证”“不代表”“未经独立验证”等免责句。
段落kind仅用于内部记录，不在文字中写“来源摘述”“待审核”“待复核”“证据缺口”等工作流标签。
不写产物/数据/规则版本、冻结配置、任务ID、预算、审批、工具权限、内部错误码或模型置信度。
方法说明以实际研究成果名称、选择依据和研究范围为主；采集文档版本、落地页、归档、抽取采纳等流水账保留在研究记录。统计尚未建立时不在正文列零条采纳／零个家族，也不据此推断研究对象没有成果。
区别来源已取得的覆盖级别与本次进入上下文的选段；没有读到的论文不等于不存在。样本篇数仅使用程序给出的统计占位符，机制比较优先直写成果名称。
用来源归因和有根据的分析表达事实与判断；缺少支持时缩小结论范围或说明尚需哪些研究材料，不编造确定结论。
只围绕研究问题提出下一步行动，不插入“不会擅自联系”等系统行为说明；不为凑齐模板填空表和未知字段。
'''
PURPOSES = {'research_development': '布局与演进', 'cooperation_discovery': '合作发现', 'comprehensive': '综合研究'}
MODULES = {
    'landscape': ('研究全景', '解释主要研究方向、各自瓶颈与代表成果，给出与读者问题有关的布局判断。'),
    'evolution': ('研究演进', '区分观测变化与覆盖变化；只有一个年度样本时不能确立多年趋势。'),
    'relationships': ('关系分析', '定位具体研究者、团队和公开资源入口，区分共著线索与已证实的项目或合作关系。'),
    'deep_dive': ('成果深读', '仅解释实际取得的原文，无法核清的方法、条件和图表保留缺口。'),
    'validation': ('交叉验证', '解释会改变研究判断的证据冲突、实验可比性和适用条件；范围说明集中一次。'),
    'actions': ('后续行动', '提出有团队、资源、首项产出和评价方法的条件性研究课题；未知用户条件用于划分可行路径。'),
}
DEFAULTS = {
    'research_development': ('landscape', 'evolution', 'validation'),
    'cooperation_discovery': ('landscape', 'relationships', 'validation', 'actions'),
    'comprehensive': tuple(MODULES),
}


def resolve_modules(purpose: ResearchPurpose, modules: tuple[ResearchModule, ...] | None, *, deep=False) -> tuple[ResearchModule, ...]:
    selected = DEFAULTS[purpose] if modules is None else modules
    if deep and modules is None and 'deep_dive' not in selected:
        selected = (*selected, 'deep_dive')
    if not selected or len(selected) > len(MODULES) or len(set(selected)) != len(selected):
        raise ValueError('select one to six distinct research modules')
    return selected


def analysis_catalogue() -> dict:
    return {'rule_version': POLICY_VERSION,
        'purposes': [{'id': key, 'label': label, 'default_modules': DEFAULTS[key]} for key, label in PURPOSES.items()],
        'modules': [{'id': key, 'label': value[0], 'question': value[1]} for key, value in MODULES.items()],
        'capability_note': '模块控制本次问题与叙述章节；完整样本、分类、关系、深读、趋势和行动契约仍按后续任务实现。'}


def analysis_snapshot(configuration: dict | None) -> dict | None:
    if not configuration or configuration.get('analysis_policy_version') != POLICY_VERSION:
        return None
    purpose = configuration['purpose']
    selected = list(configuration['modules'])
    return {'rule_version': POLICY_VERSION, 'purpose': purpose, 'purpose_label': PURPOSES[purpose],
        'modules': selected, 'module_labels': {key: MODULES[key][0] for key in selected},
        'not_requested': [key for key in MODULES if key not in selected],
        'semantics': '研究目的、内容模块与匹配权重分别冻结；不改变模板、权限或取证预算。'}


def analysis_instructions(configuration: dict | None) -> str:
    policy = analysis_snapshot(configuration)
    if not policy:
        return ''
    return ('\n\n研究目的／模块契约（优先于通用商业研究框架）：\n'
        + json.dumps(policy, ensure_ascii=False)
        + '\n只回答已选模块的问题，不补齐未选模块。每类组织均可独立研究，'
          '高校／实验室不要求企业产品或合作页面，任何目的都不强制企业参与。'
          '权重预设不是研究目的；即使合作权重非零，也不据此添加合作分析。'
          '只为当前模块需要补证，已有明确来源时避免泛化市场／新闻任务；browser query 必须是实际 HTTP(S) URL。'
          '事实、分析和未知分开；不足以确认演进或合作时明确缺口，不补造结果。'
        + '\n' + '\n'.join(f'{MODULES[key][0]}：{MODULES[key][1]}' for key in policy['modules']))


class ModuleParagraph(ScopeRecord):
    text: str = Field(min_length=3, max_length=4000)
    kind: Literal['observation', 'interpretation', 'gap']
    citations: tuple[Annotated[int, Field(ge=1)], ...] = Field(default=(), max_length=30)


class ModuleDraft(ScopeRecord):
    module_id: ResearchModule
    paragraphs: tuple[ModuleParagraph, ...] = Field(min_length=1, max_length=20)
    appendix: tuple[ModuleParagraph, ...] = Field(default=(), max_length=20)


class ModuleReportDraft(ScopeRecord):
    title: str = Field(min_length=1, max_length=300)
    summary: tuple[ModuleParagraph, ...] = Field(default=(), max_length=5)
    modules: tuple[ModuleDraft, ...] = Field(min_length=1, max_length=6)


class AssembledModuleDraft(ModuleDraft):
    """Bound the assembled artifact independently of each paid writing packet."""
    paragraphs: tuple[ModuleParagraph, ...] = Field(min_length=1, max_length=MAX_ASSEMBLED_PARAGRAPHS)
    appendix: tuple[ModuleParagraph, ...] = Field(default=(), max_length=MAX_ASSEMBLED_PARAGRAPHS)


class AssembledModuleReportDraft(ModuleReportDraft):
    modules: tuple[AssembledModuleDraft, ...] = Field(min_length=1, max_length=6)


def report_draft_model(configuration=None):
    policy=(configuration or {}).get('report_assembly_policy')
    if policy is None:return ModuleReportDraft
    if policy!=REPORT_ASSEMBLY_POLICY:raise ValueError('report_assembly_policy_unsupported')
    return AssembledModuleReportDraft


CHAPTER_RESPONSIBILITIES = {
    'landscape':'Explain the research layout and the distinct bottleneck each direction addresses. State the scope once; do not enumerate every experiment.',
    'evolution':'Compare changes in technical choices and their tradeoffs. Distinguish dated events, similarity and evidenced inheritance; do not repeat the landscape or experimental cards.',
    'relationships':'Identify named researchers/teams, their roles and evidenced public resource entry points. Explain what each offers the reader; do not repeat all mechanisms or author lists elsewhere.',
    'deep_dive':'Main text compares mechanisms and when to choose them. Appendix owns one integrated technical account per representative work: problem, mechanism, innovation, hardware/model/load, baseline, metric/result and boundary. Other chapters reference this account rather than duplicate it.',
    'validation':'Explain only material evidence conflicts, incomparable settings and limitations that change a decision. Do not repeat the work summaries or turn missing extracted fields into claims of missing research.',
    'actions':'Rank concrete conditional research projects using relevant teams/resources, a tractable first artifact and evaluation. Appendix owns detailed project protocols. Do not repeat the institutional overview or technical cards.',
}


def module_report_instructions(configuration: dict) -> str:
    return ('You are a source-grounded research writer. Return JSON, not a generic company report. '
        'The exact JSON shape is {"title":"short research title","summary":[{"text":"key judgement and implications","kind":"interpretation","citations":[1]}],"modules":[{"module_id":"selected ID",'
        '"paragraphs":[{"text":"plain prose without headings or inline citation markers",'
        '"kind":"observation|interpretation|gap","citations":[1]}],"appendix":[{"text":"detailed methods, experiments or resources","kind":"observation","citations":[1]}]}]}. '
        'Keep modules in the single top-level modules array; never use module IDs as top-level keys, '
        'and never emit separate JSON objects after title/summary. Top-level fields are title, summary and modules only. '
        'Use the existing citation numbers, never invent IDs. Observations need source numbers; '
        'every observation paragraph must have at least one integer in citations. '
        'Use kind=gap only for this task\'s frozen inputs or actual retained-material coverage, '
        'not an uncited assertion about what a paper, codebase or research field lacks. '
        'An unknown extracted field or an omitted excerpt does not prove that a paper omitted it. '
        'Omit an unnecessary unknown field instead of inventing a negative claim. '
        'Organize the main report around the reader questions and leading judgements, comparisons and choices. '
        'Use as many substantive paragraphs as the question and acquired evidence require, within the output allowance. '
        'Keep detailed per-paper methods and experiments in appendix; preserve models, hardware, workloads, baselines, metrics, SLOs and source section/figure names when supplied. '
        'Give each complete experimental setup once in appendix, rather than repeating the full inventory in main prose. '
        'In main comparisons retain the particular condition needed to explain that judgement. '
        'Compare mechanisms and tradeoffs; never rank unrelated experimental maxima. Missing fields stay absent. '
        'Cooperation choices specify required data/equipment/control, a concrete first deliverable and public resources; never invent user resources or willingness to collaborate. '
        'Keep source facts, your interpretations, and task-method statements in separate paragraphs. '
        'Express new replication procedures or selection advice as conditional proposals, with the cited factual dependency made clear. '
        'For example propose measuring a reported influential variable and comparing outcomes; do not present that proposal as an author-prescribed protocol. '
        'Do not turn a plausible dependency into a universal prerequisite, a monotonic benefit, a causal lower bound or an absence claim. '
        'For reproducing a reported setup, distinguish matching the original configuration from claiming it is the only feasible configuration. '
        'When listing only one institution\'s coauthors, explicitly identify the list as that institution\'s subset. '
        'A statement that the user has not supplied equipment, data or budget is a task constraint, not a fact supported by papers: '
        'if necessary put it once in appendix as kind=gap with citations=[]. Never append paper citations to it. '
        'Keep author and institution names exactly as supplied by sources; do not invent Chinese characters from romanized names. '
        'Consolidate sample coverage and acquisition limitations once in appendix. In main prose mention a limitation only where it changes a technical choice. '
        'Include corpus-size or annual-statistics paragraphs only when the selected research questions need them. '
        'For comparisons of named works, state scope through their names; do not add sample counts, research-family counts or yearly coverage merely because computed_statistics is available. '
        'Distinguish an acquired abstract from an acquired full text; missing full text does not establish that a paper does not exist. '
        'Use natural paper names and research questions, not internal grouping terms such as research family or unlinked publication unit. '
        'The summary answers the actual research question, rather than listing chapter names. Never fill missing evidence with invented facts. '
        'Do not write sections, modules or product/partner pages that were not selected. '
        'When computed_statistics is present, sample counts, sample percentages and family/label totals '
        'and counts of acquired full texts or sources '
        'must use literal placeholders {stat:metric_id} from its metric_registry. '
        'A specific individual work or a reference to explicitly named current works is not a corpus-size statistic; '
        'do not add total-sample language to such a reference. Its publication facts still require source citations. '
        'For example use {stat:sample:publications}, never recalculate or type an aggregate number. '
        'A percentage metric already includes its percent sign; do not append another sign. '
        'Unknown values stay unknown. Publication dates and source-supported experimental measurements '
        'are separate from sample aggregates and must retain their original source citations. '
        'Use citations as integer arrays even for one reference, e.g. [4], never a scalar 4. '
        'Put technical appendix paragraphs only inside their selected module appendix array, not a top-level appendix. '
        'The server assembles only requested module IDs; an extra or missing module is recorded separately.'
        + '\nChapter responsibilities: '+json.dumps(CHAPTER_RESPONSIBILITIES,ensure_ascii=False)
        + '\nA chapter must add a distinct judgment. Consolidate global scope and acquisition notes once. '
          'Repeated paraphrases of the same limitation are still repetition; retain a local condition only if it changes the specific choice.'
        + REPORT_WRITING_GUIDANCE
        + analysis_instructions(configuration))


def _sample_counting_text(text: str, publication_titles=()) -> str:
    """Mask work references only in the guard copy, never in report prose.

    Another/the same paper and an ordinal paper identify a work; they do not
    state the size of the corpus. Literal cardinal counts still need binding.
    """
    reference=(r'(?:另一|同一|前一|后一|第(?:\d+|[零〇一二两三四五六七八九十百千万]+))\s*(?:篇(?!全文|完整正文|文档)|份(?=简历))'
        r'|(?<![0-9零〇一二两三四五六七八九十百千万])(?:一|1)\s*篇(?:中文|英文)?(?:解读|评论|报道)(?:材料|文章|资料)')
    result=re.sub(reference,'[work reference]',text)
    # A source claim about one specifically described work is not the size of
    # our retrieved corpus. Its actual publication fact still faces audit.
    aggregate=r'样本|采纳|总计|合计|共计|共有|一共|全集|统计|占比|年度总|发表总|只有|仅有|共\s*[0-9一二两三四五六七八九十百]'
    clauses=re.split(r'([。；;\n])',result)
    for index in range(0,len(clauses),2):
        if not re.search(aggregate,clauses[index]):
            clauses[index]=re.sub(r'(?<![0-9零〇一二两三四五六七八九十百千万])(?:一|1)\s*篇(?=被|发表于|题为|名为)',
                '[specific work reference]',clauses[index])
    result=''.join(clauses)
    named=set();labels_to_titles={}
    for title in publication_titles:
        labels=[title]
        prefix=re.split(r'[:：]',title,maxsplit=1)[0]
        if re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{2,40}',prefix):labels.append(prefix)
        for label in labels:labels_to_titles.setdefault(label.casefold(),set()).add(title)
    for label,titles in labels_to_titles.items():
        if len(titles)==1 and re.search(r'(?<![A-Za-z0-9_])'+re.escape(label)+r'(?![A-Za-z0-9_])',text,re.I):
            named.update(titles)
    numbers={'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}
    if named and not re.search(aggregate,text):
        def reference_count(match):
            count=int(match['number']) if match['number'].isdigit() else numbers.get(match['number'])
            return '[named work reference]' if 0<count<=len(named) else match[0]
        result=re.sub(r'(?:这|那|上述|前述|所述)(?P<number>\d{1,4}|[一二两三四五六七八九十]+)\s*篇(?:论文|工作)',
            reference_count,result)
    return result


def paragraph_repair_messages(rejected: list[dict]) -> list[dict]:
    from app.security.prompt_security import untrusted_context
    number=r'(?:\d+(?:[.,]\d+)*|[零〇一二两三四五六七八九十百千万]+)'
    quantities=number+r'\s*(?:篇(?:论文|全文|成果)?|份(?:全文|来源|文档)?|个研究家族|项成果|条发表)'
    payload = json.dumps([{'paragraph_id': f'rejected:{index+1}', **row,
        'quantity_phrases_to_rewrite':re.findall(quantities,_sample_counting_text(row['paragraph']['text']))}
        for index, row in enumerate(rejected)], ensure_ascii=False)
    return [{'role': 'system', 'content':
        'Correct only the rejected research paragraphs. Return JSON {"repairs":[{"paragraph_id":"rejected:1","text":"corrected prose"}]}. '
        'Return one text per supplied ID. For unbound aggregate errors REMOVE clauses counting publications, sources or yearly samples; '
        'do not replace them with another number, compute counts, or add statistical placeholders. '
        'Use paper names or qualitative scope statements instead. Preserve mechanism explanations, dates and experimental conditions. '
        'The supplied paragraph is a rejected draft, not an approved answer. Copying it unchanged leaves the error unresolved. '
        'For example: “取得A与B两篇全文” -> “取得A与B的全文”; “三篇论文覆盖不同层次” -> “A、B与C覆盖不同层次”; '
        '“分别对应三个研究家族” -> “分别研究不同系统问题”. Use only names already present in that paragraph. '
        'Rewrite every listed quantity phrase; if names are absent, remove only the count and keep a qualitative statement. '
        'A literal publication count remains invalid even when it is correct or used as a reference: '
        'rewrite EVERY occurrence, including “两篇论文的完整PDF” and repeated counts later in the same paragraph. '
        'Use “所讨论论文的完整PDF” when the names are absent; keep already present names when available. '
        'Do not add facts or inline citation markers; citation arrays are locked by the server.'},
        {'role': 'user', 'content': untrusted_context('rejected_report_paragraphs', payload, limit=len(payload))}]


def report_prose(text: str) -> str:
    """Sanitize module prose safely without backslash-corrupting technical tokens or rich inline Markdown."""
    text = re.sub(r'\[citation:\d+\]', '', str(text or ''))
    # Escape raw HTML angle brackets so no raw HTML/script can enter rendered views
    cleaned = escape(text, quote=False)
    # Neutralize unauthorized heading/fence injections at line start while keeping **bold**, `code`, hyphens & decimals
    cleaned = re.sub(r'(?m)^([ \t]*)(#{1,6}[ \t]+|```|~~~)', r'\1\\\2', cleaned)
    # Strip dangerous link protocols while preserving safe text
    cleaned = re.sub(r'(?i)\b(?:javascript|vbscript|data):', '', cleaned)
    return cleaned.strip()


def normalize_report_envelope(raw: str, selected: list[str], citation_count: int, *, configuration=None) -> tuple[str, list[dict]]:
    """Preserve prose and reference identity for unambiguous format slips.

    No new paragraphs, sources, statistics or module IDs are generated. Unknown
    shapes are left for the existing strict contract and bounded correction.
    """
    try:
        text=raw.strip()
        if text.startswith('```json') and text.endswith('```'):text=text[7:-3].strip()
        value=json.loads(text)
    except (ValueError,TypeError):return raw,[]
    if not isinstance(value,dict):return raw,[]
    changes=[]
    def paragraphs(items,path):
        if not isinstance(items,list):return
        for index,item in enumerate(items):
            if not isinstance(item,dict):continue
            number=item.get('citations')
            if type(number) is int and 1<=number<=citation_count:
                item['citations']=[number]
                changes.append({'kind':'singleton_citation_array','path':[*path,index,'citations']})
    paragraphs(value.get('summary'),['summary'])
    paragraphs(value.get('appendix'),['appendix'])
    if ('modules' not in value and selected and len(selected)==len(set(selected))
            and set(value)=={'title','summary',*selected} and isinstance(value['summary'],list)
            and all(isinstance(value[key],dict) and 'paragraphs' in value[key]
                and set(value[key])<={'paragraphs','appendix'} for key in selected)):
        candidate={'title':value['title'],'summary':value['summary'],
            'modules':[{'module_id':key,**value[key]} for key in selected]}
        try:
            draft=report_draft_model(configuration).model_validate(candidate)
            proof_paragraphs=[*draft.summary,*[paragraph for module in draft.modules
                for paragraph in (*module.paragraphs,*module.appendix)]]
            valid_references=all(number<=citation_count for paragraph in proof_paragraphs for number in paragraph.citations)
        except ValueError:
            valid_references=False
        if valid_references:
            value=candidate
            changes.append({'kind':'selected_module_mapping_to_array','module_ids':list(selected),
                            'prose_changed':False,'citations_changed':False})
    modules=value.get('modules')
    if isinstance(modules,list):
        for index,module in enumerate(modules):
            if not isinstance(module,dict):continue
            for key in ('paragraphs','appendix'):paragraphs(module.get(key),['modules',index,key])
        appendix=value.get('appendix')
        targets=[module for module in modules if isinstance(module,dict) and module.get('module_id')=='deep_dive']
        if ('deep_dive' in selected and len(targets)==1 and isinstance(appendix,list) and appendix
                and isinstance(targets[0].get('appendix',[]),list)):
            try:
                for item in appendix:ModuleParagraph.model_validate(item)
            except ValueError:pass
            else:
                targets[0]['appendix']=[*targets[0].get('appendix',[]),*value.pop('appendix')]
                changes.append({'kind':'technical_appendix_relocated','to_module':'deep_dive','paragraphs':len(appendix)})
    return (json.dumps(value,ensure_ascii=False),changes) if changes else (raw,[])


def assemble_module_report(raw: str, configuration: dict, citation_count: int, *, statistics: dict | None = None,
                           allowed_citations: set[int] | None = None,
                           publication_titles=()) -> tuple[str, dict]:
    """Untrusted prose cannot add report pages or replace selected module IDs."""
    selected = configuration['modules']
    issues, proposed, rejected = [], {}, []
    summary = ()
    validation_errors = []
    title = configuration['scope']['topic']
    try:
        value = raw.strip()
        if value.startswith('```json') and value.endswith('```'):
            value = value[7:-3].strip()
        parsed = report_draft_model(configuration).model_validate_json(value)
        title = parsed.title
        summary = parsed.summary
        for module in parsed.modules:
            if module.module_id not in selected:
                issues.append(f'unrequested_module:{module.module_id}')
            elif module.module_id in proposed:
                issues.append(f'duplicate_module:{module.module_id}')
            else:
                proposed[module.module_id] = module
    except ValueError as error:
        issues.append('module_response_invalid_or_incomplete')
        validation_errors = error.errors(include_input=False) if hasattr(error, 'errors') else [{'message': str(error)[:1000]}]

    prose=report_prose

    def bind_statistics(text):
        if not statistics:
            if '{stat:' in text:raise ValueError('statistics_snapshot_unavailable')
            return text,[]
        registry=statistics.get('metric_registry') or {}
        pattern=r'\{stat:([^\s{}]{1,260})\}'
        requested=re.findall(pattern,text)
        if any(key not in registry for key in requested):raise ValueError('unknown_statistical_metric')
        for match in re.finditer(pattern,text):
            metric=registry[match.group(1)]
            # Select the nearest explicit unit; quantities on opposite sides
            # of the same sentence must not borrow one another's population.
            after=text[match.end():match.end()+28]
            before=re.split(r'[，,。；;：:\n]',text[:match.start()])[-1][-28:]
            hint=after.lstrip()
            expected=None
            if re.match(r'(?:篇|份|个)?(?:全文|完整正文|全文文档)',hint) or re.search(r'(?:全文(?:文档)?|完整正文)(?:共|有|为|取得|获得|数量|数)?\s*$',before):
                expected={'full_text_document_version'}
            elif re.match(r'(?:条|个)?证据(?:条目|片段)?',hint):expected={'evidence_not_publication'}
            elif re.match(r'(?:份|个)?(?:来源文档|文档版本|来源)',hint):expected={'source_document_version','source_url_not_publication'}
            elif re.match(r'(?:个|项)?研究家族',hint):expected={'research_family_or_unlinked_publication'}
            elif re.match(r'(?:篇|条|项)?(?:论文|发表|成果)',hint) or re.search(r'(?:采纳发表|发表记录|论文|采纳样本|发表样本)(?:共|有|为|数量|数)?\s*$',before):
                expected={'publication'}
            elif re.match(r'篇(?:[，,。；;\s]|$)',hint):expected={'publication'}
            unit=metric.get('counting_unit') or metric.get('unit')
            if expected and unit not in expected:raise ValueError('statistical_population_mismatch')
            if expected and metric.get('unit')=='percent':raise ValueError('statistical_measure_mismatch')
            if re.search(r'(?:占比|比例|percentage|share)\s*$',before,re.I) and metric.get('unit')!='percent':
                raise ValueError('statistical_measure_mismatch')
            if hint.startswith(('%','％')) and metric.get('unit')=='percent':raise ValueError('duplicate_percentage_unit')
        remainder=re.sub(pattern,'[computed statistic]',text)
        if '{stat:' in remainder:raise ValueError('invalid_statistical_placeholder')
        # Literal aggregate quantities cannot override the computed snapshot.
        # Dates and measurements from an individual paper remain source claims.
        number=r'(?:\d+(?:[.,]\d+)*|[零〇一二两三四五六七八九十百千万]+)'
        document_units=r'(?:篇|份|个)\s*(?:全文|完整正文|来源文档|文档版本|来源|证据条目|证据片段)'
        counting_text=_sample_counting_text(remainder,publication_titles)
        external_subject_re = re.compile(
            r'该综述|该论文|该研究|原文|原作者|作者(?:在|共)?(?:对比|评测|分析|调查|测试|收集|比较)|'
            r'\b(?:the\s+(?:survey|paper|authors|study)|that\s+paper|their\s+(?:survey|evaluation)|et\s+al\.?)\b',
            re.I,
        )
        own_sample_re = re.compile(
            r'本(?:次|研究|报告|样本)|当前(?:样本|纳入|采纳|研究)|共纳入|采纳样本|发表样本|研究家族|'
            r'\b(?:our\s+(?:sample|corpus|study|dataset)|this\s+report\s+includes)\b',
            re.I,
        )
        if re.search(number+r'\s*'+document_units,counting_text,re.I):
            if own_sample_re.search(counting_text) or not external_subject_re.search(counting_text):
                raise ValueError('unbound_source_aggregate')
        units=r'(?:篇(?!全文|完整正文|文档)(?:论文|成果|发表)?|条发表|项成果|个?(?:研究家族|发表记录|分类标签|采纳样本)|publications?\b|papers?\b|families\b)'
        if re.search(number+r'\s*'+units,counting_text,re.I):
            if own_sample_re.search(counting_text) or not external_subject_re.search(counting_text):
                raise ValueError('unbound_sample_aggregate')
        # A later comma-separated metric must not change the population of an
        # earlier experimental percentage (e.g. SLO target, then overhead share).
        # Keep numeric commas together; source measurements still face audit.
        for clause in re.split(r'[，。；;\n]|,(?!\d)',remainder):
            aggregate=re.search(r'样本|采纳|发表|家族|分类|标签|占(?:全部|总|当前)?(?:论文|成果|来源)|\bsamples?\b(?!\s*/)|\bpublications?\b|\bfamilies\b',clause,re.I)
            if aggregate and re.search(number+r'\s*(?:[%％]|/\s*'+number+r')',clause):
                raise ValueError('unbound_sample_ratio')
        bindings=[{'metric_id':key,'snapshot_id':statistics['snapshot_id'],'display':registry[key]['display'],
            'value':registry[key]['value'],'unit':registry[key].get('unit'),
            'counting_unit':registry[key].get('counting_unit',registry[key].get('unit')),'numerator':registry[key].get('numerator'),
            'denominator':registry[key].get('denominator')} for key in dict.fromkeys(requested)]
        return re.sub(pattern,lambda match:registry[match.group(1)]['display'],text),bindings

    # The model title is plain prose too; it cannot inject headings or totals.
    try:
        rendered_title,_=bind_statistics(title)
    except ValueError:
        issues.append('unbound_statistic_in_title');rendered_title=configuration['scope']['topic']
    lines = ['# ' + prose(rendered_title.replace('\n', ' ').replace('\r', ' ')), '']
    modules = []
    summary_paragraphs = []
    appendix_lines = []
    # All reader layers use the same source/statistic validation and escaping.
    # A model cannot bypass these controls by placing prose in the appendix.
    def render_items(items, key, target):
        paragraphs = []
        for item in items:
            numbers = list(dict.fromkeys(item.citations))
            if (any(number > citation_count or allowed_citations is not None and number not in allowed_citations for number in numbers)
                    or item.kind == 'observation' and not numbers):
                issues.append(f'invalid_source_numbers:{key}')
                rejected.append({'module_id': key, 'reason': 'invalid_source_numbers', 'paragraph': item.model_dump(mode='json')})
                continue
            try:
                rendered, bindings = bind_statistics(item.text)
            except ValueError as error:
                issues.append(f'{error}:{key}')
                rejected.append({'module_id': key, 'reason': str(error), 'paragraph': item.model_dump(mode='json')})
                continue
            paragraphs.append({**item.model_dump(mode='json'), 'citations': numbers,
                'rendered_text': rendered, 'statistic_bindings': bindings})
            refs = ' '.join(f'[citation:{number}]' for number in numbers)
            target.append(f'{prose(rendered)} {refs}'.rstrip()+'\n')
        return paragraphs
    if summary:
        lines.append('## 核心判断\n')
        summary_paragraphs = render_items(summary, 'summary', lines)
    for key in selected:
        lines.append('## ' + MODULES[key][0] + '\n')
        draft = proposed.get(key)
        paragraphs = render_items(draft.paragraphs, key, lines) if draft else []
        appendix = []
        if draft and draft.appendix:
            rendered_appendix = []
            appendix = render_items(draft.appendix, key, rendered_appendix)
            if appendix:
                appendix_lines.extend(['### '+MODULES[key][0]+'\n', *rendered_appendix])
        if not paragraphs:
            issues.append(f'module_unavailable:{key}')
            lines.append('现有资料不足以回答这一问题。\n')
        modules.append({'module_id': key, 'label': MODULES[key][0], 'paragraphs': paragraphs,
            'appendix': appendix,
            'status': 'draft_requires_review' if paragraphs else 'unavailable'})
    main_markdown = '\n'.join(lines)
    appendix_markdown = '## 技术附录\n\n'+'\n'.join(appendix_lines) if appendix_lines else ''
    from app.rag_corpus import disposition_scope
    declared_scope=disposition_scope(configuration)
    record={'rule_version': POLICY_VERSION, 'purpose': configuration['purpose'],
        **({'declared_delivery_scope':declared_scope} if declared_scope else {}),
        **({'report_assembly_policy':configuration['report_assembly_policy']} if configuration.get('report_assembly_policy') else {}),
        **({'editorial_partition_policy':configuration['editorial_partition_policy']} if configuration.get('editorial_partition_policy') else {}),
        **({'report_material_policy':configuration['report_material_policy']} if configuration.get('report_material_policy') else {}),
        **({'reading_field_policy':configuration['reading_field_policy']} if configuration.get('reading_field_policy') else {}),
        **({'reader_material_policy':configuration['reader_material_policy']} if configuration.get('reader_material_policy') else {}),
        **({'reader_coverage_policy':configuration['reader_coverage_policy']} if configuration.get('reader_coverage_policy') else {}),
        **({'reader_document_policy':configuration['reader_document_policy']} if configuration.get('reader_document_policy') else {}),
        **({'reader_impact_policy':configuration['reader_impact_policy']} if configuration.get('reader_impact_policy') else {}),
        **({'reader_quality_policy':configuration['reader_quality_policy']} if configuration.get('reader_quality_policy') else {}),
        **({'surface_review_policy':configuration['surface_review_policy']} if configuration.get('surface_review_policy') else {}),
        'summary':summary_paragraphs,
        'reading_structure': {'main_markdown': main_markdown, 'appendix_markdown': appendix_markdown},
        'raw_model_response': raw, 'validation_errors': validation_errors,
        'modules': modules, 'not_requested': [key for key in MODULES if key not in selected],
        'issues': list(dict.fromkeys(issues)), 'validation': 'selected_ids_source_numbers_and_bound_sample_statistics',
        'statistics_snapshot_id':statistics.get('snapshot_id') if statistics else None,
        'reference_count_rule':'specific_single_work_and_named_current_work_subset_v1',
        'rejected_paragraphs': rejected,
        'independent_semantic_review': False}
    from app.report_content_units import initialize
    initialize(record,configuration)
    return main_markdown+('\n\n'+appendix_markdown if appendix_markdown else ''),record
