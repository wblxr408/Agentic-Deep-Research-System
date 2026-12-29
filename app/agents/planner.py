"""
Planner Agent: decomposes user research queries into executable DAGs.

===============================================================
主题 2 - Research DAG Generation
===============================================================

Planner Agent 的核心职责是：用户查询 → DAGDefinition

- DAGDefinition 包含 PlanNode（节点）和 PlanEdge（边）
- 每个节点有 depends_on 依赖关系
- get_executable_order() 计算拓扑序
- 支持并行执行（parallel=True 的节点可同时执行）
- 消费冻结的 ExecutionScopeContract（小范围摸底 / 标准研究 / 深度全景 / 全网深潜）
  以及重规划时的 verification gaps（revision_focus / hallucinated_claims / conflicts）

===============================================================
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any
from openai import RateLimitError

from app.config import get_settings
from app.llm_budget import budgeted_client, skill_context_client, TokenBudgetExceeded, request_token_bound
from app.graph.source_policy import apply_source_policy
from app.graph.state import (
    DAGDefinition,
    PlanEdge,
    PlanNode,
    StepStatus,
)
from app.guardrails import (
    GuardrailDecision,
    TaskIntent,
    build_guardrail_decision,
    build_prompt_profile_message,
)
from app.llm_client import (
    call_chat_with_fallback,
    collect_usage_metrics,
    create_fallback_llm_client,
)
from app.security.prompt_security import untrusted_context, research_method_context

if TYPE_CHECKING:
    from openai import OpenAI

logger = logging.getLogger(__name__)


def _bind_declared_perspectives(dag: DAGDefinition) -> None:
    """Resolve spelling variants only against unique declarations in this model response."""
    def key(text: str) -> str:
        return re.sub(r"[\s_-]+", " ", text.strip().casefold())

    declared = {p.perspective_id for p in dag.perspectives}
    aliases: dict[str, set[str]] = {}
    for perspective in dag.perspectives:
        for name in (perspective.perspective_id, perspective.label):
            aliases.setdefault(key(name), set()).add(perspective.perspective_id)
    for node in dag.nodes:
        for index, ref in enumerate(node.perspective_ids):
            if ref in declared:
                continue
            matches = aliases.get(key(ref))
            if matches and len(matches) == 1:
                node.perspective_ids[index] = next(iter(matches))
    # Unresolved references and duplicate bindings remain validation failures.
    from app.research_perspectives import validate_perspectives
    validate_perspectives(dag.perspectives, dag.nodes)


class PlannerAgent:
    """Research DAG Generator."""

    SYSTEM_PROMPT = """You are an expert AI research planner specializing in DAG-based research planning.

## Your Task
Decompose research queries into a right-sized, executable Directed Acyclic Graph (DAG) of research steps strictly honoring the frozen Execution Scope Envelope.

## Core Concepts

### DAG Structure
- **Nodes**: Individual research steps, each representing a specific information need
- **Edges**: Dependencies between nodes (a node can only execute after its dependencies complete)
- **Parallel Execution**: Nodes with no dependencies between them can execute in parallel

### Node Types
Choose the appropriate agent for each step:
- `search`: Discovery queries, factual lookups, statistics, papers, official reports, news
- `browser`: Reading a SPECIFIC literal HTTP(S) URL only (NEVER put prose instructions or titles in a browser query!)
- `rag`: Optional retrieval from user-maintained internal documents; use only when Internal Documents is enabled. Do not assume background material or prior reports are indexed.
- `mcp`: Trusted external MCP tools behind policy proxy
- `analyst`: (auto-assigned) Synthesis and analysis after data collection

### Research Dimensions & Scope Discipline
Cover only the user's question, frozen scope, selected purpose and modules.
Use the smallest evidence collection plan that satisfies the frozen Execution Scope Envelope (`pilot` -> 2-4 focused nodes; `standard` -> 4-8 nodes; `comprehensive` -> 6-12 orthogonal multi-facet nodes; `deep_web` -> 8-16 orthogonal multi-facet search nodes across official docs, benchmarks, technical deep dives, academic papers, industry reports, engineering case studies, community critiques, and recent updates in ZH+EN).
Universities and laboratories can be studied independently. Market sizing, competitors, commercial products and cooperation recommendations are included only when requested. Do not impose a universal recent-news window on history.

