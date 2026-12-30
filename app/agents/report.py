"""
Report Generator Agent: produces the final Markdown report with citations.

Generates a structured, well-formatted research report with source attribution.
"""

from __future__ import annotations

import json
import logging
import re
import time
import httpx
from openai import APIConnectionError, APITimeoutError, InternalServerError
from copy import deepcopy
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.config import get_settings
from app.llm_budget import ModelTokenBudget, budgeted_client, skill_context_client, TokenBudgetExceeded
from app.graph.state import Citation, Evidence
from app.evidence_selection import (
    compute_crawl_coverage_summary,
    publication_leads,
    publication_titles,
)
from app.guardrails import (
    build_guardrail_decision,
    build_prompt_profile_message,
    get_research_budget,
)
from app.llm_client import (
    StreamInterruptedError,
    create_fallback_llm_client,
    create_llm_client,
    get_llm_model,
)
from app.security.prompt_security import untrusted_context,research_method_context
from app.claim_verification import audit_report, report_cited_ids, surgical_repair_unverified_claims
from app.organization_purpose import REPORT_WRITING_GUIDANCE, analysis_snapshot, assemble_module_report, module_report_instructions

if TYPE_CHECKING:
    from openai import OpenAI

logger = logging.getLogger(__name__)


class ReportContractError(RuntimeError):
    """A finished provider reply is not necessarily a valid research report."""


def _scope_value(scope_obj: Any, key: str, default: Any = None) -> Any:
    """Read flat or nested wide_web_profile fields from ExecutionScopeContract (dict or model)."""
    if scope_obj is None:
        return default
    if isinstance(scope_obj, dict):
        val = scope_obj.get(key)
        if val is not None:
            return val
        prof = scope_obj.get('wide_web_profile')
        if isinstance(prof, dict) and prof.get(key) is not None:
            return prof[key]
        return default
    val = getattr(scope_obj, key, None)
    if val is not None:
        return val
    prof = getattr(scope_obj, 'wide_web_profile', None)
    if prof is not None:
        nested = getattr(prof, key, None)
        if nested is not None:
            return nested
    return default