## DAG Design Principles

1. **Granularity**: Each tool node is a bounded evidence operation, not an independent full research agent
2. **Independence**: Minimize dependencies to maximize parallelism
3. **Coverage**: Address the selected questions and identify missing evidence without inventing coverage
4. **Ordering**: Put factual lookups before deep analysis; use `search` to discover URLs, never invent URLs for `browser`
5. **Sources**: Public research uses search/browser by default. Internal retrieval supplements web evidence and must not gate search/browser. Never stop web research because internal documents return results.

## Response Format

Return a JSON object with the following structure:

```json
{
  "dag_name": "Brief name for this research DAG",
  "nodes": [
    {
      "node_id": "n1",
      "node_type": "search|browser|rag",
      "query": "Specific search query, or exact https://... URL for browser",
      "depends_on": [],
      "parallel": true
    }
  ],
  "edges": [
    {
      "from_node": "n1",
      "to_node": "n2",
      "edge_type": "sequential"
    }
  ]
}
```

## Example DAG

For query "分析 2025 年中国新能源汽车市场" with Internal Documents enabled:
```json
{
  "dag_name": "China EV Market Analysis 2025",
  "nodes": [
    {"node_id": "n1", "node_type": "search", "query": "2025年中国新能源汽车市场规模与销量统计", "depends_on": [], "parallel": true},
    {"node_id": "n2", "node_type": "search", "query": "2025年中国充电桩保有量及增长数据", "depends_on": [], "parallel": true},
    {"node_id": "n3", "node_type": "search", "query": "工信部 2025 新能源汽车产业年度报告 政策补贴", "depends_on": [], "parallel": true},
    {"node_id": "n4", "node_type": "rag", "query": "新能源汽车技术路线对比", "depends_on": [], "parallel": true}
  ],
  "edges": []
}
```

Note: The "analyst" node type is automatically added at the end by the system."""

    USER_TEMPLATE = """Research Topic: {query}

Generate a bounded evidence collection DAG for this question and its frozen contract.
Keep explicit entity, discipline, time, purpose, module, scale/scope, and source limits.
Use `search` for discovery, `browser` ONLY for a real HTTP(S) URL explicitly provided in the task, and `rag` only when enabled. A `browser` query is NEVER a prose instruction or placeholder URL.
Separate independent objects or questions when useful; retain real dependencies.
Do not add market, product, cooperation or recent-news tasks unless requested.
The root workflow owns synthesis, review, rendering, state and budget.