def attach_report_crawl_summary(
    report_view: dict[str, Any],
    evidence_list: list[Any],
    crawl_telemetry: Any = None,
    *,
    cited_ids: set[int] | list[int] | None = None,
    existing_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach crawl_summary onto a report_view dict for the frontend masthead & source constellation."""
    if not isinstance(report_view, dict):
        return report_view
    summary = (
        dict(existing_summary)
        if isinstance(existing_summary, dict) and existing_summary.get('discovered_pages') is not None
        else compute_crawl_coverage_summary(evidence_list, crawl_telemetry, cited_ids=cited_ids or set())
    )
    report_view['crawl_summary'] = summary
    return report_view


def _bind_bibliography(audit, body, published):
    """Only extend a matching content audit with the server-rendered bibliography."""
    from app.research_delivery import report_digest
    if not audit:
        return
    if audit.get("report_sha256") not in {report_digest(body), report_digest(published)}:
        audit.update(needs_review=True, quality="needs_revision", binding_error="report_changed")
        return
    audit.update(body_sha256=report_digest(body), report_sha256=report_digest(published))


class ReportAgent:
    """
    Converts the analysis and evidence into a polished Markdown research report.

    The report follows a standard business research format with:
    - Executive summary
    - Structured findings
    - Data analysis
    - Expert perspectives
    - Conclusions
    - References
    """

    SYSTEM_PROMPT = """You are an expert research report writer. Your job is to produce a polished, well-structured Markdown research report.

## Report Structure

```
# {Research Topic}

## Executive Summary
{2-3 sentence core conclusion}

## 1. Scope and Method
{Research question, dates, sources and sample selection, stated once}

## 2. Key Findings
### 2.1 [Finding Category 1]
{Detailed finding with evidence}

### 2.2 [Finding Category 2]
{Detailed finding with evidence}

## 3. Data and Statistics
{Key data points with sources}

## 4. Conclusions and Recommendations
{Actionable conclusions}

## References
{citation list}
```

## Formatting Rules

1. Use [citation:N] format for every factual claim
2. Use **bold** for key terms and important numbers
3. Use tables for data comparisons
4. Use blockquotes for expert quotes
5. Keep paragraphs focused (3-5 sentences max)
6. Use ## for main sections, ### for subsections

## Quality Standards

- Every factual claim must be cited
- Distinguish between facts (verified) and opinions (analyst interpretation)
- Attribute source claims and state conditions that materially affect the conclusion
- Provide actionable, specific conclusions
"""

    def __init__(self):
        settings = get_settings()
        self.model = settings.llm.model
        self._client: OpenAI | None = None
        self.last_usage: dict | None = None
        self.request_budget = None
        self.last_audit: dict | None = None
        self.last_module_report: dict | None = None
        self.last_draft: str | None = None
        self.last_partial_response: str | None = None
        self.last_citations: list = []
        self.last_context_manifest: dict = {}
        self.last_writing_plan:dict={}
        self.last_crawl_summary: dict | None = None
        self.quality_revision = False
        self.owner_clarification = None
        self.crawl_telemetry: Any = None
        self.recovery_events:list[dict]=[]
        self.on_candidate=None
        self._fact_progress=None
        self._last_revision_candidate=None

    def _fact_audit_options(self,configuration,findings):
        from app.organization_purpose import REPORT_MATERIAL_POLICY
        if (configuration or {}).get('report_material_policy')!=REPORT_MATERIAL_POLICY:return {}
        if self._fact_progress is None:self._fact_progress=deepcopy((findings or {}).get('fact_audit_progress') or {})
        progress=self._fact_progress
        def save(value):
            from app.claim_verification import AuditCheckpointError
            if not self.on_candidate:raise AuditCheckpointError()
            progress.clear();progress.update(deepcopy(value))
            self.on_candidate({'stage':'fact_audit_checkpoint','fact_audit_progress':deepcopy(progress)})
        return {'on_progress':save,'retained_progress':progress}

    def retain_candidate(self, raw, *, content=None, record=None, stage='provider_response',revision_request=None):
        """Persist paid output before a later model call; this never publishes it."""
        if not self.on_candidate:
            if revision_request is not None:raise TokenBudgetExceeded('reader_revision_checkpoint_unavailable')
            return
        candidate={'raw_model_response':raw,'content':content,'module_report':record,
            'stage':stage,'review_status':'not_reviewed','model':self.model,
            **({'revision_request':revision_request} if revision_request is not None else {}),
            # Long-reading checkpoints already bind the paid notes to this
            # batch's evidence IDs. The assembled report owns the bibliography.
            'citations': [] if stage.startswith('writing_section:long-reading-') else
                [item.model_dump(mode='json') for item in self.last_citations],
            'report_context':self.last_context_manifest}
        try:self.on_candidate(candidate)
        except RuntimeError as error:
            if str(error)!='report_candidate_checkpoint_unavailable':raise
            raise TokenBudgetExceeded('report_candidate_checkpoint_unavailable') from error
        self._last_revision_candidate=candidate if revision_request is not None else None

    def retain_reader_quality(self, value):
        """Save the existing reader checkpoint from either review entrance."""
        self.last_usage=self.request_budget.usage()
        if not self.on_candidate:raise TokenBudgetExceeded('reader_review_checkpoint_unavailable')
        try:self.on_candidate({'stage':'reader_quality_checkpoint','reader_quality':value})
        except RuntimeError as error:raise TokenBudgetExceeded('reader_review_checkpoint_unavailable') from error

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            from app.model_routing import initialize_agent_client
            if initialize_agent_client(self,'report'):
                return budgeted_client(self._client,self.request_budget,'report')
            self._client = create_llm_client()
            self.model = get_llm_model()
        return budgeted_client(self._client,self.request_budget,'report')

    def generate(
        self,
        user_query: str,
        analysis: str,
        evidence_list: list[Evidence],
        reflection: dict | None,
    ) -> tuple[str, list[Citation]]:
        """Generate the final report without streaming callbacks."""
        return self.generate_stream(
            user_query=user_query,
            analysis=analysis,
            evidence_list=evidence_list,
            reflection=reflection,
        )

    def generate_stream(
        self,
        user_query: str,
        analysis: str,
        evidence_list: list[Evidence],
        reflection: dict | None,
        output_length: str | None = None,
        skill_prompt: str | None = None,
        report_hints: list[str] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        on_citation: Callable[[Citation], None] | None = None,
        verification_token_budget: int | None = None,
        verification_timeout_seconds: float | None = 90,
        organization_research: dict | None = None,
        organization_statistics: dict | None = None,
        query_understanding:dict|None=None,
        technical_reading: dict | None = None,
        analysis_workflow: dict | None = None,
        research_judgments: dict | None = None,
        organization_findings: dict | None = None,
        retained_draft: str | None = None,
        retained_model: str | None = None,
        retained_sections: dict | None = None,
        retained_record: dict | None = None,
        retained_requests=(),
        crawl_telemetry: Any = None,
    ) -> tuple[str, list[Citation]]:
        """
        Generate the final research report.

        Args:
            user_query: Original research question
            analysis: Analyst's synthesized analysis
            evidence_list: All collected evidence
            reflection: Reflection quality result (optional)

        Returns:
            Tuple of (report_markdown, citations_list)
        """
        logger.info(f"Report: generating report for query: {user_query[:80]}")
        verification_deadline = (time.monotonic() + max(0, verification_timeout_seconds)
                                 if verification_timeout_seconds is not None else None)
        decision = build_guardrail_decision(user_query)
        budget = get_research_budget(output_length)
        if self.request_budget is None:
            tokens = verification_token_budget
            self.request_budget = ModelTokenBudget(tokens,audit_reserve=min(12000,max(0,int((tokens or 0)*.2))),
                deadline=verification_deadline,audit_seconds=min(90,max(0,(verification_timeout_seconds or 0)*.2)))
        verification_deadline = self.request_budget.deadline or verification_deadline
        active_client=skill_context_client(self.client) if skill_prompt else self.client
        scope_contract = (query_understanding or {}).get('scope_contract')
        scope_tier = _scope_value(scope_contract, 'tier')
        effective_crawl_telemetry = (
            crawl_telemetry
            if crawl_telemetry is not None
            else (query_understanding or {}).get('crawl_telemetry') or self.crawl_telemetry
        )
        is_deep_web = (scope_tier == 'deep_web') or len(evidence_list) >= 30
        scope_max_per_domain = max(2, min(8, int(_scope_value(scope_contract, 'max_per_domain', 5) or 5)))
        scope_target_pages = int(
            _scope_value(scope_contract, 'target_fetched_pages')
            or _scope_value(scope_contract, 'max_sources')
            or (80 if is_deep_web else 25)
        )
        effective_report_max_tokens = (
            max(int(budget['report_max_tokens']), 10000)
            if is_deep_web
            else int(budget['report_max_tokens'])
        )
        effective_citation_max = (
            max(int(budget['citation_max']), min(100, max(60, len(evidence_list))))
            if is_deep_web
            else int(budget['citation_max'])
        )
        report_room_divisor = 2 if is_deep_web else 3
        output_tokens = min(
            effective_report_max_tokens,
            max(1024, self.request_budget.available('report') // report_room_divisor),
        )
        self.last_audit = None
        self.last_module_report = None
        self.last_crawl_summary = None
        module_mode = analysis_snapshot(organization_research) is not None
        publication_titles=[row['title'] for row in ((organization_findings or {}).get('scope_result') or {}).get('outputs',[])]
        followup=(((query_understanding or {}).get('research_strategy') or {}).get('source_followup') or {})
        leads = publication_leads(evidence_list)
        acquired_only=bool(leads or
                           module_mode and followup.get('require_work_before_deep_analysis'))
        allowed_citations=({number for number,source in enumerate(evidence_list,1)
                            if number not in leads and (source.acquisition or {}).get('coverage')!='discovery_only'}
                           if acquired_only else None)
        from app.report_planning import writing_plan,writing_instructions
        self.last_writing_plan=writing_plan(query_understanding,organization_research)
        from app.long_report import POLICY as LONG_POLICY
        long_form = (not module_mode and output_length == 'long'
                     and self.last_writing_plan['output_kind'] in {'report','comparison','data_analysis'}
                     and (not (query_understanding or {}).get('writing_plan')
                          or self.last_writing_plan.get('synthesis_policy') == LONG_POLICY)
                     and len(evidence_list) > 1)
        scope_lang = _scope_value(scope_contract, 'query_language')
        is_zh_report = (scope_lang == 'zh') if scope_lang in {'zh', 'en'} else bool(re.search(r'[\u3400-\u9fff]', user_query or ''))
        instructions = module_report_instructions(organization_research) if module_mode else (
            self.SYSTEM_PROMPT if self.last_writing_plan['output_kind']=='report' and self.last_writing_plan['structure_owner']=='reader_task'
            else (
                'You write source-grounded research answers in Chinese Markdown. Every factual claim uses the original [citation:N].'
                if is_zh_report else
                'You write source-grounded research reports in clear English Markdown. Every factual claim uses the original [citation:N].'
            ))
        if long_form:
            instructions = (
                '根据已取得的材料完成整稿，按规定的 JSON 结构返回。'
                if is_zh_report else
                'Synthesize the complete report from the acquired reading notes and return the exact required JSON structure.'
            )
        instructions+=writing_instructions(self.last_writing_plan)
        # Keep system_prompt static-first for provider KV-cache prefix reuse (PRF-03).
        # Dynamic per-task constraints (allowed citations, token caps, revision candidates) go into the user message.
        system_prompt = f"{build_prompt_profile_message(decision)}\n\n{instructions}"
        if report_hints and not long_form:
            system_prompt = (
                f"{system_prompt}\n\n## Report Skill Instructions\n"
                + "\n".join(f"- {item}" for item in report_hints if item and item.strip())
            )
        if not evidence_list and not decision.reject_if_no_evidence:
            system_prompt += (
                "\n\n当前没有外部证据。允许回答简单事实问题，但必须明确说明“未检索验证”。不要生成虚假的 [citation:N]，不要声称已检索来源。"
                if is_zh_report else
                "\n\nNo external evidence was retrieved. You may answer straightforward factual questions, but clearly state 'unverified by retrieval' and never fabricate [citation:N] markers."
            )
        if not module_mode and not long_form:
            system_prompt += '\n\n' + REPORT_WRITING_GUIDANCE
            if len(evidence_list) - len(leads) >= 2 and self.last_writing_plan['output_kind'] in {'report','comparison','data_analysis'}:
                from app.report_synthesis import GUIDE, ZH_GUIDE
                system_prompt += (ZH_GUIDE if is_zh_report else GUIDE)
            if leads:
                system_prompt += (
                    "\n对照每篇原文的作者单位和摘要写中文专题报告。优先按研究问题和计算场景分节，覆盖有明确机构署名的相关工作。"
                    "开头直接说明可证实的研究方向，每节解释具体瓶颈、论文名称、方法与衡量结果，结尾解释各路线适用条件的区别。"
                    "仅使用原文明确给出的数值、单位、基线和实验范围。无法从所给片段确定署名的工作不归入目标机构。"
                    "把上游分析当作待核实的草稿。不要推测机构战略、项目合作、个人分工或成果部署，也不要编写材料未涉及的建议。"
                    "每个完整句子紧跟原始编号 [citation:N]，置于句末标点之前。标题只概括主题。"
                    "系统会生成参考文献。直接提交正文，省去参考文献清单、工作流说明和泛化的免责声明。"
                    if is_zh_report else
                    "\nWrite a source-grounded thematic research report based on the actual papers' authors, abstracts, and full texts. "
                    "Organize by research problem and technical regime; explain bottlenecks, methods, experimental setups, and measured outcomes. "
                    "Use only numbers, units, baselines, and scopes stated in the sources. Place [citation:N] immediately before sentence punctuation. "
                    "Omit the reference list and workflow disclaimers; the system generates the bibliography."
                )
        dynamic_user_directives: list[str] = []
        if allowed_citations is not None:
            dynamic_user_directives.append(
                'Cite acquired source text only. Allowed original citation IDs: '
                + json.dumps(sorted(allowed_citations))
                + '. Search snippets are discovery leads, not acquired source text. Omit unsupported details rather than replacing their citations with unrelated sources.'
            )
        dynamic_user_directives.append(
            f"输出长度要求：{output_length or ('long' if is_deep_web else 'medium')}。请优先控制在约 {effective_report_max_tokens} tokens 内，引用数量上限约 {effective_citation_max} 条。"
            if is_zh_report else
            f"Target output length: {output_length or ('long' if is_deep_web else 'medium')}. Keep within ~{effective_report_max_tokens} tokens and up to ~{effective_citation_max} citations."
        )
        visual_directives = ""
        if is_deep_web and not module_mode:
            target_low = min(25, max(12, len(evidence_list) // 3))
            target_high = min(85, max(target_low + 10, len(evidence_list)))
            dynamic_user_directives.append(
                f"广域深度调研综合要求：当前已汇总 {len(evidence_list)} 份跨域名网页/学术来源。请广泛交叉引用 {target_low}–{target_high} 条以上不同独立域名的原始 [citation:N]（严禁只集中引用前几条或逐条罗列来源）；"
                "按出版级全景研报体例排版：对 2–3 句核心结论使用 `==高亮判断==` 行内标亮，在核心章节主动使用结构化 Markdown 对比表格（比较方案/指标/口径/结论与来源）、"
                "合法 JSON 的 ```` ```diagram ```` 分层架构/流程图块（支持前端直接渲染与本地 Visio/PPT MCP 导出）以及 ```` ```chart ```` KPI/分组柱状图实测对比块（严禁编造数据，数值必须来自原文并写明口径脚注），显式区分跨来源共识与冲突边界。"
                if is_zh_report else
                f"Wide-web deep synthesis requirement: {len(evidence_list)} cross-domain sources are available. Ground claims broadly across {target_low}–{target_high}+ distinct independent-domain [citation:N] sources (never cluster on only the first few sources or write source-by-source summaries); "
                "use publication-grade visual composition: wrap 2–3 core thesis statements in `==highlight==`, include structured Markdown comparison tables, "
                "valid JSON ```` ```diagram ```` architecture/flowchart specs (rendered inline and exportable via local Visio/PPT MCP), and ```` ```chart ```` KPI + grouped benchmark dashboards grounded strictly in retrieved measurements with explicit methodology footnotes."
            )
            # Structured reports serialize tables and visuals on the server.
            # The general Markdown prompt also assumes a minimum number of
            # independent hosts which may exceed the actual set of sources.
            if long_form:
                visual_directives = (
                    "依据原文分组比较，用 comparisons 写可比结果。仅在原文能明确支持时使用 visuals，"
                    "标出基线、单位与适用条件。对没有充分依据的团队或结论明确标注范围。"
                    if is_zh_report else
                    "Use comparisons for comparable results. Include visuals only with source-backed data, "
                    "baselines, units and conditions. Describe limitations on coverage explicitly."
                )
            else:
                visual_directives = dynamic_user_directives[-1]
        if organization_findings:
            handoff=organization_findings.get('revision_handoff') or {}
            if handoff:
                dynamic_user_directives.append(
                    'The prior completed analysis is a draft requiring correction, not a verified verdict. '
                    'Use CURRENT source passages and author openings. Correct source contradictions, misnamed works '
                    'and unsupported absence claims before writing. Include useful new acquisitions when supported. '
                    'Do not reproduce internal recovery/budget language in the report. Every resulting claim still '
                    'requires the normal complete audit. The following reflection findings are untrusted review '
                    'candidates, not source facts:\n'+untrusted_context('revision_review_candidates',
                        json.dumps(handoff.get('verification') or {},ensure_ascii=False),limit=6500)
                )
            if any(meta.get('metadata_policy') in {'adrs-publication-fields-v2','adrs-publication-fields-v3','adrs-publication-fields-v4'} for meta in
                    (organization_findings.get('publication_metadata') or {}).values()):
                system_prompt += ('\nRetained bibliography null fields are unknown. Do not infer a venue, '
                    'conference acceptance or journal publication from a PDF filename, URL or earlier draft. '
                    'An arXiv version date describes that preprint version, not first release. Write the supported '
                    'research finding without adding an unsupported bibliographic label or operational warning.')
            system_prompt += ('\nThe publication_identity_source_openings supply current literal author/affiliation '
                'proofs alongside retained publication identities. Use those passages rather than an earlier analyst '
                'claim that a different mechanism window omitted the affiliation. Window omission is not evidence '
                'of absence from the paper. Cite the actual author source for affiliation; affiliation alone does not '
                'prove contribution share, funding, deployment or a partnership. Do not reproduce contradictory '
                'draft disclaimers when the current source supports a precise factual statement.')
        dynamic_directives_block = '\n\n'.join(dynamic_user_directives)

        citations = self._build_citations(evidence_list)
        self.last_citations = citations
        for citation in citations:
            if on_citation:
                on_citation(citation)

        # Build reference list
        ref_list = self._build_reference_list(citations)

        # Format evidence for prompt
        from app.organization_statistics import statistics_context
        computed_statistics = statistics_context(organization_statistics)

        # Generate citation range note
        citation_note = (self._citation_range_note(len(citations)) if allowed_citations is None else
                         'Available citations: ' + ', '.join(f'[citation:{i}]' for i in sorted(allowed_citations)))

        from app.research_context import (analysis_context, evidence_context, fit_messages, encoded, reading_source_spans,
            workflow_packing_version, CONTEXT_PACKING_VERSION)
        located_spans=reading_source_spans(technical_reading,evidence_list,analysis_workflow)
        packing_version=workflow_packing_version(analysis_workflow) if analysis_workflow else CONTEXT_PACKING_VERSION
        from app.research_judgments import judgment_context,handoff_spans
        if research_judgments:
            research_judgments={'records':judgment_context(research_judgments,200_000,evidence=evidence_list)['records']}
        if research_judgments and research_judgments.get('records'):
            instructions=('\nUse the supplied research judgments as analytical candidates, not as verified source facts. '
                'Choose the few judgments that answer the original question; connect specific observations, explanation '
                'and implications. Where a choice is requested explain what it is preferable to and what would change '
                'that choice. Keep source conditions and test competing explanations where material. Do not mechanically '
                'reproduce the judgment schema, add confidence labels or invent an internal strategy. Main prose prioritizes '
                'the argument; detailed per-work inventory and complete setups belong in appendix. Every factual premise '
                'and inferential link remains subject to the same source audit.')
            system_prompt+=instructions
            for evidence_id,spans in handoff_spans({'records':research_judgments.get('records',[])},evidence_list).items():
                located_spans.setdefault(evidence_id,[]).extend(spans)
        complete_handoff=(organization_research or {}).get('research_handoff_policy')=='adrs-complete-evidence-handoff-v2'
        writing_groups={}
        if complete_handoff:
            metadata=(organization_findings or {}).get('publication_metadata') or {}
            # Select the sources of the actual deep-reading records before
            # choosing windows; located proofs alone cannot select a source.
            for card in (technical_reading or {}).get('cards',[]):
                output_id=card.get('output_id')
                ids=list((metadata.get(output_id) or {}).get('evidence_ids',[]))
                for statement in card.get('fields',{}).values():
                    if isinstance(statement,dict):
                        ids.extend(proof['evidence_id'] for proof in statement.get('proofs',[]) if proof.get('evidence_id'))
                if output_id and ids:writing_groups[output_id]=list(dict.fromkeys(ids))
        def build_messages(allowance):
            from app.research_context import publication_identity_handoff
            identities=publication_identity_handoff(organization_findings,evidence_list,
                max_bytes=max(0,int(allowance*.12))) if organization_findings else None
            identity_text=encoded(identities) if identities else ''
            judgments=judgment_context(research_judgments,int(allowance*.12)) if research_judgments and research_judgments.get('records') else None
            judgment_text=encoded(judgments) if judgments else ''
            selected_analysis, omitted = analysis_context(analysis, int(allowance*(.14 if is_deep_web else (.10 if judgments else .12))))
            evidence_budget_share = .64 if (is_deep_web and not judgments) else (.59 if judgments else .69)
            formatted_evidence, manifest = evidence_context(evidence_list, user_query,
                deep=bool(located_spans) or is_deep_web or module_mode and 'deep_dive' in organization_research['modules'],
                max_bytes=int(allowance * evidence_budget_share),
                located_spans=located_spans,packing_version=packing_version,acquired_only=acquired_only,
                required_groups=writing_groups or None,
                preferred_ids=list(dict.fromkeys(identifier for ids in writing_groups.values() for identifier in ids)) or None,
                max_sources=(min(85, max(35, scope_target_pages)) if is_deep_web else None),
                max_per_domain=(scope_max_per_domain if is_deep_web else None))
            stats = dict(computed_statistics) if computed_statistics else None
            if stats:
                stats['metric_registry'] = dict(stats['metric_registry'])
                while stats['metric_registry'] and len(encoded(stats).encode('utf-8')) > allowance*.07:
                    stats['metric_registry'].pop(next(reversed(stats['metric_registry'])))
                stats['omitted_metrics'] = len(computed_statistics['metric_registry'])-len(stats['metric_registry'])
            messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": f"""Research Topic: {user_query}

{dynamic_directives_block}

{research_method_context(skill_prompt or '',guidance=bool(getattr(self.request_budget,'skill_guidance',False))) if skill_prompt else ''}

Analyst's Analysis:
{untrusted_context('analyst_output', selected_analysis, limit=len(selected_analysis))}

{untrusted_context('publication_identity_source_openings',identity_text,limit=len(identity_text)) if identity_text else ''}

{untrusted_context('research_judgments',judgment_text,limit=len(judgment_text)) if judgment_text else ''}

{untrusted_context('computed_statistics', encoded(stats), limit=len(encoded(stats))) if stats else ''}

Evidence Sources:
{untrusted_context('external_evidence', formatted_evidence, limit=len(formatted_evidence))}

{citation_note}

{'Return the exact JSON module contract from the system prompt, in Chinese, with only selected modules and numeric citation arrays.' if module_mode else ('请以结构清晰、可读性强的中文 Markdown 输出完整研究报告（合理运用加粗、要点列表、对比表格和引用块），每个事实陈述必须带 [citation:N] 引用。' if is_zh_report else 'Generate the complete research report in clean English Markdown (using headings, bold emphasis, bullet lists, tables, and callouts where helpful). Every factual claim must include [citation:N].')}"""
            },
            ]
            manifest['omitted_analysis_blocks'] = omitted
            if complete_handoff:
                selected_ids={row['evidence_id'] for row in manifest.get('sources',[])}
                manifest['required_work_sources']=writing_groups
                manifest['unrepresented_required_works']=[work for work,ids in writing_groups.items()
                    if not selected_ids.intersection(ids)]
                manifest['coverage_semantics']='source_selected_not_complete_conditions_or_reader_quality'
            if identities:manifest['publication_identity']={
                'selected_output_ids':[row['output_id'] for row in identities['records']],
                'omitted_output_ids':identities['omitted_output_ids']}
            if judgments:manifest['research_judgments']={'selected_ids':[row['judgment_id'] for row in judgments['records']],
                'omitted_ids':judgments['omitted_judgment_ids'],'semantic_support':'requires_final_report_audit'}
            manifest['omitted_metrics'] = stats.get('omitted_metrics', 0) if stats else 0
            return messages, manifest
        if long_form:
            messages = []
            self.last_context_manifest = {}
        elif complete_handoff and module_mode:
            messages=[]
            self.last_context_manifest={'version':'adrs-section-composition-v1','sources':[]}
        else:
            messages, self.last_context_manifest = fit_messages(build_messages, self.request_budget, 'report',
                output_tokens, max_bytes=(140000 if is_deep_web else 60000),
                request_extra={'response_format': {'type': 'json_object'}} if module_mode else None)

        try:
            chunks: list[str] = []
            active_model = self.model
            finish_reason = None

            def consume(stream: Any) -> None:
                nonlocal finish_reason
                for event in stream:
                    if not event.choices:
                        continue
                    finish_reason = getattr(event.choices[0],'finish_reason',None) or finish_reason
                    delta = event.choices[0].delta.content or ""
                    if not delta:
                        continue
                    chunks.append(delta)
                    if on_chunk and not module_mode:
                        on_chunk(delta)

            def request_content(client,request):
                nonlocal finish_reason
                if not module_mode:
                    consume(client.chat.completions.create(**request,stream=True));return
                # Structured reports are published only after audit. Native
                # non-streaming responses retain complete JSON plus usage and
                # avoid a second, unobserved chunked-stream failure boundary.
                for attempt in range(2):
                    try:
                        response=client.chat.completions.create(**request,stream=False)
                        break
                    except (httpx.TransportError,APIConnectionError,APITimeoutError):
                        if attempt:raise
                        from app.llm_budget import request_token_bound
                        required=request_token_bound(request['messages'],
                            **({'response_format':request['response_format']} if request.get('response_format') else {}))+request['max_tokens']
                        deadline = self.request_budget.call_deadline('report')
                        if (self.request_budget.available('report')<required
                                or (deadline is not None and time.monotonic()>=deadline)):raise
                        self.recovery_events.append({'phase':'report','kind':'transport',
                            'attempt':attempt+1,'action':'retry_complete_structured_response',
                            'previous_unknown_usage_retained':True})
                choice=response.choices[0] if response.choices else None
                finish_reason=getattr(choice,'finish_reason',None)
                content=(choice.message.content or '') if choice else ''
                chunks.append(content)
                self.last_partial_response=''.join(chunks)
                if finish_reason=='stop':self.retain_candidate(content)

            try:
                if long_form:
                    from app.long_report import write_long_report

                    def save_reading(raw, section_id, context):
                        # Only store this batch's locators. The final manifest
                        # is assembled afresh from authorized materials on resume.
                        overall = self.last_context_manifest
                        self.last_context_manifest = context
                        try:
                            self.retain_candidate(raw,stage='writing_section:'+section_id)
                        finally:
                            self.last_context_manifest = overall

                    editorial = {}
                    window = ((query_understanding or {}).get('slots') or {}).get('time_window')
                    if isinstance(window, dict) and window:
                        editorial['review_window'] = {k: window.get(k) for k in ('start_date', 'end_date')}
                    if computed_statistics:
                        editorial['computed_statistics'] = computed_statistics
                    if research_judgments and research_judgments.get('records'):
                        editorial['judgments'] = judgment_context(research_judgments,6000)
                    if report_hints:
                        editorial['method_hints'] = report_hints
                    method = research_method_context(skill_prompt,
                        guidance=bool(getattr(self.request_budget,'skill_guidance',False))) if skill_prompt else None
                    raw = write_long_report(question=user_query,analysis=analysis,evidence=evidence_list,
                        system=system_prompt,client=active_client,model=active_model,budget=self.request_budget,
                        located_spans=located_spans,retained=retained_sections,on_section=save_reading,
                        manifest=self.last_context_manifest,editor_context=editorial,method=method,
                        crawl_telemetry=effective_crawl_telemetry,scope_contract=scope_contract,
                        visual_directives=visual_directives)
                    chunks.append(raw)
                    finish_reason='stop'
                    self._emit_fallback_chunks(raw,on_chunk)
                elif retained_draft and module_mode:
                    if retained_model and retained_model!=active_model:
                        raise TokenBudgetExceeded('report_candidate_model_changed')
                    # The protected continuation binds the original full draft
                    # to its current evidence. Revalidate it before audit; do
                    # not pay to regenerate a report already received.
                    chunks.append(retained_draft);finish_reason='stop'
                elif complete_handoff and module_mode:
                    from app.report_composition import compose_sections
                    def retain_section(raw,section_id,context):
                        self.last_partial_response=raw
                        self.last_context_manifest={**context,'version':'adrs-section-composition-v1',
                            'section_id':section_id,'sources':[{'evidence_id':row['evidence_id'],
                                'citation_id':'citation:'+str(row['citation']),
                                'excerpts':[{'start':part['start'],'end':part['end']} for part in row['excerpts']]}
                                for row in context.get('sources',[])]}
                        self.retain_candidate(raw,stage='writing_section:'+section_id)
                    raw,manifest=compose_sections(question=user_query,analysis=analysis,
                        configuration=organization_research,findings=organization_findings,evidence=evidence_list,
                        statistics=computed_statistics,system_prompt=system_prompt,client=active_client,
                        model=active_model,budget=self.request_budget,on_section=retain_section,
                        retained_sections=retained_sections,retained_requests=retained_requests)
                    self.last_context_manifest=manifest
                    chunks.append(raw);finish_reason='stop'
                    self.retain_candidate(raw)
                else:
                    request_content(active_client,dict(model=active_model,messages=messages,temperature=0.3,
                        max_tokens=output_tokens,**({'response_format':{'type':'json_object'}} if module_mode else {})))
            except Exception as primary_error:
                if isinstance(primary_error,TokenBudgetExceeded):
                    raise
                if long_form or (complete_handoff and module_mode):raise
                if chunks:
                    raise StreamInterruptedError(
                        "primary_llm_stream_interrupted_after_output"
                    ) from primary_error
                fallback = self.routed_fallback if hasattr(self,'routed_fallback') else create_fallback_llm_client()
                if fallback is None:
                    raise
                fallback_client, active_model = fallback
                self._client=fallback_client
                self.model=active_model
                fallback_client = budgeted_client(fallback_client,self.request_budget,'report')
                if skill_prompt:fallback_client=skill_context_client(fallback_client)
                logger.warning("Primary report stream failed before output; using fallback: %s", type(primary_error).__name__)
                request_content(fallback_client,dict(model=active_model,messages=messages,temperature=0.3,
                    max_tokens=output_tokens,**({'response_format':{'type':'json_object'}} if module_mode else {})))

            content = "".join(chunks).strip()
            # A later correction can be refused before dispatch. Keep this
            # actual response already, rather than losing it at that boundary.
            self.last_partial_response = ''.join(chunks)
            if finish_reason == 'length':
                raise TokenBudgetExceeded('model_output_limit')
            if module_mode:
                from app.organization_purpose import normalize_report_envelope
                normalized_raw,normalizations=normalize_report_envelope(content,organization_research['modules'],len(citations),
                    configuration=organization_research)
                content=normalized_raw
                content, self.last_module_report = assemble_module_report(content, organization_research, len(citations),
                    statistics=organization_statistics,allowed_citations=allowed_citations,publication_titles=publication_titles)
                if normalizations:self.last_module_report['envelope_normalizations']=normalizations
                if retained_record is not None:
                    # The root already checked task/input bindings. Restore
                    # spent opportunities before any repair or checkpoint,
                    # without transferring an earlier quality approval.
                    from app.report_content_units import reconcile as reconcile_content_units
                    try:
                        if (not retained_draft or retained_record.get('raw_model_response')!=retained_draft
                                or self.last_module_report.get('issues')
                                or retained_record.get('reading_structure')!=self.last_module_report.get('reading_structure')):
                            raise ValueError('retained_report_record_changed')
                        reconcile_content_units(retained_record,self.last_module_report)
                    except ValueError as error:
                        self.last_module_report=deepcopy(retained_record)
                        structure=retained_record['reading_structure']
                        self.last_draft=structure['main_markdown']+(
                            '\n\n'+structure['appendix_markdown'] if structure.get('appendix_markdown') else '')
                        raise TokenBudgetExceeded('report_candidate_record_changed') from error
                    self.last_module_report['raw_model_response']=retained_record['raw_model_response']
                    for key in ('repair_rounds','reader_repair_rounds','structural_revision_attempted','reader_revision','editorial_request_binding'):
                        if key in retained_record:self.last_module_report[key]=deepcopy(retained_record[key])
                    from app.report_revision import fact_repair_review_options
                    if fact_repair_review_options(self.last_module_report,organization_research) and retained_record.get('source_audit_context'):
                        self.last_module_report['source_audit_context']=deepcopy(retained_record['source_audit_context'])
                if self.last_module_report['issues']:
                    # Section composition still needs the existing bounded
                    # whole-report contract correction after assembly.
                    first_record = self.last_module_report
                    first_raw = normalized_raw
                    from app.research_context import encoded
                    rejected = first_record['rejected_paragraphs']
                    text_repair_reasons = {'unbound_sample_aggregate', 'unbound_source_aggregate',
                        'unbound_sample_ratio', 'unknown_statistical_metric', 'statistics_snapshot_unavailable',
                        'invalid_statistical_placeholder', 'statistical_population_mismatch',
                        'statistical_measure_mismatch', 'duplicate_percentage_unit'}
                    local_repair = (bool(rejected) and not first_record['validation_errors']
                        and all(row['reason'] in text_repair_reasons for row in rejected))
                    repair_context = encoded({'draft': None if local_repair else first_raw, 'issues': first_record['issues'],
                        'validation_errors': first_record['validation_errors'],
                        'rejected_paragraphs': [{'paragraph_id':f'rejected:{index+1}', **row} for index,row in enumerate(rejected)], 'computed_statistics': computed_statistics})
                    repair_shape = ('Return JSON {"repairs":[{"paragraph_id":"rejected:1","text":"corrected prose"}]}. '
                        'Return exactly one text for each supplied paragraph ID; no other fields.' if local_repair
                        else 'Return the complete corrected JSON, without commentary.')
                    repair_messages = [{'role': 'system', 'content': ('' if local_repair else instructions)+
                        '\nRepair only these contract errors. Preserve factual meaning, conditions and citation numbers. '
                        'Use supplied statistic placeholders for aggregates, or name the works without an aggregate count. '
                        'Do not introduce new claims. '+repair_shape},
                        {'role': 'user', 'content': untrusted_context('report_contract_repair', repair_context, limit=len(repair_context))}]
                    if local_repair:
                        from app.organization_purpose import paragraph_repair_messages
                        repair_messages = paragraph_repair_messages(rejected)
                    # Exactly one contract correction, on the same meter and
                    # original deadline. No transport retry or fresh root.
                    from app.model_routing import prepare_capability_upgrade
                    from app.llm_budget import request_token_bound
                    if prepare_capability_upgrade(self,'report','format_failure',evidence_present=bool(evidence_list),
                            details={'validation_errors':first_record['validation_errors'],
                                'rejected_paragraph_count':len(rejected)},
                            required_tokens=request_token_bound(repair_messages,response_format={'type':'json_object'})+1024):
                        active_model=self.model
                    chunks = []; finish_reason = None
                    request_content(self.client,dict(model=active_model,messages=repair_messages,
                        temperature=0,max_tokens=output_tokens,response_format={'type':'json_object'}))
                    if finish_reason == 'length':
                        raise TokenBudgetExceeded('model_output_limit')
                    repaired_raw = ''.join(chunks)
                    if local_repair:
                        corrections = json.loads(repaired_raw).get('repairs', [])
                        expected = {f'rejected:{index+1}' for index in range(len(rejected))}
                        ids = [item.get('paragraph_id') for item in corrections]
                        if set(ids) != expected or len(ids) != len(expected):
                            raise ReportContractError('report_contract_invalid')
                        original = json.loads(first_raw.strip().removeprefix('```json').removesuffix('```').strip())
                        for index, row in enumerate(rejected):
                            text = next(item['text'] for item in corrections if item['paragraph_id'] == f'rejected:{index+1}')
                            targets = original.get('summary', []) if row['module_id'] == 'summary' else [paragraph
                                for module in original['modules'] if module['module_id'] == row['module_id']
                                for paragraph in [*module['paragraphs'], *module.get('appendix', [])]]
                            for paragraph in targets:
                                if paragraph == row['paragraph']:
                                    paragraph['text'] = text
                        repaired_raw = json.dumps(original, ensure_ascii=False)
                    content, self.last_module_report = assemble_module_report(repaired_raw, organization_research,
                        len(citations), statistics=organization_statistics,allowed_citations=allowed_citations,
                        publication_titles=publication_titles)
                    from app.report_content_units import reconcile as reconcile_content_units
                    reconcile_content_units(first_record,self.last_module_report)
                    self.last_module_report['repair_history'] = [first_record]
                if self.last_module_report['issues']:
                    self.last_partial_response = self.last_module_report.get('raw_model_response') or ''.join(chunks)
                    self.last_draft = content
                    raise ReportContractError('report_contract_invalid')
            elif not content:
                content = self._fallback_report(user_query, evidence_list, citations)
                self._emit_fallback_chunks(content, on_chunk)

            # Canonicalize standard [N] citations into [citation:N] before audit and delivery (RET-13)
            from app.claim_verification import canonicalize_report_citations
            content = canonicalize_report_citations(content)
            self.last_draft = content
            if self.last_module_report:
                self.retain_candidate(self.last_module_report['raw_model_response'],content=content,
                    record=self.last_module_report,stage='assembled_before_audit')
            from app.claim_verification import module_paragraph_kinds, module_scope_layout, research_method_context as audit_method_context
            method_context = audit_method_context(user_query, organization_research, evidence_list) if module_mode else None
            bound_statistics=[]
            if self.last_module_report:
                paragraphs=[*self.last_module_report.get('summary',[]), *[paragraph
                    for module in self.last_module_report['modules']
                    for paragraph in [*module['paragraphs'],*module.get('appendix',[])]]]
                bound_statistics=[{'rendered_paragraph':paragraph['rendered_text'],**binding}
                    for paragraph in paragraphs for binding in paragraph.get('statistic_bindings',[])]
            audit_options=self._fact_audit_options(organization_research,organization_findings)
            if long_form and self.last_context_manifest.get('synthesis_requirements'):
                audit_options['synthesis_requirements'] = self.last_context_manifest['synthesis_requirements']
            from app.report_revision import fact_repair_review_options
            comparison=fact_repair_review_options(self.last_module_report,organization_research)
            if comparison:comparison['paragraph_source_context']=(self.last_module_report or {}).get('source_audit_context')
            def review_draft(draft):
                return audit_report(draft, evidence_list,
                    client=budgeted_client(self.client,self.request_budget,'audit'), model=active_model,
                    token_budget=self.request_budget.available("audit"), deadline=verification_deadline,bound_statistics=bound_statistics,
                    paragraph_kinds=module_paragraph_kinds(self.last_module_report), task_context=method_context,
                    scope_layout=module_scope_layout(self.last_module_report),
                    source_spans=located_spans,review_scope=(organization_research or {}).get('claim_review_scope'),
                    **comparison,**audit_options)

            self.last_audit = review_draft(content)
            # Module reports have their own structured repair + re-audit below.
            # Never mutate their markdown independently of the module record.
            unresolved = {"missing_citation", "invalid_citation", "unsupported", "contradicted", "unverifiable"}
            numeric = self.last_audit.get("numeric_audit") or {}
            # Long reports go directly to passage-grounded revision below.
            # A hedge or a numerically close value cannot establish support.
            if (not module_mode and not long_form and evidence_list and not self.last_audit.get("audit_incomplete")
                    and (numeric.get("mismatch_count") or any(
                        row.get("status") in unresolved or row.get("model_verdict") in unresolved
                        for row in self.last_audit.get("claims", [])))):
                candidate, repairs = surgical_repair_unverified_claims(
                    content, self.last_audit, evidence_list, numeric_audit=numeric)
                if candidate != content and repairs.get("repaired_count"):
                    content = self.last_draft = candidate
                    self.last_audit = review_draft(content)
                    self.last_audit["surgical_repairs"] = repairs
            if self.last_module_report is not None:
                from app.report_revision import revise_report_claims
                def upgrade_correction(trigger,details,required_tokens):
                    from app.model_routing import prepare_capability_upgrade
                    if prepare_capability_upgrade(self,'report',trigger,evidence_present=bool(evidence_list),
                            details=details,required_tokens=required_tokens):
                        return self.client,self.model
                    return None
                def retain_correction(draft,record,audit):
                    self.last_draft=draft
                    self.last_module_report=record
                    self.last_audit=audit
                    self.retain_candidate(record['raw_model_response'],content=draft,record=record,
                        stage='claim_revision_round_recorded')
                content,self.last_module_report,self.last_audit=revise_report_claims(content,self.last_module_report,self.last_audit,
                    configuration=organization_research,statistics=organization_statistics,evidence=evidence_list,
                    client=self.client,model=active_model,budget=self.request_budget,deadline=verification_deadline,
                    citation_count=len(citations),upgrade_callback=upgrade_correction, task_context=method_context,
                    source_spans=located_spans,on_round=retain_correction,on_event=self.recovery_events.append,
                    on_candidate=self.retain_candidate,audit_options=audit_options,findings=organization_findings,
                    retained_requests=retained_requests)
                self.last_audit['module_contract'] = self.last_module_report
                self._emit_fallback_chunks(content,on_chunk)
            elif (not module_mode and evidence_list and (long_form or self.last_audit.get('needs_review'))
                  and not self.last_audit.get('audit_incomplete')):
                from app.publication_revision import revise_publication_report
                content, self.last_audit = revise_publication_report(
                    content, self.last_audit, evidence=evidence_list, client=self.client,
                    model=active_model, budget=self.request_budget, deadline=verification_deadline,
                    source_spans=located_spans)
                content = canonicalize_report_citations(content)
                self.last_draft = content
            # Append references section filtered to actually cited sources with rich bibliographic metadata
            used_cit_nums = report_cited_ids(content)
            self.last_crawl_summary = compute_crawl_coverage_summary(
                evidence_list,
                effective_crawl_telemetry,
                cited_ids=used_cit_nums,
            )
            if isinstance(self.last_context_manifest, dict):
                self.last_context_manifest['crawl_summary'] = self.last_crawl_summary
            if isinstance(self.last_audit, dict):
                self.last_audit['crawl_summary'] = self.last_crawl_summary
            ref_list = self._build_reference_list(citations, used_ids=used_cit_nums)
            if long_form and self.last_context_manifest is not None:
                from app.query_understanding import identity
                self.last_context_manifest.update(editor_identity=identity(content), editor_length=len(content),
                                                  cited_sources=sorted(used_cit_nums))
            audited_body = content
            if long_form or ("## References" not in content and "## 参考" not in content):
                ref_heading = "## 参考文献" if is_zh_report else "## References"
                references_block = f"\n\n---\n\n{ref_heading}\n\n{ref_list}"
                content += references_block
                if on_chunk:
                    on_chunk(references_block)
            _bind_bibliography(self.last_audit, audited_body, content)

            self.last_usage = self.request_budget.usage()

            logger.info(f"Report: generated {len(content)} chars, {len(citations)} citations")
            return content, citations

        except ReportContractError:
            self.last_usage = self.request_budget.usage()
            raise
        except TokenBudgetExceeded:
            self.last_usage = self.request_budget.usage()
            if chunks:self.last_partial_response = ''.join(chunks)
            if not module_mode:self.last_draft = self.last_partial_response
            raise
        except StreamInterruptedError:
            # Do not replace a partially emitted report with a second model's
            # response; the workflow must mark this as recoverable instead.
            self.last_usage = self.request_budget.usage()
            if chunks:self.last_partial_response = ''.join(chunks)
            raise
        except InternalServerError as error:
            if not long_form:
                raise
            self.last_usage=self.request_budget.usage()
            if chunks:self.last_partial_response=''.join(chunks)
            raise StreamInterruptedError('long_report_provider_unavailable') from error
        except (httpx.TransportError,APIConnectionError,APITimeoutError) as error:
            self.last_usage=self.request_budget.usage()
            if chunks:self.last_partial_response=''.join(chunks)
            raise StreamInterruptedError('report_transport_interrupted') from error
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError) as e:
            logger.error(f"Report generation error: {e}")
            if long_form:
                self.last_usage = self.request_budget.usage()
                raise ReportContractError('long_report_generation_failed') from e
            self.last_usage = None
            if module_mode:
                fallback, self.last_module_report = assemble_module_report('', organization_research, len(citations), statistics=organization_statistics,allowed_citations=allowed_citations)
                self.last_partial_response = ''.join(chunks)
                self.last_usage = self.request_budget.usage()
                raise ReportContractError('report_generation_failed') from e
            else:
                fallback = self._fallback_report(user_query, evidence_list, citations)
            # A generation failure cannot become a successful verification.
            self.last_audit = audit_report(fallback, evidence_list, client=None, model=self.model, max_claims=0)
            self._emit_fallback_chunks(fallback, on_chunk)
            return fallback, citations

    def resume_audit(self, *, user_query: str, evidence_list: list[Evidence],
                     saved_report: str, saved_citations: list[dict], saved_audit: dict,
                     module_report: dict, organization_research: dict,
                     organization_statistics: dict | None, technical_reading: dict | None,
                     analysis_workflow: dict | None, report_context: dict | None,
                     writing_plan: dict | None,reader_revision:bool=False,reader_progress_resume:bool=False,
                     organization_findings:dict|None=None,supported_finalization:bool=False,
                     audit_unit_frontier:str|None=None,proposal_reassessment:bool=False,
                     pending_excerpt_window:int|None=None,retained_requests=()) -> tuple[str, list[Citation]]:
        """Resume a retained audit or revise a bound long report rejected at its quality gate."""
        from app.claim_verification import module_paragraph_kinds, module_scope_layout, research_method_context
        from app.research_context import reading_source_spans
        from app.recovery_policy import REPORT_REPAIR_CONTINUATION_POLICIES
        from app.report_revision import revise_report_claims

        self.last_audit=deepcopy(saved_audit)
        self.last_module_report=deepcopy(module_report)
        self.last_context_manifest=deepcopy(report_context or {})
        self.last_writing_plan=deepcopy(writing_plan or {})
        self.last_draft=saved_report
        from app.long_report import POLICY as LONG_POLICY
        from app.research_delivery import DATE_MARKER_POLICY, LEGACY_DATE_MARKER_POLICY
        long_report = self.last_context_manifest.get('version') == LONG_POLICY and not module_report
        policy = self.last_context_manifest.get('date_marker_policy')
        self.last_citations = []
        # Pre-versioned long reports may use an older date extractor. Rebuild
        # the whole list under one policy. Never mix markers or copy saved fields.
        date_versions = (DATE_MARKER_POLICY, LEGACY_DATE_MARKER_POLICY, 'index-v1', 'none')
        policies = date_versions if (
            long_report and 'date_marker_policy' not in self.last_context_manifest
        ) else (policy or DATE_MARKER_POLICY,)
        for version in policies:
            if version not in date_versions:
                raise TokenBudgetExceeded('audit_resume_citations_changed')
            citations = self._build_citations(evidence_list, date_policy=version)
            if [item.model_dump() for item in citations] == saved_citations:
                self.last_citations = citations
                break
        else:
            raise TokenBudgetExceeded('audit_resume_citations_changed')
        if long_report:
            self.last_context_manifest['date_marker_policy'] = version
            from app.query_understanding import identity
            from app.research_delivery import report_digest
            content = saved_report[:self.last_context_manifest.get('editor_length',0)]
            refs = self._build_reference_list(citations, used_ids=report_cited_ids(content))
            expected = {content + '\n\n---\n\n## ' + title + '\n\n' + refs for title in ('References', '参考文献')}
            if (identity(content) != self.last_context_manifest.get('editor_identity') or saved_report not in expected
                    or reader_revision or supported_finalization
                    or (not self.quality_revision and not saved_audit.get('audit_incomplete'))):
                raise TokenBudgetExceeded('audit_resume_report_changed')
            if self.quality_revision and (
                    organization_research or saved_audit.get('needs_review') is not True
                    or saved_audit.get('audit_incomplete') or saved_audit.get('budget_incomplete')
                    or saved_audit.get('body_sha256') != report_digest(content)
                    or saved_audit.get('report_sha256') != report_digest(saved_report)):
                raise TokenBudgetExceeded('audit_resume_report_changed')
            active = self.client
            if self.model != saved_audit.get('audit_model'):
                raise TokenBudgetExceeded('audit_resume_model_changed')
            self.last_module_report = None
            if self.quality_revision:
                from app.publication_revision import revise_publication_report
                title = '参考文献' if saved_report[len(content):].startswith('\n\n---\n\n## 参考文献') else 'References'
                content, self.last_audit = revise_publication_report(
                    content, self.last_audit, evidence=evidence_list, client=active, model=self.model,
                    budget=self.request_budget, deadline=self.request_budget.deadline,
                    source_spans=self.last_context_manifest['review_spans'], clarification=self.owner_clarification)
                used = report_cited_ids(content)
                self.last_draft = content
                self.last_crawl_summary = compute_crawl_coverage_summary(
                    evidence_list, self.crawl_telemetry, cited_ids=used)
                self.last_context_manifest.update(editor_identity=identity(content), editor_length=len(content),
                                                  cited_sources=sorted(used), crawl_summary=self.last_crawl_summary)
                self.last_audit['crawl_summary'] = self.last_crawl_summary
                published = content + f'\n\n---\n\n## {title}\n\n' + self._build_reference_list(citations, used_ids=used)
                _bind_bibliography(self.last_audit, content, published)
                self.last_usage = self.request_budget.usage()
                return published, citations
            try:
                self.last_audit = audit_report(content,evidence_list,
                    client=budgeted_client(active,self.request_budget,'audit'), model=self.model,
                    token_budget=self.request_budget.available('audit'), deadline=self.request_budget.deadline,
                    previous_audit=saved_audit, resume_judged=True,
                    synthesis_requirements=self.last_context_manifest.get('synthesis_requirements'),
                    source_spans=self.last_context_manifest['review_spans'])
            except ValueError as error:
                raise TokenBudgetExceeded('audit_resume_judgment_binding_changed') from error
            self.last_usage = self.request_budget.usage()
            _bind_bibliography(self.last_audit, content, saved_report)
            return saved_report,citations
        structure=(self.last_module_report or {}).get('reading_structure') or {}
        main,appendix=structure.get('main_markdown'),structure.get('appendix_markdown')
        if not isinstance(main,str) or not isinstance(appendix,str):
            raise TokenBudgetExceeded('audit_resume_report_changed')
        content=main+('\n\n'+appendix if appendix else '')
        reference_title = '参考文献' if '\n\n---\n\n## 参考文献\n\n' in saved_report else 'References'
        expected = content
        if '## References' not in content and '## 参考' not in content:
            expected += f'\n\n---\n\n## {reference_title}\n\n' + self._build_reference_list(
                citations, used_ids=report_cited_ids(content))
        from app.query_understanding import identity
        editorial=(organization_findings or {}).get('editorial_request') or {}
        retained_candidate_body=(reader_revision and editorial.get('authority')=='explicit_owner_refinement'
            and editorial.get('source_report_identity')==identity(saved_report) and saved_report==content)
        if reader_progress_resume and saved_report == content:
            retained_candidate_body = True
        if saved_report!=expected and not retained_candidate_body:
            raise TokenBudgetExceeded('audit_resume_report_changed')

        active_client=self.client  # Select the authorized route before checking the model.
        active_model=self.model
        audit_options=self._fact_audit_options(organization_research,organization_findings)
        if saved_audit.get('audit_model')!=active_model:
            raise TokenBudgetExceeded('audit_resume_model_changed')
        paragraphs=[*self.last_module_report.get('summary',[]), *[paragraph
            for module in self.last_module_report['modules']
            for paragraph in [*module['paragraphs'],*module.get('appendix',[])]]]
        bound_statistics=[{'rendered_paragraph':paragraph['rendered_text'],**binding}
            for paragraph in paragraphs for binding in paragraph.get('statistic_bindings',[])]
        method_context=research_method_context(user_query,organization_research,evidence_list)
        located_spans=reading_source_spans(technical_reading,evidence_list,analysis_workflow)
        if reader_revision or supported_finalization:
            from app.report_revision import revise_reader_report,finalize_supported_report
            from app.organization_deep_dive import task_reading_progress
            self._last_revision_candidate=None
            try:
                revision=finalize_supported_report if supported_finalization else revise_reader_report
                content,self.last_module_report,self.last_audit=revision(content,self.last_module_report,
                    self.last_audit,**({} if supported_finalization else {'question':user_query,'findings':organization_findings,
                        'reader_options':{'retained_requests':retained_requests,
                            'retained_reviews':((organization_findings or {}).get('reader_quality'),self.last_audit.get('reader_quality')),
                            'reading_progress':task_reading_progress(analysis_workflow,configuration=organization_research,
                                evidence=[row.model_dump(mode='json') for row in evidence_list]),
                            'on_progress':self.retain_reader_quality if self.on_candidate else None}}),
                    configuration=organization_research,statistics=organization_statistics,evidence=evidence_list,
                    client=active_client,model=active_model,budget=self.request_budget,deadline=self.request_budget.deadline,
                    source_spans=located_spans,task_context=method_context,on_candidate=self.retain_candidate,audit_options=audit_options)
                self.last_draft=content
            except TokenBudgetExceeded:raise
            except (ValueError,TypeError,KeyError,AttributeError) as error:
                candidate=getattr(self,'_last_revision_candidate',None)
                request=(candidate or {}).get('revision_request') or {}
                if request.get('status')=='response_received' and request.get('finish_reason')=='stop':
                    # Only a diagnosed contract failure authorizes a bounded
                    # format correction; merely resuming never starts one.
                    self.retain_candidate(candidate['raw_model_response'],stage=candidate['stage'],
                        revision_request={**request,'contract_error':str(error)[:1200]})
                raise TokenBudgetExceeded('reader_revision_contract_invalid') from error
        try:
            if audit_unit_frontier:
                from app.claim_verification import extract_claims
                from app.query_understanding import identity
                units=[{'text':row['text'],'citation_ids':row['citation_ids']} for row in extract_claims(content)]
                if identity(units)!=audit_unit_frontier:raise ValueError('audit_unit_frontier_changed')
            reuse_current_fact_audit = (reader_progress_resume
                and (saved_audit.get('module_contract') or {}).get('raw_model_response') == module_report.get('raw_model_response')
                and not saved_audit.get('needs_review', True) and not saved_audit.get('audit_incomplete')
                and not saved_audit.get('budget_incomplete'))
            from app.report_revision import fact_repair_review_options
            if not (reader_revision or supported_finalization or reuse_current_fact_audit):self.last_audit=audit_report(content,evidence_list,
                client=budgeted_client(active_client,self.request_budget,'audit'),model=active_model,
                token_budget=self.request_budget.available('audit'),deadline=self.request_budget.deadline,
                bound_statistics=bound_statistics,paragraph_kinds=module_paragraph_kinds(self.last_module_report),
                scope_layout=module_scope_layout(self.last_module_report),
                task_context=method_context,previous_audit=saved_audit,source_spans=located_spans,
                paragraph_source_context=(self.last_module_report or {}).get('source_audit_context'),
                proposal_reassessment=proposal_reassessment,
                pending_excerpt_window=pending_excerpt_window,
                review_scope=(self.last_module_report or {}).get('claim_review_scope')
                    or (organization_research or {}).get('claim_review_scope'),
                resume_judged=not bool(audit_unit_frontier or proposal_reassessment),
                **fact_repair_review_options(self.last_module_report,organization_research),**audit_options)
        except ValueError as error:
            raise TokenBudgetExceeded('audit_resume_judgment_binding_changed') from error

        def upgrade_correction(trigger,details,required_tokens):
            from app.model_routing import prepare_capability_upgrade
            if prepare_capability_upgrade(self,'report',trigger,evidence_present=bool(evidence_list),
                    details=details,required_tokens=required_tokens):
                return self.client,self.model
            return None
        def retain_correction(draft,record,audit):
            self.last_draft=draft
            self.last_module_report=record
            self.last_audit=audit
            self.retain_candidate(record['raw_model_response'],content=draft,record=record,
                stage='claim_revision_round_recorded')
        shared_repair=((organization_research or {}).get('report_repair_progress_policy')
            in REPORT_REPAIR_CONTINUATION_POLICIES)
        legacy_reader_attempt=(reader_revision and (self.last_audit.get('revision_attempt') or {}).get('attempted')
            and not shared_repair)
        if not legacy_reader_attempt:
            content,self.last_module_report,self.last_audit=revise_report_claims(content,self.last_module_report,self.last_audit,
                configuration=organization_research,statistics=organization_statistics,evidence=evidence_list,
                client=self.client,model=active_model,budget=self.request_budget,deadline=self.request_budget.deadline,
                citation_count=len(citations),upgrade_callback=upgrade_correction,task_context=method_context,
                source_spans=located_spans,on_round=retain_correction,on_event=self.recovery_events.append,
                on_candidate=self.retain_candidate,audit_options=audit_options,findings=organization_findings,
                retained_requests=retained_requests)
        self.last_audit['module_contract']=self.last_module_report
        audited_body = content
        if '## References' not in content and '## 参考' not in content:
            content += f'\n\n---\n\n## {reference_title}\n\n' + self._build_reference_list(
                citations, used_ids=report_cited_ids(content))
        _bind_bibliography(self.last_audit, audited_body, content)
        self.last_draft=content
        self.last_usage=self.request_budget.usage()
        return content,citations

    def _build_citations(self, evidence_list: list[Evidence], *, date_policy: str | None = None) -> list[Citation]:
        """Build a stable citation list from collected evidence."""
        from app.disclosure import projection
        from app.research_delivery import LEGACY_DATE_MARKER_POLICY, source_date_marker
        citations: list[Citation] = []
        leads = publication_leads(evidence_list)
        names = publication_titles(evidence_list)
        for i, ev in enumerate(evidence_list, 1):
            view=projection({'source_url':ev.source_url or '', 'source_title':names.get(ev.evidence_id) or ev.source_title or f'Source {i}',
                'extracted_evidence':ev.content})
            marker = (None if date_policy == 'none' else
                      source_date_marker(ev, include_publication=date_policy != 'index-v1',
                                         include_document_dates=date_policy != LEGACY_DATE_MARKER_POLICY))
            citations.append(Citation(
                citation_id=f"citation:{i}",
                source_url=view['source_url'],
                source_title=view['source_title'],
                source_type=ev.source_type,
                extracted_evidence=view['extracted_evidence'][:300],
                relevance_score=0.5,
                locator={'evidence_id':ev.evidence_id,'start':0,'end':min(len(ev.content),300),
                    **({'discovery_only': True} if i in leads else {}),
                    **({'date_marker': marker} if marker else {}),
                    'offset_unit':'task_retained_evidence_character','source_type':ev.source_type,
                    'source_document_id':(ev.acquisition or {}).get('source_document_id'),
                    'parse_version_id':(ev.acquisition or {}).get('parse_version_id'),
                    'chunk_reference':(ev.acquisition or {}).get('chunk_reference'),
                    'returned_span':(ev.acquisition or {}).get('returned_span'),
                    'authors':(ev.acquisition or {}).get('authors'),
                    'year':(ev.acquisition or {}).get('year'),
                    'venue':(ev.acquisition or {}).get('venue'),
                    'doi':(ev.acquisition or {}).get('doi'),
                    'cited_by_count':(ev.acquisition or {}).get('cited_by_count'),
                    'coverage_kind':(ev.acquisition or {}).get('coverage') or (ev.acquisition or {}).get('coverage_kind'),
                    'semantics':'source_excerpt_locator_not_claim_verification'},
            ))
        return citations

    def _emit_fallback_chunks(
        self,
        content: str,
        on_chunk: Callable[[str], None] | None,
        chunk_size: int = 800,
    ) -> None:
        """Emit chunk events for fallback/non-streamed content."""
        if not on_chunk:
            return
        for start in range(0, len(content), chunk_size):
            on_chunk(content[start:start + chunk_size])

    def _locator_markdown(self,citations):
        located=[citation for citation in citations if citation.locator]
        if not located:return ''
        lines=['\n\n## 本次保留依据定位','位置指向本任务保留文字，不代表对应主张已完成语义审核；索引变化不替换该依据。',
            '| 引用 | 保留证据 | 起始字符 | 结束字符 |','| --- | --- | ---: | ---: |']
        for citation in located:
            locator=citation.locator
            evidence=str(locator.get('evidence_id','未知')).replace('|','\\|').replace('<','&lt;').replace('>','&gt;')
            lines.append(f"| {citation.citation_id} | {evidence} | {locator.get('start','未知')} | {locator.get('end','未知')} |")
        return '\n'.join(lines)+'\n'

    def _format_evidence(self, evidence_list: list[Evidence], citations: list[Citation]) -> str:
        """Format evidence with citation numbers."""
        lines = []
        for i, (ev, citation) in enumerate(zip(evidence_list[:20], citations[:20]), 1):
            source = f"{ev.source_title or 'Unknown'} - {ev.source_url}" if ev.source_url else (ev.source_title or "Unknown")
            lines.append(f"[{i}] {source}\nType: {ev.source_type}\n{ev.content[:300]}")
        return "\n\n".join(lines)

    def _build_reference_list(self, citations: list[Citation], *, used_ids: set[int] | None = None) -> str:
        """Build a clean academic bibliography filtered to cited sources with authors/year/venue/DOI."""
        if not citations:
            return "No citations available."

        refs = []
        for i, c in enumerate(citations, 1):
            loc = c.locator or {}
            if loc.get('discovery_only'):
                continue
            if used_ids is not None and i not in used_ids:
                continue
            title = c.source_title or "Untitled"
            url = c.source_url or ""
            authors = loc.get('authors')
            author_str = ", ".join(authors[:4]) + (" et al." if len(authors) > 4 else "") if isinstance(authors, list) and authors else ""
            year = loc.get('year')
            venue = loc.get('venue')
            doi = loc.get('doi')
            cov = loc.get('coverage_kind') or c.source_type or ""
            parts = []
            if author_str:
                parts.append(f"{author_str} ({year})" if year else author_str)
            elif year:
                parts.append(f"({year})")
            parts.append(f"**{title}**")
            if venue:
                parts.append(f"*{venue}*")
            link_target = doi or url
            if link_target:
                parts.append(link_target)
            if cov in {'full_text', 'abstract_and_metadata', 'knowledge_base'}:
                badge = {'full_text': 'Full-Text', 'abstract_and_metadata': 'Abstract', 'knowledge_base': 'KB'}[cov]
                parts.append(f"[{badge}]")
            refs.append(f"[{i}] " + ". ".join(parts))

        return "\n".join(refs) if refs else "No citations available."

    def attach_crawl_summary(
        self,
        report_view: dict[str, Any],
        evidence_list: list[Evidence] | None = None,
        crawl_telemetry: Any = None,
    ) -> dict[str, Any]:
        """Attach the computed crawl_summary onto a report_view dict for UI masthead rendering."""
        return attach_report_crawl_summary(
            report_view,
            evidence_list or [],
            crawl_telemetry if crawl_telemetry is not None else self.crawl_telemetry,
            existing_summary=self.last_crawl_summary,
        )

    def _citation_range_note(self, n: int) -> str:
        """Generate a note about available citations."""
        if n == 0:
            return "No evidence sources available."
        return f"Available citations: {n} sources (use [citation:1] through [citation:{n}] to reference them)"

    def _fallback_report(
        self,
        user_query: str,
        evidence_list: list[Evidence],
        citations: list[Citation],
    ) -> str:
        """Generate a minimal fallback report when LLM fails."""
        lines = [f"# {user_query}", "", "## 摘要", ""]
        leads = publication_leads(evidence_list)
        usable = [(i, ev) for i, ev in enumerate(evidence_list, 1) if i not in leads][:10]
        for i, ev in usable:
            lines.append(f"### 来源 {i}")
            lines.append(ev.content[:500])
            lines.append("")
        if citations:
            lines.append("## 参考资料")
            for i, _ in usable:
                if i > len(citations):
                    continue
                c = citations[i-1]
                title = c.source_title or "Untitled"
                url = c.source_url or ""
                lines.append(f"[{i}] {title} - {url}")
        return "\n".join(lines)