Return a JSON object with dag_name, nodes, edges and optional perspectives.
If a node uses perspective_ids, first declare each perspective in the top-level perspectives array.
Copy its exact perspective_id string into the node's perspective_ids array. Never use labels or
array positions as references. When there are no declared perspectives, omit perspective_ids."""

    def __init__(self):
        settings = get_settings()
        self.model = settings.llm.model
        self.provider = settings.llm.provider
        self._client: OpenAI | None = None
        self.last_usage: dict | None = None
        self.request_budget = None
        self.last_plan_reason: str = 'not_started'
        self.stage_skill_compilation = None
        self.last_method_choices = None
        self.method_choices_omitted = False
        self.method_catalog_offered = False
        self.workflow_catalog_offered = False

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            from app.model_routing import initialize_agent_client
            if initialize_agent_client(self, 'planner'):
                return budgeted_client(self._client, self.request_budget, 'research')
            from app.llm_client import create_llm_client, get_llm_model
            self._client = create_llm_client()
            self.model = get_llm_model()
        return budgeted_client(self._client, self.request_budget, 'research')

    def _is_openai_compatible(self) -> bool:
        """Check if the current provider supports response_format parameter."""
        return self.provider in ("openai", "qwen") and not self.client.base_url

    def _extract_json_object(self, content: str) -> dict:
        text = content.strip()
        if not text:
            raise json.JSONDecodeError("empty content", content, 0)

        candidates = [text]
        if "```json" in text:
            start = text.find("```json") + len("```json")
            end = text.find("```", start)
            if end > start:
                candidates.append(text[start:end].strip())
        if "{" in text and "}" in text:
            candidates.append(text[text.find("{"): text.rfind("}") + 1].strip())

        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

        decoder = json.JSONDecoder()
        for match in re.finditer(r"\{", text):
            try:
                parsed, _ = decoder.raw_decode(text[match.start():])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

        raise json.JSONDecodeError("unable to extract JSON object", content, 0)

    def _scope_envelope_block(self, scope_contract: dict | None, analysis_depth: str) -> str:
        if isinstance(scope_contract, dict) and scope_contract:
            tier = scope_contract.get('tier', 'standard')
            nodes_range = scope_contract.get('target_plan_nodes') or [4, 8]
            max_sources = scope_contract.get('max_sources', 12)
            target_works = scope_contract.get('target_works')
            from app.research_perspectives import MAX_PERSPECTIVES
            max_perspectives = min(MAX_PERSPECTIVES, int(scope_contract.get('max_perspectives', 4)))
            autonomy = scope_contract.get('recommended_autonomy', 'bounded')
            discovered = scope_contract.get('target_discovered_urls')
            fetched = scope_contract.get('target_fetched_pages')
            waves = scope_contract.get('crawl_waves')
            queries_per_wave = scope_contract.get('queries_per_wave')
            max_per_domain = scope_contract.get('max_per_domain')
            lines = [
                '## Execution Scope Envelope (MUST FOLLOW)',
                f'- Scope Tier: `{tier}` (effective depth: `{scope_contract.get("effective_depth", analysis_depth)}`, output length: `{scope_contract.get("effective_output_length", "medium")}`)',
                f'- Target Tool Node Count: {nodes_range[0]} to {nodes_range[1]} evidence nodes (keep tightly bounded for `pilot`)',
                f'- Max Full-Text Sources Read Downstream: {max_sources}',
                f'- Max Research Perspectives: {max_perspectives}',
                f'- Pass Policy: `{autonomy}`',
            ]
            if discovered is not None and fetched is not None:
                lines.append(
                    f'- Wide-Web Sweep Budget: target ~{discovered} discovered URLs -> {fetched} fetched pages across {waves or 2} waves ({queries_per_wave or 5} queries/wave, max {max_per_domain or 3}/domain)'
                )
            if tier in ('comprehensive', 'deep_web'):
                min_q, max_q = (8, 16) if tier == 'deep_web' else (6, 12)
                lines.append(
                    f'- Orthogonal Multi-Facet Query Matrix (`{tier}`): emit {min_q} to {max_q} parallel non-overlapping `search` nodes covering '
                    'official docs/specs, quantitative benchmarks, technical architecture deep dives, academic papers/arXiv, '
                    'industry/market reports, production engineering case studies, community critiques/limitations, and recent updates '
                    '(mix Chinese and English queries for global technical topics to maximize domain diversity).'
                )
            if isinstance(target_works, dict) and (target_works.get('min_works') or target_works.get('max_works')):
                lines.append(
                    f"- Target Representative Works: min={target_works.get('min_works')}, max={target_works.get('max_works')} ({target_works.get('raw', '')})"
                )
            if scope_contract.get('english_academic_query'):
                lines.append(f"- Suggested English Academic Query Hint: {scope_contract['english_academic_query']}")
            return '\n'.join(lines)
        if analysis_depth == 'brief':
            return (
                '## Execution Scope Envelope\n'
                '- Scope Tier: `pilot` (brief) — generate 2 to 4 tightly focused search nodes only.'
            )
        if analysis_depth == 'deep':
            return (
                '## Execution Scope Envelope\n'
                '- Scope Tier: `comprehensive` (deep) — emit 6 to 12 orthogonal multi-facet search nodes (official docs, benchmarks, technical deep dives, papers, industry reports, critiques, recent updates).'
            )
        return ''

    def create_dag(
        self,
        query: str,
        planning_hints: str | None = None,
        skill_prompt: str | None = None,
        planner_hints: list[str] | None = None,
        use_internal_docs: bool = False,
        rag_group: str | None = None,
        organization_research: dict | None = None,
        planning_strategy: str = 'hybrid',
        query_contract: str | None = None,
        query_type: str | None = None,
        analysis_depth: str = 'auto',
        scope_contract: dict[str, Any] | None = None,
        revision_focus: str | None = None,
        hallucinated_claims: list[Any] | None = None,
        evidence_conflicts: list[Any] | None = None,
        guardrail_decision: Any = None,
    ) -> DAGDefinition:
        """Generate a research DAG for the given query."""
        logger.info(f"Planner: Generating DAG for query: {query[:100]}")
        self.last_usage = None
        self.last_method_choices = None
        self.method_choices_omitted = False
        self.method_catalog_offered = False
        self.workflow_catalog_offered = False
        from app.organization_corpus import seed_only_dag, corpus_instructions
        declared_plan = seed_only_dag(organization_research)
        if declared_plan is not None:
            self.last_usage = None
            rag_corpus = ((organization_research or {}).get('corpus') or {}).get('collection_mode') == 'rag_corpus'
            self.last_plan_reason = 'declared_rag_members_fixed_reads' if rag_corpus else 'declared_seed_only_fixed_workflow'
            return apply_source_policy(declared_plan, query, use_internal_docs=use_internal_docs, ensure_sources=not rag_corpus)

        if planning_strategy == 'fixed':
            self.last_plan_reason = 'explicit_fixed_workflow'
            return apply_source_policy(self._fixed_research_dag(query, organization_research, scope_contract=scope_contract), query, use_internal_docs=use_internal_docs)

        if planning_strategy == 'hybrid' and getattr(self, 'recovered_throttling', False):
            self.last_plan_reason = 'provider_throttled_fixed_workflow'
            return apply_source_policy(self._fixed_research_dag(query, organization_research, scope_contract=scope_contract), query, use_internal_docs=use_internal_docs)

        decision = (
            GuardrailDecision.model_validate(guardrail_decision)
            if isinstance(guardrail_decision, dict) and guardrail_decision
            else guardrail_decision or build_guardrail_decision(query)
        )
        effective_depth = (scope_contract or {}).get('effective_depth') or analysis_depth
        scope_tier = (scope_contract or {}).get('tier')
        if (
            planning_strategy != 'dynamic'
            and not organization_research
            and effective_depth != 'deep'
            and scope_tier not in ('comprehensive', 'deep_web')
            and not revision_focus
            and not hallucinated_claims
            and not evidence_conflicts
            and (query_type == 'fact' or query_type is None and decision.intent == TaskIntent.FACT_LOOKUP)
        ):
            self.last_plan_reason = 'direct_fact_fixed_workflow'
            return apply_source_policy(self._fact_lookup_dag(query), query, use_internal_docs=use_internal_docs)

        system_prompt = f"{build_prompt_profile_message(decision, query)}\n\n{self.SYSTEM_PROMPT}"
        system_prompt += (
            "\n\nInternal Documents: enabled. Include a supplementary rag retrieval without blocking public web collection."
            if use_internal_docs else
            "\n\nInternal Documents: disabled. Use public sources; do not include rag nodes."
        )
        from app.organization_purpose import analysis_instructions
        system_prompt += analysis_instructions(organization_research)
        system_prompt += corpus_instructions(organization_research)
        from app.research_judgments import discovery_instructions
        system_prompt += discovery_instructions(getattr(self, 'research_strategy', None))
        from app.research_perspectives import MAX_PERSPECTIVES, planner_perspective_instructions
        if scope_contract and scope_contract.get("max_perspectives", 0) > MAX_PERSPECTIVES:
            scope_contract = {**scope_contract, "max_perspectives": MAX_PERSPECTIVES}
        system_prompt += planner_perspective_instructions(scope_contract)

        user_prompt = self.USER_TEMPLATE.format(query=query)
        envelope = self._scope_envelope_block(scope_contract, effective_depth)
        if envelope:
            user_prompt += '\n\n' + envelope
        if query_contract:
            if len(query_contract) > 48000:
                raise ValueError('task_contract_exceeds_planner_context_limit')
            user_prompt += '\n\n' + untrusted_context('frozen_research_contract', query_contract)
        if revision_focus or hallucinated_claims or evidence_conflicts:
            gap_payload = json.dumps(
                {
                    'revision_focus': str(revision_focus or '')[:1000],
                    'unsupported_claims': list(hallucinated_claims or [])[:8],
                    'evidence_conflicts': list(evidence_conflicts or [])[:8],
                },
                ensure_ascii=False,
            )
            user_prompt += (
                '\n\nTarget the following verification gaps directly without repeating already-exhausted queries:\n'
                + untrusted_context('verification_gaps', gap_payload, limit=len(gap_payload) + 128)
            )
        if use_internal_docs and rag_group:
            user_prompt += f"\n\n{untrusted_context('internal_document_group', rag_group)}"
        if skill_prompt:
            user_prompt = f"{user_prompt}\n\n{research_method_context(skill_prompt, guidance=bool(getattr(self.request_budget, 'skill_guidance', False)))}"
        if planning_hints:
            user_prompt = f"{user_prompt}\n\nSession Planning Hints:\n{planning_hints}"
        if planner_hints:
            user_prompt = (
                f"{user_prompt}\n\nPlanner Skill Instructions:\n"
                + "\n".join(f"- {item}" for item in planner_hints if item and item.strip())
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        supplementary = getattr(self.request_budget, 'stage', None) == 'replan'
        try:
            active_client = skill_context_client(self.client) if skill_prompt else self.client
            from app.skills.stages import question_method_catalog
            catalog = question_method_catalog(self.stage_skill_compilation)
            if catalog:
                instruction = (
                    '\nIn this SAME planning response you may add optional TOP-LEVEL method_choices:[{"stage":"offered stage",'
                    '"skill_ids":["frozen ID"],"reason":"why these automatic methods serve this question"}]. '
                    'Prioritize the complete DAG. Choose automatic methods by actual purpose, not shared trigger words. '
                    'Explicit user selections always remain active. Omit a stage if uncertain; its original methods '
                    'remain. Keep any method explicitly requested in the question even if labeled automatic. '
                    'An empty list for a stage declines only its automatic method guidance when the base '
                    'agent already covers the work. Frozen constraints and server tool permissions always remain. '
                    'Use only offered IDs; this is not permission to load another skill, tool or file. No separate selection call.'
                )
                catalog_text = json.dumps(catalog, ensure_ascii=False, separators=(',', ':'))
                expanded = [
                    {**messages[0], 'content': messages[0]['content'] + instruction},
                    {**messages[1], 'content': messages[1]['content'] + '\n' + untrusted_context('registered_method_catalog', catalog_text, limit=len(catalog_text))},
                ]
                bound = request_token_bound(expanded, response_format={'type': 'json_object'}) + 4096
                limits = []
                if self.request_budget is not None:
                    limits.append(self.request_budget.available('research'))
                window = (getattr(active_client, 'route_info', None) or {}).get('context_tokens')
                if window:
                    limits.append(window)
                fallback_window = (getattr(getattr(self, 'routed_fallback', None), 'route_info', None) or {}).get('context_tokens')
                if fallback_window:
                    limits.append(fallback_window)
                if not limits or bound <= min(limits):
                    messages = expanded
                    self.method_catalog_offered = True
            from app.research_learning import rank_workflow_catalog
            workflows = rank_workflow_catalog(self.stage_skill_compilation, query, limit=6)
            if workflows:
                messages[0]['content'] += (
                    '\nYou may invoke an offered registered workflow by adding top-level '
                    'workflow_invocations:[{"skill_id":"offered ID","version":exact_version}]. '
                    'The runtime instantiates its fixed program with the ORIGINAL research question. '
                    'Do not emit duplicate nodes for invoked operations. Max 3 distinct workflows. '
                    'Use only offered references, no code, arguments or changed versions. All current scope and permissions still apply.'
                )
                messages[1]['content'] += '\n' + untrusted_context('registered_workflow_catalog', json.dumps(workflows, ensure_ascii=False), limit=6000)
                self.workflow_catalog_offered = True
            create_kwargs = {
                "model": self.model,
                "messages": messages,
                "temperature": 0.3,
                "max_tokens": 4096,
            }

            if self._is_openai_compatible():
                create_kwargs["response_format"] = {"type": "json_object"}

            fallback = None
            if not supplementary:
                fallback = self.routed_fallback if hasattr(self, 'routed_fallback') else create_fallback_llm_client()
            response, response_model, fallback_used = call_chat_with_fallback(
                active_client,
                self.model,
                fallback,
                **{key: value for key, value in create_kwargs.items() if key != "model"},
            )
            if fallback_used:
                self.model = response_model
            self.last_usage = collect_usage_metrics(
                response=response,
                model=response_model,
                messages=messages,
                completion_text=response.choices[0].message.content if response.choices else "",
            )

            content = response.choices[0].message.content
            if not content:
                self.last_plan_reason = 'empty_model_plan_fixed_fallback'
                return apply_source_policy(self._fixed_research_dag(query, organization_research, scope_contract=scope_contract), query, use_internal_docs=use_internal_docs)

            try:
                data = self._extract_json_object(content)
            except json.JSONDecodeError as parse_error:
                self.last_plan_reason = 'non_json_model_plan_fixed_fallback'
                logger.warning(f"Planner: non-JSON output received, using fallback parser: {parse_error}")
                return apply_source_policy(self._fixed_research_dag(query, organization_research, scope_contract=scope_contract), query, use_internal_docs=use_internal_docs)
            dag = self._parse_dag(data, query)
            if self.method_catalog_offered and getattr(response.choices[0], 'finish_reason', None) == 'stop':
                self.last_method_choices = data.get('method_choices')
                self.method_choices_omitted = 'method_choices' not in data

            logger.info(
                f"Planner: Generated DAG '{dag.dag_name}' with {len(dag.nodes)} nodes, "
                f"execution_order={dag.get_executable_order()}"
            )
            self.last_plan_reason = 'bounded_model_plan'
            return apply_source_policy(dag, query, use_internal_docs=use_internal_docs)

        except TokenBudgetExceeded:
            raise
        except RateLimitError as error:
            from app.research_interruption import temporary_planner_throttling
            if supplementary or planning_strategy != 'hybrid' or not temporary_planner_throttling(getattr(error, 'body', None)):
                raise
            logger.warning('Planner throttled; using the authorized hybrid fixed workflow')
            self.last_plan_reason = 'provider_throttled_fixed_workflow'
            return apply_source_policy(self._fixed_research_dag(query, organization_research, scope_contract=scope_contract), query, use_internal_docs=use_internal_docs)
        except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError) as e:
            if supplementary and isinstance(e, OSError):
                raise
            logger.error(f"Planner error: {e}")
            self.last_plan_reason = 'model_plan_failed_fixed_fallback'
            return apply_source_policy(self._fixed_research_dag(query, organization_research, scope_contract=scope_contract), query, use_internal_docs=use_internal_docs)

    def _parse_dag(self, data: dict, query: str) -> DAGDefinition:
        dag_name = data.get("dag_name", f"Research-{query[:30]}")
        nodes = []
        if data.get('workflow_invocations'):
            from app.research_learning import invoke_registered_programs
            if not self.workflow_catalog_offered:
                raise ValueError('workflow_reference_not_frozen')
            nodes = invoke_registered_programs(self.stage_skill_compilation, data['workflow_invocations'], query)
        for i, node_data in enumerate(data.get("nodes", [])):
            node_data.setdefault("node_id", f"n{i+1}")
            node_data.setdefault("node_type", "search")
            node_data.setdefault("depends_on", [])
            node_data.setdefault("parallel", True)
            node_data.setdefault("status", StepStatus.PENDING.value)
            node_data.setdefault("retry_count", 0)
            node_data.setdefault("timeout_seconds", 300)

            if node_data["node_type"] not in ("search", "browser", "rag", "mcp", "analyst", "reflection", "report"):
                raise ValueError('plan_unknown_node_type')

            try:
                node = PlanNode.model_validate(node_data)
                nodes.append(node)
            except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError) as e:
                raise ValueError('invalid_plan_node') from e

        edges = []
        for edge_data in data.get("edges", []):
            edge_data.setdefault("edge_type", "sequential")
            edge_data.setdefault("condition", None)

            try:
                edge = PlanEdge.model_validate(edge_data)
                edges.append(edge)
            except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError) as e:
                raise ValueError('invalid_plan_edge') from e

        analyst_exists = any(n.node_type == "analyst" for n in nodes)
        if not analyst_exists:
            other_node_ids = [n.node_id for n in nodes]
            analyst_node = PlanNode(
                node_id="analyst",
                node_type="analyst",
                query=f"综合分析：{query}",
                depends_on=other_node_ids,
                parallel=False,
            )
            nodes.append(analyst_node)

        dag = DAGDefinition(
            dag_name=dag_name,
            nodes=nodes,
            edges=edges,
            perspectives=data.get('perspectives', []),
        )
        _bind_declared_perspectives(dag)
        return dag

    def _fixed_research_dag(
        self,
        query: str,
        organization: dict | None,
        *,
        scope_contract: dict[str, Any] | None = None,
    ) -> DAGDefinition:
        entities = ((organization or {}).get('scope') or {}).get('entities') or []
        questions = [f"{item['name']} {query}" for item in entities] or [query]
        from app.research_judgments import VERSION as JUDGMENT_VERSION
        strategy = getattr(self, 'research_strategy', None) or {}
        followup = strategy.get('source_followup') or {}
        tier = (scope_contract or {}).get('tier') or followup.get('scope_tier') or 'standard'
        if strategy.get('version') == JUDGMENT_VERSION and strategy.get('investigation') == 'organization_and_work':
            limit = int(followup.get('initial_search_limit') or 3)
            facets = ('论文 出版来源 research papers',) if limit <= 2 else (
                '研究团队 个人主页 publications', '论文 出版来源 research papers'
            )
            questions = [question + ' ' + facet for question in questions[:4] for facet in facets]
        elif tier in ('comprehensive', 'deep_web') and not entities:
            from app.query_rewriting import build_wide_web_query_matrix
            matrix_limit = int(
                (scope_contract or {}).get('queries_per_wave')
                or followup.get('queries_per_wave')
                or (14 if tier == 'deep_web' else 10)
            )
            matrix = build_wide_web_query_matrix(
                query,
                {'scope_contract': scope_contract or {'tier': tier, 'queries_per_wave': matrix_limit}},
                wave=1,
                limit=matrix_limit,
            )
            if matrix:
                questions = [row['query'] for row in matrix]
        nodes = [
            PlanNode(node_id=f'fixed_{index+1}', node_type='search', query=text, depends_on=[], parallel=True)
            for index, text in enumerate(questions)
        ]
        dag_label = '全网多维并发取证流程' if tier == 'deep_web' else '固定问题取证流程'
        return DAGDefinition(dag_name=dag_label, nodes=nodes)

    def _fallback_dag(self, query: str) -> DAGDefinition:
        """Generate a valid minimal fallback DAG when LLM fails (never emits prose browser queries)."""
        logger.warning("Planner: Using fallback DAG")
        if getattr(self, 'research_strategy', None):
            return self._fixed_research_dag(query, None)

        return DAGDefinition(
            dag_name=f"Fallback-Research-{query[:20]}",
            nodes=[
                PlanNode(
                    node_id="n1",
                    node_type="search",
                    query=f"核心事实和数据：{query}",
                    depends_on=[],
                    parallel=True,
                ),
                PlanNode(
                    node_id="n2",
                    node_type="search",
                    query=f"权威来源与深度解读：{query}",
                    depends_on=[],
                    parallel=True,
                ),
                PlanNode(
                    node_id="n4",
                    node_type="analyst",
                    query=f"综合分析：{query}",
                    depends_on=["n1", "n2"],
                    parallel=False,
                ),
            ],
            edges=[
                PlanEdge(from_node="n1", to_node="n4", edge_type="sequential"),
                PlanEdge(from_node="n2", to_node="n4", edge_type="sequential"),
            ],
        )

    def _fact_lookup_dag(self, query: str) -> DAGDefinition:
        """Generate a minimal DAG for simple fact lookup questions."""
        return DAGDefinition(
            dag_name=f"Fact-Lookup-{query[:20]}",
            nodes=[
                PlanNode(
                    node_id="n2",
                    node_type="search",
                    query=query,
                    depends_on=[],
                    parallel=True,
                ),
                PlanNode(
                    node_id="n3",
                    node_type="analyst",
                    query=f"回答事实问题：{query}",
                    depends_on=["n2"],
                    parallel=False,
                ),
            ],
            edges=[
                PlanEdge(from_node="n2", to_node="n3", edge_type="sequential"),
            ],
        )

    def create_plan(self, query: str) -> list[dict]:
        """Backward compatible method."""
        dag = self.create_dag(query)
        return [n.model_dump() for n in dag.nodes]
