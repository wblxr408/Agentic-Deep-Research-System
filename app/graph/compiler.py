"""
LangGraph StateGraph compiler for the research workflow.

===============================================================
五大核心主题在编译器中的映射
===============================================================

主题 1 - Autonomous Research Workflow:
    - compile_research_graph() 构建完整工作流
    - 从 START → Planner → DAG执行 → Analyst → Reflection → Report → END
    - 整个工作流由 LangGraph 编排，无需人工干预

主题 2 - Research DAG Generation:
    - planner_node 调用 PlannerAgent 生成 DAG
    - dag_node 执行 DAG（按拓扑序执行可并行节点）
    - after_planner 分发 DAG 节点到对应的工具 Agent
    - DAG 执行顺序由 get_executable_order() 计算

主题 3 - Tool-driven Multi-Agent Collaboration:
    - 每个节点执行前/后记录 ToolCallRecord
    - tool_histories 存储每个 Agent 的工具调用历史
    - send_node() 工具调用封装器

主题 4 - Long-running Stateful Agent:
    - PostgresSaver checkpointer 保存状态快照
    - session 字段存储会话元数据
    - revision_count 追踪重规划次数

主题 5 - Self-Reflection & Verification:
    - reflection_node 调用 ReflectionAgent
    - verification_result 决定是否需要重规划
    - 重规划循环最多 3 次

===============================================================
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.constants import END, START, Send
from langgraph.graph import StateGraph

from app.config import get_settings
from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded
from app.organization_runtime import organization_query, seed_organization_sources
from app.query_understanding import query_contract_text
from app.skills.stages import stage_profile, question_stage_profile, question_method_plan
from app.tool_handoff import prepare_handoffs, tool_payload, bound_tool_node, accept_results, current_execution
from app.planning_control import PlanningPolicy, PlanningError, compile_plan, dependency_batches, condition_decision, iteration_decision, policy_from_scope
from app.core.time import utc_now_naive
from app.governance import McpPolicyProxy, McpToolRequest
from app.graph.source_policy import apply_source_policy
from app.graph.approval import approval_digest, approval_summary, approved_action
from app.graph.state import (
    AgentType,
    DAGDefinition,
    NodeOutcome,
    PlanNode,
    ResearchState,
    RuntimeStatus,
    StepStatus,
    TaskStatus,
    ToolCallRecord,
    ToolInvocationHistory,
    VerificationResult,
    deserialize_dag,
    replace_list,
    serialize_dag,
)
from app.tools.contracts import build_approval_payload
from app.workflow_errors import (
    ExecutionControlSignal,
    RETRYABLE_ERROR_CATEGORIES,
    check_worker_tool,
    refresh_kill_switches,
    classify_error_category as _unified_classify_error_category,
    is_terminal_error_category as _unified_is_terminal_error_category,
)
from app.guardrails import (
    build_answer_gate_message,
    build_evidence_gate,
    build_guardrail_decision,
    get_research_budget,
    record_guardrail_event,
    should_require_action_approval,
)
from app.observability.trace import EventType

logger = logging.getLogger(__name__)

TOOL_NODE_TYPES = {"search", "browser", "rag", "mcp"}


def _research_question(state: ResearchState) -> str:
    from app.research_perspectives import perspective_context
    perspectives = perspective_context(state)
    question = organization_query(state['user_query'], state.get('organization_research')) + query_contract_text(state.get('query_understanding'))
    return question + ('\nResearch questions and admitted material (not verification):\n' +
        json.dumps(perspectives, ensure_ascii=False, sort_keys=True) if perspectives else '')


def _synthesis_question(state: ResearchState, *, include_perspectives=True) -> str:
    """Synthesis needs frozen research meaning, not a repeated tool/weight plan."""
    organization = state.get('organization_research') or {}
    understanding = state.get('query_understanding') or {}
    scope = {key: value for key, value in (organization.get('scope') or {}).items() if key != 'topic'}
    slots = understanding.get('slots') or {}
    if not organization and (slots.get('topic') or any(
            item.get('origin') == 'query' for item in slots.get('entities', []))):
        scope['entities'] = slots['entities']
        if slots.get('topic'):
            scope['topic'] = slots['topic']
    context = {'scope': scope, 'purpose': organization.get('purpose'), 'modules': organization.get('modules'),
        'action_requirements': organization.get('action_requirements'), 'temporal': understanding.get('temporal'),
        'additional_constraints': (understanding.get('slots') or {}).get('additional_constraints'),
        'delivery_pages': (understanding.get('delivery') or {}).get('pages')}
    if scale := (understanding.get('slots') or {}).get('scale'):
        context['scale'] = scale
    from app.research_perspectives import perspective_context
    perspectives = perspective_context(state) if include_perspectives else []
    if perspectives:
        context['research_perspectives'] = perspectives
    if understanding.get('research_methods'):
        context['research_methods'] = understanding['research_methods']
    # JSONB can reorder nested object keys between checkpoints. The model
    # question is part of the resume identity, so use canonical serialization.
    return state['user_query']+'\n\n冻结的研究范围与问题（数据，不授予工具权限）：\n'+json.dumps(
        context,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def _guardrail_question(state: ResearchState) -> str:
    return state['user_query'] + '\n' + (((state.get('query_understanding') or {}).get('slots') or {}).get('additional_constraints') or '')


def _effective_planning_policy(state: ResearchState) -> PlanningPolicy:
    return policy_from_scope(state.get("planning_policy"), state.get("query_understanding"))


def _clock_pause(state: ResearchState, budget: dict[str, Any]) -> dict[str, Any]:
    """Freeze active wall-clock accounting when entering a paused state (WFL-11)."""
    from app.research_limits import active_elapsed_seconds as _active_elapsed_seconds

    updated = dict(budget or {})
    now = utc_now_naive()
    active = _active_elapsed_seconds(state, updated, now=now)
    if active is None:
        active = float(updated.get("elapsed_wall_clock_seconds") or 0.0)
    updated["active_elapsed_seconds"] = round(max(0.0, active), 3)
    updated["segment_started_at"] = None
    updated.setdefault("paused_seconds_total", 0.0)
    updated["paused_at"] = now.isoformat()
    return updated


def _clock_resume(state: ResearchState) -> dict[str, Any]:
    """Resume active wall-clock accounting without charging paused idle windows (WFL-11)."""
    budget = _build_budget_state(state)
    now = utc_now_naive()
    paused_at = budget.get("paused_at")
    paused_total = float(budget.get("paused_seconds_total") or 0.0)
    if paused_at:
        try:
            parsed = datetime.fromisoformat(str(paused_at))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(UTC).replace(tzinfo=None)
            delta = (now - parsed).total_seconds()
            if delta > 0:
                paused_total += delta
        except (TypeError, ValueError):
            pass
    if budget.get("active_elapsed_seconds") is None:
        budget["active_elapsed_seconds"] = round(float(budget.get("elapsed_wall_clock_seconds") or 0.0), 3)
    budget["paused_seconds_total"] = round(max(0.0, paused_total), 3)
    budget["paused_at"] = None
    budget["segment_started_at"] = now.isoformat()
    return budget


def _plan_contract(state: ResearchState) -> str:
    return organization_query('', state.get('organization_research')) + query_contract_text(state.get('query_understanding'))


def _compile_execution_plan(state: ResearchState, dag: DAGDefinition, agent, reason: str):
    from app.data_governance import effective_context, owned_request_url, sensitive_url
    from app.discovery_handoff import anchor_plan, independent_search_plan
    discovery_adjustments=[]
    public_context = effective_context(state)['data_class'] == 'public'
    dag=anchor_plan(dag,state['user_query'],getattr(agent,'research_strategy',None),
                    state.get('organization_research'),adjustments=discovery_adjustments,public_context=public_context)
    from app.channels.catalog import route_query
    for node in dag.nodes:
        channel,operation,value=route_query(node.query)
        if node.node_type in {'search','browser'} and operation=='read':
            resolved=owned_request_url(value,state)
            if resolved!=value or sensitive_url(resolved):
                node.node_type='browser';node.query=resolved
                reason+=':owned_source_direct_reader'
    policy = _effective_planning_policy(state)
    decision = build_guardrail_decision(_guardrail_question(state), user_confirmed=state.get('user_confirmed', False))
    arguments = {'task_id': state['task_id'], 'execution_id': state.get('session', {}).get('execution_id'),
        'interpretation_id': (state.get('query_understanding') or {}).get('interpretation_id'),
        'revision': int((state.get('plan_manifest') or {}).get('revision') or 0)+1,
        'allowed_tools': _effective_tool_allowlist(state, decision.model_dump()),
        'policy': policy, 'budget': _build_budget_state(state)}
    def bind_metrics(plan):
        from app.governance.mcp import rate_instruction
        expression = rate_instruction(state['user_query'])
        if 'mcp' not in arguments['allowed_tools']:
            return plan
        if not expression or not public_context:
            arguments['allowed_tools'].discard('mcp')
            return plan
        arguments['metric_query'] = expression
        # Never spend the last acquisition call or consume the root synthesis slot.
        budget = arguments['budget']
        calls = math.inf if budget.get('unlimited') else budget['max_tool_calls'] - int(budget.get('used_tool_calls') or 0)
        sources = sum(n.node_type in {'search','browser','rag'} for n in plan.nodes)
        proposed = any(n.node_type=='mcp' and n.query==expression for n in plan.nodes)
        tool_count = sum(n.node_type in TOOL_NODE_TYPES for n in plan.nodes)
        if ((not proposed and (len(plan.nodes) >= policy.max_plan_nodes or tool_count+2 > policy.max_plan_nodes))
                or calls <= sources or budget.get('hard_stop_reason')):
            discovery_adjustments.append({'reason':'optional_comparison_budget_reserved_for_sources'})
            arguments['allowed_tools'].discard('mcp')
            return plan
        if proposed or any(n.node_id=='declared-comparison' for n in plan.nodes):
            return plan
        plan=plan.model_copy(deep=True)
        plan.nodes.append(PlanNode(node_id='declared-comparison',node_type='mcp',query=expression,
            parallel=False,max_retries=0,
            depends_on=[n.node_id for n in plan.nodes if n.node_type in {'search','browser','rag'}]))
        discovery_adjustments.append({'node_id':'declared-comparison','reason':'user_requested_local_comparison'})
        return plan
    try:
        compiled,manifest = compile_plan(bind_metrics(dag), reason=reason, **arguments)
    except PlanningError as error:
        if policy.strategy == 'fixed' or 'declared_seed_only_fixed_workflow' in reason:
            raise
        fallback = independent_search_plan(dag,getattr(agent,'research_strategy',None),error.category)
        fallback_reason='independent_searches_after_invalid_plan:'+error.category
        if fallback is None:
            fallback = agent._fixed_research_dag(state['user_query'], state.get('organization_research'))
            fallback_reason='fixed_after_invalid_plan:'+error.category
        fallback = apply_source_policy(fallback, state['user_query'], use_internal_docs=bool(state.get('use_internal_docs')))
        fallback = seed_organization_sources(fallback, state.get('organization_research'))
        discovery_adjustments=[]
        arguments['allowed_tools'] = _effective_tool_allowlist(state, decision.model_dump())
        fallback = anchor_plan(fallback, state['user_query'], getattr(agent, 'research_strategy', None),
                               state.get('organization_research'),adjustments=discovery_adjustments,
                               public_context=public_context)
        compiled,manifest = compile_plan(bind_metrics(fallback), reason=fallback_reason, **arguments)
    context = _skill_context(state)
    task_binding = _method_task_binding(state)
    offered = bool(getattr(agent, 'method_catalog_offered', False)
                   and getattr(agent, 'last_plan_reason', None) == 'bounded_model_plan')
    choices = getattr(agent, 'last_method_choices', None)
    previous = state.get('plan_manifest') or {}
    # A supplementary search may omit the optional method field. Recompile
    # against the current frozen catalog before retaining the reading method.
    # Explicit choices, malformed responses and a different execution fail closed.
    if (offered and getattr(agent, 'method_choices_omitted', False) and choices is None
            and reason.startswith('revision_request:') and (state.get('analysis_workflow') or {}).get('map_batch_bindings')
            and manifest.get('execution_id') and previous.get('execution_id') == manifest['execution_id']
            and previous.get('task_id') == manifest['task_id']):
        prior = previous.get('question_method_plan') or {}
        decisions = prior.get('decisions') if isinstance(prior, dict) else None
        if decisions and question_method_plan(context, task_binding, decisions, offered=True) == prior:
            choices = [row for row in decisions if row['stage'] == 'analyst'] or None
            if choices:
                discovery_adjustments.append({'reason': 'retained_analyst_method_selection',
                                              'previous_revision': previous.get('revision')})
    method_plan = question_method_plan(context, task_binding, choices, offered=offered)
    if method_plan is not None:manifest['question_method_plan']=method_plan
    if discovery_adjustments or method_plan is not None:
        from app.query_understanding import identity
        if discovery_adjustments:manifest['adjustments'] = [*discovery_adjustments,*manifest['adjustments']]
        manifest.pop('plan_version',None)
        manifest['plan_version']=identity(manifest)
    return compiled,manifest


def _skill_context(state: ResearchState) -> dict[str, Any]:
    return dict(state.get("skill_context") or state.get("session", {}).get("skill_context") or {})


def _method_task_binding(state):
    from app.query_understanding import identity
    return identity({'query':state['user_query'],'contract':_plan_contract(state)})


def _question_skill_profile(state,stage):
    context=_skill_context(state)
    plan=(state.get('plan_manifest') or {}).get('question_method_plan') or {}
    if stage not in {'analyst','reflection','report'} or not plan.get('decisions'):
        return stage_profile(context.get('stage_compilation'),stage)
    return question_stage_profile(context,stage,_method_task_binding(state),plan=plan)


def _skill_prompt(state: ResearchState, stage: str) -> str:
    context = _skill_context(state)
    profile = _question_skill_profile(state,stage)
    if profile is not None:
        return profile['prompt']
    parts: list[str] = []
    prompt_sections = context.get("effective_prompt_sections") or {}
    for key in ("overview", "prompt", "constraints"):
        value = prompt_sections.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(f"{key.capitalize()}:\n{value.strip()}")
    return "\n\n".join(parts).strip()


def _agent_skill_hints(state: ResearchState, agent_name: str) -> list[str]:
    context = _skill_context(state)
    profile = _question_skill_profile(state,agent_name)
    if profile is not None:
        return profile['agent_hints']
    hints = (context.get("effective_agent_hints") or {}).get(agent_name) or []
    return [item for item in hints if isinstance(item, str) and item.strip()]


def _effective_tool_allowlist(state: ResearchState, decision: dict[str, Any]) -> set[str]:
    skill_tools = set(_skill_context(state).get("effective_tool_allowlist") or [])
    decision_tools = set(decision.get("enabled_tools", ["search", "browser", "rag"]))
    if not state.get("use_internal_docs", False):
        decision_tools.discard("rag")
    compilation = _skill_context(state).get('stage_compilation')
    if not compilation and 'adrs-metrics:' in state.get('user_query',''):
        decision_tools.discard('mcp')
    if compilation is not None:
        return decision_tools & set(compilation.get('dispatch_tools', [])) if compilation.get('ready') else set()
    if skill_tools:
        return decision_tools.intersection(skill_tools)
    return decision_tools


def _research_budget(state: ResearchState) -> dict[str, int | float]:
    return get_research_budget(state.get("output_length") or state.get("session", {}).get("output_length"))


def _build_budget_state(state: ResearchState) -> dict[str, Any]:
    """Compute session-level budget usage and breaker status from runtime state."""
    configured = dict(_research_budget(state))
    existing_budget = state.get("budget_state") or {}
    for key in (
        "max_total_tokens",
        "max_cost_usd",
        "max_tool_calls",
        "max_wall_clock_seconds",
        "budget_profile",
        "estimated",
        "budget_policy_version",
        "audit_token_reserve",
        "report_token_reserve",
        "audit_seconds_reserve",
    ):
        if key in existing_budget and existing_budget[key] is not None:
            configured[key] = existing_budget[key]
    configured['max_retries_per_tool'] = _tool_retry_limit(
        existing_budget, configured, state.get('failure_memory'))
    if existing_budget.get('unlimited') is True:
        configured.update(max_total_tokens=None, max_cost_usd=None, max_tool_calls=None,
                          max_wall_clock_seconds=None, audit_token_reserve=0,
                          report_token_reserve=0, audit_seconds_reserve=0)
    elif 'max_total_tokens' in existing_budget and existing_budget.get('budget_policy_version',1)==1:
        # Old roots retain their original envelope and reservation policy.
        # A new profile must never enlarge or re-time an existing task.
        configured.update(budget_policy_version=1,
            audit_token_reserve=min(12000,int(configured['max_total_tokens'])//5),
            report_token_reserve=min(12000,int(configured['max_total_tokens'])//5),
            audit_seconds_reserve=min(90,float(configured['max_wall_clock_seconds'])*.2))
    tool_histories = [
        history for history in state.get("tool_histories", [])
        if isinstance(history, dict)
    ]
    tool_calls = [
        call
        for history in tool_histories
        for call in history.get("tool_calls", [])
        if isinstance(call, dict)
    ]
    model_usage = existing_budget.get('llm_usage') or []
    from app.db.execution_control import repeated_rollup_usage
    repeated=repeated_rollup_usage(model_usage)
    raw_model_tokens=sum(int(row.get('total_tokens') or 0) for row in model_usage)
    model_tokens=raw_model_tokens-repeated['tokens']
    legacy_tokens = int(existing_budget.get('legacy_unattributed_tokens',max(0,int(existing_budget.get('used_total_tokens') or 0)-raw_model_tokens)))
    tool_tokens=sum(int(call.get('tokens_used') or 0) for call in tool_calls)
    used_total_tokens = tool_tokens + model_tokens + legacy_tokens
    raw_cost=round(sum(float(call.get('cost_usd') or 0.0) for call in tool_calls) + sum(float(row.get('cost_usd') or 0) for row in model_usage),6)
    used_cost_usd = round(max(0,raw_cost-repeated['cost_usd']),6)
    raw_tool_counts = {}
    for call in tool_calls:
        if not call.get("call_id"):
            continue
        attempts = (call.get("safety_json") or {}).get("channel_attempts", [])
        minimum = 0 if call.get("tool_name") == "wide_web_crawl" and attempts else 1
        raw_tool_counts[call["call_id"]] = max(minimum, sum(int(a.get("call_count", 0)) for a in attempts))
    previous_tool_counts = dict(existing_budget.get('tool_call_counts', raw_tool_counts) or {})
    tool_call_counts=dict(previous_tool_counts)
    for key,count in raw_tool_counts.items():tool_call_counts[key]=max(tool_call_counts.get(key,0),count)
    legacy_tool_calls=max(0,int(existing_budget.get('used_tool_calls') or 0)-sum(previous_tool_counts.values()))
    used_tool_calls=legacy_tool_calls+sum(tool_call_counts.values())
    if existing_budget.get("used_total_tokens"):
        previous=int(existing_budget['used_total_tokens'])
        # Correct only the completely explained cumulative counter. An extra
        # unidentified remainder keeps its old conservative floor unchanged.
        if 'legacy_unattributed_tokens' in existing_budget and previous==tool_tokens+raw_model_tokens+legacy_tokens:
            previous=max(0,previous-repeated['tokens'])
        used_total_tokens = max(used_total_tokens, previous)
    if existing_budget.get("used_cost_usd"):
        previous=float(existing_budget['used_cost_usd'])
        if abs(previous-raw_cost)<0.0000005:previous=max(0,previous-repeated['cost_usd'])
        used_cost_usd = max(used_cost_usd, previous)
    from app.research_limits import active_elapsed_seconds as _active_elapsed_seconds, effective_research_start
    now = utc_now_naive()
    started_at = effective_research_start(None, state, existing_budget, now=now)
    elapsed_wall_clock_seconds = max(0, int((now - started_at).total_seconds()))
    active_clock_fields: dict[str, Any] = {}
    active_now = _active_elapsed_seconds(state, existing_budget, now=now)
    if active_now is not None:
        active_clock_fields["active_elapsed_seconds"] = round(active_now, 3)
        if state.get("status") == TaskStatus.RUNNING.value:
            active_clock_fields["segment_started_at"] = now.isoformat()
            active_clock_fields["paused_at"] = None
        else:
            active_clock_fields["segment_started_at"] = None

    hard_stop_reason = None
    for key, reason in (
        ("max_tool_calls", "tool_call_limit"),
        ("max_total_tokens", "token_limit"),
        ("max_cost_usd", "cost_limit"),
        ("max_wall_clock_seconds", "wall_clock_limit"),
    ):
        limit = configured.get(key)
        if limit is None:
            continue
        current = {
            "max_tool_calls": used_tool_calls,
            "max_total_tokens": used_total_tokens,
            "max_cost_usd": used_cost_usd,
            "max_wall_clock_seconds": elapsed_wall_clock_seconds,
        }[key]
        if current >= limit:
            hard_stop_reason = reason
            break

    warning = False
    if not hard_stop_reason:
        warning_checks = (
            configured.get("max_tool_calls") and used_tool_calls >= int(configured["max_tool_calls"] * 0.8),
            configured.get("max_total_tokens") and used_total_tokens >= int(configured["max_total_tokens"] * 0.8),
            configured.get("max_cost_usd") and used_cost_usd >= float(configured["max_cost_usd"]) * 0.8,
            configured.get("max_wall_clock_seconds") and elapsed_wall_clock_seconds >= int(configured["max_wall_clock_seconds"] * 0.8),
        )
        warning = any(bool(check) for check in warning_checks)

    return {
        **existing_budget,
        **configured,
        **active_clock_fields,
        "used_total_tokens": used_total_tokens,
        'legacy_unattributed_tokens':legacy_tokens,
        'model_rollup_reconciliation':{'version':'adrs-identified-rollup-accounting-v1',
            'repeated_tokens':repeated['tokens'],'repeated_cost_usd':repeated['cost_usd'],
            'repeated_call_ids':repeated['call_ids'],'unknown_usage_preserved':True},
        'audit_token_reserve':configured['audit_token_reserve'],
        'report_token_reserve':configured['report_token_reserve'],
        'token_usage_estimated':bool(existing_budget.get('token_usage_estimated')) or legacy_tokens > 0
            or any(row.get('estimated') for row in model_usage)
            or any(row.get('estimated') or row.get('status')=='inflight' for row in existing_budget.get('model_requests') or []),
        "used_cost_usd": used_cost_usd,
        "used_tool_calls": used_tool_calls,
        'tool_call_counts':tool_call_counts,
        "elapsed_wall_clock_seconds": elapsed_wall_clock_seconds,
        "hard_stop_reason": hard_stop_reason,
        "warning": warning,
    }


def _apply_budget_breaker(
    dag: DAGDefinition,
    budget_state: dict[str, Any],
) -> tuple[DAGDefinition, list[str]]:
    """Skip remaining retrievable nodes once hard budget limits are reached."""
    if not budget_state.get("hard_stop_reason"):
        return dag, []
    skipped_nodes: list[str] = []
    for node in dag.nodes:
        if node.node_type not in TOOL_NODE_TYPES:
            continue
        if node.status == StepStatus.PENDING:
            node.status = StepStatus.SKIPPED
            node.last_error = budget_state["hard_stop_reason"]
            node.last_error_category = "budget_exceeded"
            skipped_nodes.append(node.node_id)
    return dag, skipped_nodes


def _channel_budget(state: ResearchState, local_histories: list[dict]) -> tuple[int, float]:
    usage = _build_budget_state({**state, "tool_histories": [*state.get("tool_histories", []), *local_histories]})
    local_usage = sum(max(1, sum(int(a.get("call_count", 0)) for a in (call.get("safety_json") or {}).get("channel_attempts", []))) for history in local_histories for call in history.get("tool_calls", []))
    if usage.get('unlimited'):
        # This is capacity for one dispatch batch. The original per-node caps
        # still apply, including for a worker with a narrower handoff.
        remaining = 32 * _effective_planning_policy(state).max_parallel
        seconds = 90.0
    else:
        remaining = max(0, int(usage["max_tool_calls"])-int(usage["used_tool_calls"]))
        seconds = max(0, min(90, float(usage["max_wall_clock_seconds"])-float(usage["elapsed_wall_clock_seconds"])))
    if "channel_call_allowance" in state:
        remaining = min(remaining, max(0, int(state["channel_call_allowance"])-local_usage))
    return remaining, seconds


def _apply_llm_usage_to_state(
    state: ResearchState,
    agent_name: str,
    usage: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge LLM usage into session + budget state and emit a traceable summary."""
    session = dict(state.get("session", {}))
    budget_state = _build_budget_state(state)
    if not usage:
        session['total_tokens'] = budget_state['used_total_tokens']
        return session, budget_state

    session["total_tokens"] = int(budget_state.get("used_total_tokens", 0) or 0) + int(usage.get("total_tokens", 0) or 0)
    session["total_cost_usd"] = round(
        float(session.get("total_cost_usd", 0.0) or 0.0) + float(usage.get("cost_usd", 0.0) or 0.0),
        6,
    )
    budget_state["used_total_tokens"] = int(budget_state.get("used_total_tokens", 0) or 0) + int(usage.get("total_tokens", 0) or 0)
    budget_state["used_cost_usd"] = round(
        float(budget_state.get("used_cost_usd", 0.0) or 0.0) + float(usage.get("cost_usd", 0.0) or 0.0),
        6,
    )
    has_model_activity = bool(usage.get('model_requests')) or int(usage.get('total_tokens') or 0) > 0
    if has_model_activity:
        budget_state['llm_usage'] = [*(budget_state.get('llm_usage') or []), {
            "agent": agent_name,
            **usage,
        }]
    if usage.get('model_requests'):
        budget_state['model_requests'] = [*(budget_state.get('model_requests') or []),
            *[{**row,'agent':agent_name} for row in usage['model_requests']]]
    if usage.get('capability_upgrades'):
        upgrades=[*(budget_state.get('capability_upgrades') or []),*usage['capability_upgrades']]
        budget_state['capability_upgrades']=list({item['upgrade_id']:item for item in upgrades}.values())
    if usage.get('routing_decisions'):
        budget_state['routing_decisions']=[*(budget_state.get('routing_decisions') or []),
            *usage['routing_decisions']][-64:]
    if usage.get('phase_events'):
        budget_state['phase_events']=[*(budget_state.get('phase_events') or []),*usage['phase_events']][-64:]
    if usage.get('data_governance_events'):
        budget_state['data_governance_events']=[*(budget_state.get('data_governance_events') or []),*usage['data_governance_events']][-64:]
    if has_model_activity and usage.get('cost_known') is False:
        budget_state['cost_status'] = 'unknown_price_or_usage'
    budget_state = _build_budget_state({**state,'budget_state':budget_state})
    return session, budget_state


def _stage_model_budget(state: ResearchState, stage: str) -> ModelTokenBudget:
    root = _build_budget_state(state)
    meter = ModelTokenBudget(None) if root.get('unlimited') else _limited_stage_budget(state, root, stage)
    return _configure_stage_meter(state, root, stage, meter)


def _limited_stage_budget(state, root, stage):
    budget_observed_at=time.monotonic()
    from app.adaptive_budget import stage_allocation
    allocation = stage_allocation(state,root,stage)
    remaining = allocation['root_remaining'] if allocation else max(0,int(root['max_total_tokens'])-int(root['used_total_tokens']))
    audit = allocation['audit_hold'] if allocation else min(int(root['max_total_tokens']),max(0,int(root['audit_token_reserve'])))
    report = allocation['report_hold'] if allocation else min(max(0,int(root['max_total_tokens'])-audit),max(0,int(root['report_token_reserve'])))
    seconds = max(0,float(root['max_wall_clock_seconds'])-float(root['elapsed_wall_clock_seconds']))
    audit_seconds = min(float(root['max_wall_clock_seconds']),max(0,float(root['audit_seconds_reserve'])))
    dynamic=root.get('budget_policy_version')==4
    if dynamic:audit_seconds=float(allocation['audit_seconds_hold'])
    meter=ModelTokenBudget(remaining if stage == 'report' else max(0,remaining-audit-report),
        audit_reserve=audit if stage == 'report' else 0,
        deadline=time.monotonic()+max(0,seconds-(0 if stage == 'report' else audit_seconds)),
        audit_seconds=audit_seconds if stage == 'report' else 0)
    if allocation:
        meter.phase_events.append({'phase':'stage_allocation',**allocation})
    if dynamic:
        scheduler_started=budget_observed_at
        scheduler_deadline=scheduler_started+seconds
        last_decision=allocation
        audit_candidate=id((state.get('organization_result') or {}).get('report_candidate_draft'))
        audit_epoch=0
        def refresh_resources(current_meter):
            nonlocal last_decision,audit_candidate,audit_epoch
            audit_calls=sum(row.get('purpose')=='audit' and row.get('status')=='settled'
                and row.get('response_received') for row in current_meter.calls)
            candidate=id((state.get('organization_result') or {}).get('report_candidate_draft'))
            if candidate!=audit_candidate:
                audit_candidate=candidate
                audit_epoch=audit_calls  # A changed draft needs its own review.
            live={**root,
                'used_total_tokens':int(root['used_total_tokens'])+current_meter.spent,
                'reserved_inflight_tokens':int(root.get('reserved_inflight_tokens') or 0)+current_meter.inflight,
                'elapsed_wall_clock_seconds':float(root['elapsed_wall_clock_seconds'])+time.monotonic()-scheduler_started,
                'model_requests':[*root.get('model_requests',[]),*current_meter.calls],
                'remaining_writing_units':getattr(current_meter,'remaining_writing_units',None),
                'editor_work_active':getattr(current_meter,'editor_work_active',False),
                'editor_request_bound':getattr(current_meter,'editor_request_bound',None),
                'editor_request_purpose':getattr(current_meter,'editor_request_purpose',None),
                'surface_work':getattr(current_meter,'surface_work',None),
                'current_stage_audit_calls':max(0,audit_calls-audit_epoch)}
            decision=stage_allocation(state,live,stage)
            current_meter.limit=current_meter.spent+current_meter.inflight+decision['stage_limit']
            current_meter.deadline=scheduler_deadline-(0 if stage=='report' else decision['audit_seconds_hold'])
            if stage=='report':
                accounted=sum(row['reserved_tokens'] if row['status']=='inflight' else row.get('total_tokens',0)
                    for row in current_meter.calls if row['purpose']=='audit')
                current_meter.audit_reserve=accounted+decision['audit_hold']
                used_audit_seconds=current_meter.audit_seconds-current_meter.remaining_audit_seconds()
                current_meter.audit_seconds=used_audit_seconds+decision['audit_seconds_hold']
            # Time changes continuously; emit decisions only when consumption
            # or remaining work changes. Checkpoints preserve these events.
            keys=('root_used','root_inflight','demand','audit_hold','report_hold','status')
            if any(decision.get(key)!=last_decision.get(key) for key in keys):
                current_meter.phase_events.append({'phase':'stage_allocation',**decision,
                    'previous_audit_hold':last_decision['audit_hold'],
                    'previous_report_hold':last_decision['report_hold']})
                current_meter.phase_events=current_meter.phase_events[-64:]
                last_decision=decision
        meter.resource_scheduler=refresh_resources
    return meter


def _configure_stage_meter(state, root, stage, meter):
    meter.upgrade_history=list(root.get('capability_upgrades') or [])
    from app.data_governance import effective_context
    meter.data_governance=effective_context(state)
    meter.stage=stage
    meter.skill_tracking=True
    compilation=_skill_context(state).get('stage_compilation') or {}
    profile_stage='planner' if stage=='replan' else stage
    profile=(compilation.get('profiles') or {}).get(profile_stage) or {}
    if profile_stage in {'analyst','reflection','report'}:profile=_question_skill_profile(state,profile_stage) or {}
    if compilation.get('ready') and profile.get('ready') and profile.get('prompt') and compilation.get('arbitration_policy'):
        from app.security.prompt_security import research_method_context
        methods=[{**{key:entry.get(key) for key in ('skill_id','version')},
                  **({'content_scope':entry['content_scope']} if 'content_scope' in entry else {})}
                 for entry in profile.get('entries',[]) if entry.get('has_model_content')]
        if methods:
            meter.skill_guidance=True
            meter.skill_packet={'stage':profile_stage,'compilation_id':compilation.get('compilation_id'),
                'methods':methods,'marker':research_method_context(profile['prompt'],guidance=True)}
    return meter


def _agent_model_usage(agent):
    meter = getattr(agent,'request_budget',None)
    return meter.usage() if meter is not None and (meter.calls or meter.routing_decisions or meter.phase_events or meter.data_events) else agent.last_usage


def _model_budget_pause(state, agent, stage, error, *, report=None, citations=None):
    from app.db.report_delivery import report_binding
    from app.disclosure import projection,redact_text,VERSION as disclosure_version
    session,budget = _apply_llm_usage_to_state(state,stage,_agent_model_usage(agent))
    budget = _clock_pause(state, budget)
    budget['model_stop_reason'] = error.reason
    budget_stop=error.reason in {'token_budget_exhausted','model_time_reservation_exhausted',
        'provider_usage_exceeded_reservation','final_audit_budget_exhausted','root_model_admission_denied'}
    if budget_stop:budget['hard_stop_reason'] = budget.get('hard_stop_reason') or error.reason
    session.update(status='paused',updated_at=utc_now_naive().isoformat())
    session.pop('audit_resume_mode',None)
    session.pop('quality_revision_source',None)
    session.pop('quality_revision_reply',None)
    recoverable=stage=='analyst' and error.reason in {'analysis_output_incomplete','analysis_provider_unavailable','model_output_limit','insufficient_context_budget','analysis_checkpoint_unavailable'}
    route_error=error.reason.startswith('model_rout') or error.reason in {'no_eligible_model_route',
        'model_endpoint_changed','model_context_capability_exceeded'}
    data_error=any(value in error.reason for value in ('data_class','access_credentials','data_governance','report_disclosure'))
    result = {'session':session,'budget_state':budget,'status':'paused',
        'runtime_status':'analysis_paused' if recoverable else 'budget_exhausted' if budget_stop
            else 'report_paused' if stage=='report' else 'analysis_paused',
        'review_status':{**(state.get('review_status') or {}),'blocked':True,'reason':error.reason,
            'output_stage':stage,'report_binding':report_binding(state) if stage=='report' else None,
            'report_payload_kind':('report' if report is not None else 'partial_response') if stage=='report' else None,
            'last_error_category':'data_governance' if data_error else 'model_routing' if route_error else 'budget_exceeded' if budget_stop else 'report_quality' if stage=='report' else 'analysis_incomplete',
            'final_report_audit':getattr(agent,'last_audit',None),
            'partial_model_response':redact_text(getattr(agent,'last_partial_response',None))},
        'agent_trace':[*getattr(agent,'recovery_events',[]),{'agent':stage,'event_type':'agent_error',
            'content':'资料外传范围或访问凭据校验未满足，原材料和用量已保留；请查看研究记录。' if data_error
                else '当前阶段没有满足配置与资料许可的模型，已保留任务；请查看模型配置及研究记录。' if route_error
                else '分析响应未完成，已保留阶段结果，可在原额度与期限内继续。' if recoverable
                else '研究已暂停；已取得资料、阶段结果和用量记录保留。'}]}
    if getattr(agent,'last_workflow',None):result['analysis_workflow']=agent.last_workflow
    if state.get('method_workflow') is not None:
        result.update(method_workflow=state['method_workflow'],research_method_status=state.get('research_method_status'))
    if getattr(error,'routing_change',None):
        result['review_status']['model_configuration_change']=error.routing_change
    if getattr(agent,'last_discovery_findings',None):
        result['organization_result']={**(state.get('organization_result') or {}),**agent.last_discovery_findings}
    result['evidence_access_gaps']=state.get('evidence_access_gaps',[])
    if getattr(agent,'last_context_manifest',None):
        result['organization_result']={**(result.get('organization_result') or state.get('organization_result') or {}),
            stage+'_context':agent.last_context_manifest,
            **({'module_report':agent.last_module_report} if getattr(agent,'last_module_report',None) else {})}
    # A failed binding check cannot replace the retained evidence with the
    # candidate that failed validation. Preserve the previous state on pause.
    if report is not None and error.reason != 'audit_resume_citations_changed':
        safe_report=redact_text(report)
        result.update(final_report=safe_report,citations=projection([item.model_dump() for item in citations or []]))
        if safe_report!=report:
            result['review_status']['disclosure']={'version':disclosure_version,'blocked':True,'requires_reaudit':True}
            result['review_status']['final_report_audit']={**projection(getattr(agent,'last_audit',None) or {}),
                'needs_review':True,'disclosure_requires_revision':True}
    if getattr(agent,'last_writing_plan',None):
        result['organization_result']={**(result.get('organization_result') or state.get('organization_result') or {}),
            'writing_plan':agent.last_writing_plan}
    from app.research_diagnostics import diagnose_stop
    if stage == 'report' and error.reason == 'final_report_needs_revision':
        from app.evidence_discussion import evidence_question
        question = evidence_question({**state, **result})
        if question:
            result['review_status']['evidence_discussion'] = question
            result['agent_trace'][-1]['event_type'] = 'user_input_required'
    diagnosis=diagnose_stop({**state,**result})
    result['review_status']['pause_diagnosis']=diagnosis
    if diagnosis:result['agent_trace'][-1]['content']=diagnosis['summary']
    return result


def _node_identifier(node: PlanNode) -> str:
    return f"{node.node_type}:{node.query.strip().lower()}"


def _tool_retry_limit(budget: dict, defaults: dict, failure_memory: dict | None = None) -> int:
    """Retain an explicit zero and any known original-root retry envelope."""
    for source in (budget, failure_memory or {}, defaults):
        value = source.get('max_retries_per_tool')
        if value is not None:
            return max(0, int(value))
    return 2


def _build_failure_memory(state: ResearchState, dag: DAGDefinition) -> dict[str, Any]:
    """Summarize failures so retries and replanning can avoid repeating mistakes."""
    from app.research_interruption import search_attempts

    attempts = dict(search_attempts(state))
    last_calls = {row['node_id']: row.get('tool_call_id') for row in state.get('node_outcomes') or []
                  if isinstance(row, dict) and row.get('node_id')}
    budget = dict(_research_budget(state))
    max_retries = _tool_retry_limit(state.get('budget_state') or {}, budget, state.get('failure_memory'))
    prior_records={(item.get('node_type'),item.get('query')):item
        for item in (state.get('failure_memory') or {}).get('records',[])}
    records: dict[str, dict[str, Any]] = {}
    repeated_terminal_nodes: list[str] = []

    for node in dag.nodes:
        if node.node_type not in TOOL_NODE_TYPES:
            continue
        key = _node_identifier(node)
        record = records.setdefault(key, {
            "node_type": node.node_type,
            "query": node.query,
            "last_error_category": None,
            "last_error": None,
            "retry_count": 0,
            "terminal_failure": False,
            "repeat_blocked": False,
            "next_retry_at": None,
            "backoff_seconds": 0,
        })
        previous_retry_count = int(record.get("retry_count") or 0)
        record["last_error_category"] = node.last_error_category or record["last_error_category"]
        record["last_error"] = node.last_error or record["last_error"]
        record["retry_count"] = max(previous_retry_count, int(node.retry_count or 0))
        record["terminal_failure"] = bool(record["terminal_failure"] or node.terminal_failure)
        attempted = node.status == StepStatus.FAILED
        exhausted = attempted and record['retry_count'] >= min(max_retries, max(0, int(node.max_retries)))
        if record['terminal_failure'] or exhausted:
            record['repeat_blocked'] = True
            record['next_retry_at'] = None
            record['backoff_seconds'] = 0
            repeated_terminal_nodes.append(node.node_id)
        elif not record['repeat_blocked'] and node.status == StepStatus.FAILED and node.last_error_category:
            operation=(state.get('tool_handoffs',{}).get(node.node_id) or {}).get('operation_id')
            previous=prior_records.get((node.node_type,node.query)) or {}
            same_attempt=(previous.get('retry_count')==int(node.retry_count or 0) and
                previous.get('last_error_category')==node.last_error_category and previous.get('last_error')==node.last_error and
                previous.get('node_id',node.node_id)==node.node_id and previous.get('operation_id',operation)==operation)
            # A checkpoint/re-schedule is not another failed request. Preserve
            # that attempt's original deadline instead of sliding it forever.
            if same_attempt and previous.get('next_retry_at'):
                record['next_retry_at']=previous['next_retry_at']
                record['backoff_seconds']=previous.get('backoff_seconds',0)
            record.update(node_id=node.node_id,operation_id=operation)
            existing_next_retry_at = record.get("next_retry_at")
            if not existing_next_retry_at:
                next_retry_at, backoff_seconds = _compute_next_retry_at(
                    node.last_error_category,
                    int(node.retry_count or 0),
                    _retry_after(attempts.get(last_calls.get(node.node_id), [])) if node.node_type == 'search' else 0,
                )
                record["next_retry_at"] = next_retry_at
                record["backoff_seconds"] = backoff_seconds

    return {
        "records": list(records.values()),
        "max_retries_per_tool": max_retries,
        "repeat_blocked_nodes": sorted(set(repeated_terminal_nodes)),
    }


def _format_failure_memory_notes(failure_memory: dict[str, Any] | None) -> str:
    """Convert failure memory into concise planner hints."""
    if not failure_memory:
        return ""
    records = failure_memory.get("records") or []
    notable = [
        record for record in records
        if record.get("repeat_blocked") or record.get("retry_count", 0) > 0
    ]
    if not notable:
        return ""
    lines = [
        "Avoid repeating known failed tool patterns from this session.",
        "Known failures:",
    ]
    for record in notable[:8]:
        lines.append(
            f"- {record.get('node_type')} | {record.get('query')} | "
            f"error={record.get('last_error_category') or 'unknown'} | "
            f"retries={record.get('retry_count', 0)} | "
            f"repeat_blocked={bool(record.get('repeat_blocked'))} | "
            f"next_retry_at={record.get('next_retry_at')}"
        )
    lines.append("Prefer alternative tools or narrower queries when a pattern is repeat_blocked.")
    return "\n".join(lines)


def _should_retry_node(
    node: PlanNode,
    budget_state: dict[str, Any],
    failure_memory: dict[str, Any] | None,
) -> tuple[bool, str | None]:
    """Decide whether a failed node should be retried automatically."""
    if node.terminal_failure:
        return False, "terminal_failure"
    if node.status != StepStatus.FAILED:
        return False, "not_failed"
    if node.last_error_category is None:
        return False, "missing_error_category"

    max_retries = _tool_retry_limit(budget_state, _research_budget({'output_length': None}), failure_memory)
    max_retries = min(max_retries, max(0, int(node.max_retries)))
    if int(node.retry_count or 0) >= max_retries:
        return False, "max_retries_reached"

    record = None
    for item in (failure_memory or {}).get("records", []):
        if item.get("node_type") == node.node_type and item.get("query") == node.query:
            record = item
            break
    if record and record.get("repeat_blocked"):
        return False, "repeat_blocked"

    retryable_categories = RETRYABLE_ERROR_CATEGORIES
    if node.last_error_category not in retryable_categories:
        return False, "non_retryable_category"
    if (budget_state.get('max_tool_calls') is not None
            and int(budget_state.get('used_tool_calls') or 0) >= int(budget_state['max_tool_calls'])):
        return False, "no_requests_remaining"
    if record and record.get("next_retry_at"):
        try:
            wait = (datetime.fromisoformat(str(record["next_retry_at"])) - utc_now_naive()).total_seconds()
            remaining = math.inf if budget_state.get('unlimited') else float(budget_state.get('max_wall_clock_seconds', math.inf)) - float(
                budget_state.get('elapsed_wall_clock_seconds', 0))
            if wait >= remaining or wait > 60:
                return False, "retry_outside_deadline"
            if wait > 0:
                return False, "backoff_active"
        except (TypeError, ValueError):
            return False, "invalid_retry_deadline"
    return True, None


def _base_backoff_seconds(error_category: str | None) -> int:
    mapping = {
        "timeout": 2,
        "network": 2,
        "temporary_db": 2,
        "tool_result_timeout_unknown": 3,
        "upstream_5xx": 3,
        "upstream_error": 3,
        "upstream_429": 5,
        "rate_limited": 5,
    }
    return mapping.get(error_category or "", 2)


def _retry_after(attempts: list[dict]) -> float:
    wait = 0.0
    for attempt in attempts:
        detail = attempt.get('diagnostics') or {}
        status = detail.get('http_status')
        delay = detail.get('retry_after_seconds')
        if (attempt.get('channel') == 'web' and type(delay) in {int, float} and 0 <= delay <= 86400
                and (attempt.get('error_category') == 'rate_limited' or status == 429
                     or (isinstance(status, int) and 500 <= status < 600))):
            wait = max(wait, delay)
    return wait


def _compute_next_retry_at(error_category: str | None, retry_count: int, retry_after: float = 0) -> tuple[str, float]:
    """Jitter local waits, without shortening a service's Retry-After."""
    base = _base_backoff_seconds(error_category)
    exponent = min(6, max(0, retry_count - 1))
    local_wait = min(round(base * (2 ** exponent) * random.uniform(0.9, 1.1), 3), 60)
    backoff_seconds = max(local_wait, math.ceil(retry_after))
    next_retry_at = utc_now_naive() + timedelta(seconds=backoff_seconds)
    return next_retry_at.isoformat(), backoff_seconds


def _result_count(node: PlanNode) -> int:
    if not node.result:
        return 0
    results = node.result.get("results")
    return len(results) if isinstance(results, list) else int(node.result.get('result_count') or 0)


def _search_error_category(attempts: list[dict]) -> str | None:
    """An unavailable fallback cannot replace the error of a real request."""
    row = next((a for a in reversed(attempts) if a.get('call_count', 0) > 0), attempts[-1])
    category = row.get('error_category')
    if row.get('channel') != 'web':
        return category
    status = (row.get('diagnostics') or {}).get('http_status')
    if status == 429 and category == 'rate_limited':
        return 'upstream_429'
    if category == 'upstream_error' and isinstance(status, int):
        if 500 <= status < 600:
            return 'upstream_5xx'
        if 400 <= status < 500:
            return 'unsupported_input'
    return category


def _classify_error_category(error: str | None) -> str:
    """Map runtime failures into retryable/terminal governance buckets."""
    return _unified_classify_error_category(error)


def _is_terminal_error_category(category: str | None) -> bool:
    return _unified_is_terminal_error_category(category)


def _make_node_outcome(
    *,
    node_id: str,
    tool_history: dict[str, Any],
    tool_name: str,
    status: str,
    retry_count: int = 0,
    error_category: str | None = None,
    error_message: str | None = None,
    result_count: int = 0,
    approval_request_id: str | None = None,
) -> dict[str, Any]:
    tool_call = (tool_history.get("tool_calls") or [{}])[-1]
    outcome = NodeOutcome(
        node_id=node_id,
        tool_call_id=tool_call.get("call_id"),
        tool_name=tool_name,
        status=status,
        error_category=error_category,
        error_message=error_message,
        retry_count=retry_count,
        tokens_used=int(tool_call.get("tokens_used") or 0),
        cost_usd=float(tool_call.get("cost_usd") or 0.0),
        result_count=result_count,
        approval_request_id=approval_request_id,
    )
    return outcome.model_dump()


def _make_approval_request(
    *,
    node_id: str,
    tool_name: str,
    reason: str,
    request_payload: dict[str, Any],
    risk_level: str = "high",
    state: ResearchState | None = None,
    node: PlanNode | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "approval_id": f"ap-{node_id}-{tool_name}-{int(time.time() * 1000)}",
        "node_id": node_id,
        "tool_name": tool_name,
        "risk_level": risk_level,
        "reason": reason,
        "request_payload": request_payload,
        "status": "pending",
        "requested_at": utc_now_naive().isoformat(),
    }
    if state is not None and node is not None:
        auth_version = int((state.get("session") or {}).get("auth_version", 1) or 1)
        policy_version = str((state.get("plan_manifest") or {}).get("plan_version") or "v1")
        record["auth_version"] = auth_version
        record["policy_version"] = policy_version
        record["action_digest"] = approval_digest(
            state,
            node,
            tool_name,
            request_payload,
            auth_version=auth_version,
            policy_version=policy_version,
        )
        record["rendered_summary_json"] = approval_summary(
            node,
            tool_name,
            request_payload,
            reason=reason,
            risk_level=risk_level,
        )
    return record


# ==============================================================
# 主题 2 & 3: 工具调用追踪装饰器
# ==============================================================

def track_tool_call(agent_type: AgentType, tool_name: str):
    """
    装饰器：追踪工具调用（主题 3）。

    在节点函数执行时记录 ToolCallRecord，
    方便后续分析和优化工具使用效率。
    """
    def decorator(func):
        async def async_wrapper(state: ResearchState, *args, **kwargs) -> dict:
            agent_str = agent_type.value
            call_record = ToolCallRecord(
                agent_type=agent_type,
                tool_name=tool_name,
                args={"task_id": state.get("task_id"), "query": state.get("user_query")},
                status="running",
            )

            # 记录开始
            state.setdefault("tool_histories", [])
            history = ToolInvocationHistory(
                agent_type=agent_type,
                tool_calls=[call_record],
            )
            state["tool_histories"].append(history.model_dump())

            try:
                start_time = time.perf_counter()
                result = await func(state, *args, **kwargs)
                if (state["tool_histories"]
                        and state["tool_histories"][-1].get("agent_type") == agent_str):
                    state["tool_histories"][-1]["tool_calls"][-1]["status"] = "success"
                    state["tool_histories"][-1]["tool_calls"][-1]["completed_at"] = utc_now_naive().isoformat()
                    state["tool_histories"][-1]["tool_calls"][-1]["duration_ms"] = int((time.perf_counter() - start_time) * 1000)
                    state["tool_histories"][-1]["tool_calls"][-1]["result_summary"] = str(result)[:200]
                return result
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
                if (state["tool_histories"]
                        and state["tool_histories"][-1].get("agent_type") == agent_str):
                    state["tool_histories"][-1]["tool_calls"][-1]["status"] = "error"
                    state["tool_histories"][-1]["tool_calls"][-1]["completed_at"] = utc_now_naive().isoformat()
                    state["tool_histories"][-1]["tool_calls"][-1]["error"] = str(e)
                raise

        def sync_wrapper(state: ResearchState, *args, **kwargs) -> dict:
            agent_str = agent_type.value
            call_record = ToolCallRecord(
                agent_type=agent_type,
                tool_name=tool_name,
                args={"task_id": state.get("task_id"), "query": state.get("user_query")},
                status="running",
            )

            state.setdefault("tool_histories", [])
            history = ToolInvocationHistory(
                agent_type=agent_type,
                tool_calls=[call_record],
            )
            state["tool_histories"].append(history.model_dump())
            try:
                start_time = time.perf_counter()
                result = func(state, *args, **kwargs)
                if (state["tool_histories"]
                        and state["tool_histories"][-1].get("agent_type") == agent_str):
                    state["tool_histories"][-1]["tool_calls"][-1]["status"] = "success"
                    state["tool_histories"][-1]["tool_calls"][-1]["completed_at"] = utc_now_naive().isoformat()
                    state["tool_histories"][-1]["tool_calls"][-1]["duration_ms"] = int((time.perf_counter() - start_time) * 1000)
                    state["tool_histories"][-1]["tool_calls"][-1]["result_summary"] = str(result)[:200]
                return result
            except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
                if (state["tool_histories"]
                        and state["tool_histories"][-1].get("agent_type") == agent_str):
                    state["tool_histories"][-1]["tool_calls"][-1]["status"] = "error"
                    state["tool_histories"][-1]["tool_calls"][-1]["completed_at"] = utc_now_naive().isoformat()
                    state["tool_histories"][-1]["tool_calls"][-1]["error"] = str(e)
                raise

        if asyncio.iscoroutinefunction(func):
            return async_wrapper
        return sync_wrapper

    return decorator


def _make_tool_history(
    *,
    agent_type: AgentType,
    tool_name: str,
    task_id: str | None,
    query: str,
) -> dict[str, Any]:
    """Create a structured tool history entry for a single tool invocation."""
    history = ToolInvocationHistory(
        agent_type=agent_type,
        tool_calls=[ToolCallRecord(
            agent_type=agent_type,
            tool_name=tool_name,
            args={
                "task_id": task_id,
                "query": query,
            },
            safety_json={
                "source": "harness_tool_layer",
                "audited": True,
            },
            status="running",
        )],
    )
    return history.model_dump()


def _append_trace_event(
    state: ResearchState,
    event_type: EventType,
    agent: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit both agent trace and SSE-friendly state updates for the UI."""
    from app.graph.state import AgentEvent

    event = AgentEvent(agent=agent, event_type=event_type.value, content=content).model_dump()
    if metadata:
        event.update(metadata)
    handoff=state.get('tool_handoff') or {}
    if handoff.get('node_id'):
        event.setdefault('node_id',handoff['node_id'])
    from app.disclosure import projection
    event=projection(event)
    state.setdefault("agent_trace", []).append(event)
    from app.observability.trace import publish_live_event
    publish_live_event(state,event)
    return event


def _finish_tool_history(
    history: dict[str, Any],
    *,
    status: str,
    result_summary: str | None = None,
    error: str | None = None,
) -> None:
    """Finalize a structured tool history entry."""
    tool_call = history["tool_calls"][-1]
    tool_call["status"] = status
    tool_call["completed_at"] = utc_now_naive().isoformat()
    started_at = datetime.fromisoformat(tool_call["started_at"])
    tool_call["duration_ms"] = int((utc_now_naive() - started_at).total_seconds() * 1000)
    from app.disclosure import redact_text
    if result_summary is not None:
        tool_call["result_summary"] = redact_text(result_summary)[:200]
    if error is not None:
        tool_call["error"] = redact_text(error)


def _update_tool_safety(history: dict[str, Any], **metadata: Any) -> None:
    """Merge structured safety metadata into the current tool call audit record."""
    tool_call = history["tool_calls"][-1]
    safety = dict(tool_call.get("safety_json") or {})
    for key, value in metadata.items():
        if value is not None:
            safety[key] = value
    tool_call["safety_json"] = safety


# ==============================================================
# 主题 1 & 2: Planner Node - DAG 生成
# ==============================================================

def planner_node(state: ResearchState) -> dict:
    """
    Planner Agent: 将用户查询转换为可执行的 DAG（主题 1 & 2）。

    主题 1: 这是自主研究工作流的起点
    主题 2: Planner 生成研究计划的 DAG 结构

    输入: user_query
    输出: dag（序列化的 DAGDefinition）, agent_trace
    """
    from app.agents.planner import PlannerAgent
    from app.observability.trace import EventType, emit_event

    # 追踪事件
    emit_event(state, EventType.AGENT_START, "planner", f"Planning research for: {state['user_query']}")

    # 调用 Planner Agent 生成 DAG
    agent = PlannerAgent()
    agent.stage_skill_compilation=_skill_context(state).get('stage_compilation')
    agent.request_budget = _stage_model_budget(state,'planner')
    agent.model_routing=state.get('model_routing')
    agent.research_strategy=(state.get('query_understanding') or {}).get('research_strategy')
    planner_recovery=(state.get('session') or {}).get('planner_recovery') or {}
    agent.recovered_throttling=(planner_recovery.get('reason')=='provider_throttled_fixed_workflow'
        and planner_recovery.get('execution_id')==(state.get('session') or {}).get('execution_id'))
    from app.research_learning import planner_learning_hints
    cross_task_episodes = (state.get("session") or {}).get("cross_task_episodes")
    planning_hints = (
        _format_failure_memory_notes(state.get("failure_memory"))
        + '\n'
        + planner_learning_hints(state, cross_task_episodes=cross_task_episodes)
    )
    try:
        dag: DAGDefinition = agent.create_dag(
            state['user_query'], query_contract=_plan_contract(state),
            planning_strategy=_effective_planning_policy(state).strategy,
            query_type=(state.get('query_understanding') or {}).get('query_type'),
            analysis_depth=((state.get('query_understanding') or {}).get('slots') or {}).get('depth', 'auto'),
            scope_contract=(state.get('query_understanding') or {}).get('scope_contract'),
            guardrail_decision=state.get('guardrail_decision'),
            planning_hints=planning_hints or None, skill_prompt=_skill_prompt(state, 'planner') or None,
            planner_hints=_agent_skill_hints(state, "planner"),use_internal_docs=bool(state.get("use_internal_docs", False)),
            rag_group=state.get("rag_group"),organization_research=state.get("organization_research"))
    except TokenBudgetExceeded as error:
        return _model_budget_pause(state,agent,'planner',error)
    dag = apply_source_policy(dag, state["user_query"], use_internal_docs=bool(state.get("use_internal_docs", False)))
    dag = seed_organization_sources(dag, state.get("organization_research"))
    dag, manifest = _compile_execution_plan(state, dag, agent, agent.last_plan_reason)
    decision = build_guardrail_decision(_guardrail_question(state), user_confirmed=state.get("user_confirmed", False))
    record_guardrail_event(
        state,
        agent="planner",
        event_type="guardrail_decision",
        content="planner routed",
        metadata=decision.model_dump(),
    )

    # 追踪 DAG 生成
    emit_event(
        state, EventType.AGENT_COMPLETE, "planner",
        f"Generated DAG '{dag.dag_name}' with {len(dag.nodes)} nodes, "
        f"execution order: {dag.get_executable_order()}"
    )

    # 更新会话元数据
    session = state.get("session", {})
    session.pop('planner_recovery',None)
    session["updated_at"] = utc_now_naive().isoformat()
    session, budget_state = _apply_llm_usage_to_state(state, "planner", _agent_model_usage(agent))
    if budget_state.get("active_elapsed_seconds") is None and int(budget_state.get("elapsed_wall_clock_seconds") or 0) <= 5:
        budget_state["active_elapsed_seconds"] = round(float(budget_state.get("elapsed_wall_clock_seconds") or 0.0), 3)
        budget_state["segment_started_at"] = utc_now_naive().isoformat()
        budget_state.setdefault("paused_seconds_total", 0.0)

    return {
        "dag": serialize_dag(dag),
        'plan_manifest': manifest,
        'plan_history': [*(state.get('plan_history') or []), {key: manifest[key] for key in ('plan_version','revision','reason','strategy','adjustments')}][-32:],
        'agent_trace': [_append_trace_event(state, EventType.AGENT_COMPLETE, 'planner',
            '研究计划已编译；步骤与调整原因可查看。', {'plan_manifest':manifest,'kind':'plan_ready'})],
        "status": TaskStatus.RUNNING.value,
        "session": session,
        "budget_state": budget_state,
        "guardrail_decision": decision.model_dump(),
        "failure_memory": state.get("failure_memory"),
        "skill_context": _skill_context(state),
    }


# ==============================================================
# Wave-3: Multi-Wave Wide-Web Sweep Node (100-350+ Webpage Scale)
# ==============================================================

def _web_sweep_query(node):
    """Keep explicit reads and platform-specific operations with their selected tools."""
    from app.channels.catalog import route_query

    if node.waiting_approval or node.source_ids or "://" in node.query:
        return ""
    channel, action, query = route_query(node.query)
    return query if (channel, action) == ("web", "search") else ""


def _ready_sweep_nodes(state, dag):
    completed = set(state.get("completed_nodes") or [])
    completed.update(n.node_id for n in dag.nodes if n.status == StepStatus.DONE)
    failed = {n.node_id for n in dag.nodes if n.status in (StepStatus.FAILED, StepStatus.SKIPPED)}
    version = (state.get("plan_manifest") or {}).get("plan_version")
    outcomes = {o["node_id"]: o for o in state.get("node_outcomes", []) if o.get("node_id")
                and (not version or o.get("plan_version") in (None, version))}
    return [n for n in dag.nodes if n.node_type == "search" and n.status == StepStatus.PENDING
            and n.node_id not in completed and not failed.intersection(n.depends_on)
            and _web_sweep_query(n)
            and condition_decision(n, completed, outcomes) == "run"]


def _sweep_allowance(state, scope):
    """Size the whole multi-wave operation, preserving tighter worker and root limits."""
    calls, seconds = _channel_budget(state, [])
    if not (state.get("budget_state") or {}).get("unlimited"):
        return calls, seconds
    from app.wide_web_crawler import DEFAULT_FETCH_TIMEOUT, MAX_REDIRECTS, MAX_BROWSER_FALLBACKS
    # An engine request and a page read are separate operations. Charge redirects
    # to this same pool, with capacity for up to seven providers per query.
    waves = min(6, max(1, int(scope.get("crawl_waves") or 4)))
    queries = min(16, max(1, int(scope.get("queries_per_wave") or 14)))
    from app.query_scale import MAX_DISCOVERED_URLS
    candidates = min(MAX_DISCOVERED_URLS, max(1, int(scope.get("target_discovered_urls") or 260)))
    concurrency = min(32, max(1, int(scope.get("fetch_concurrency") or 20)))
    dispatches = waves * queries * 7 + candidates
    if "channel_call_allowance" not in state:
        calls = max(calls, dispatches * (1 + MAX_REDIRECTS) + MAX_BROWSER_FALLBACKS)
    # Include another pass for extraction, redirects and slower providers.
    seconds = max(seconds, 2 * math.ceil(dispatches / concurrency) * DEFAULT_FETCH_TIMEOUT)
    return calls, seconds


def _public_sweep_satisfied(state):
    """A completed public sweep covers optional lead expansion for this plan only."""
    crawl = state.get("crawl_telemetry") or {}
    return (crawl.get("target_reached") is True and not state.get("organization_research")
            and crawl.get("swept_plan_version") == (state.get("plan_manifest") or {}).get("plan_version"))


def _open_read_slots(state):
    """Bound automatic public follow-ups. Specific source requests have their own DAG nodes."""
    from app.evidence_selection import _read_pages

    supplement = (state.get('session') or {}).get('discussion_acquisition')
    if supplement:
        return supplement['max_reads']
    scope = (state.get("query_understanding") or {}).get("scope_contract") or {}
    target = int(scope.get("target_fetched_pages") or 0)
    if not target or state.get("organization_research") or not state.get("crawl_telemetry"):
        return None
    rows = state.get("collected_evidence") or []
    reads, _ = _read_pages(rows)
    wide = sum((rows[n - 1].get("acquisition") or {}).get("format") == "wide_web_page" for n in reads)
    scheduled = len((state.get("plan_manifest") or {}).get("source_reads") or [])
    return max(0, target - max(len(reads), wide + scheduled))


def _filter_public_supplements(state, admitted):
    """Filter only automatic web discovery after binding and before downstream evidence use."""
    slots = _open_read_slots(state)
    if slots is None or not admitted["collected_evidence"]:
        return
    from app.data_governance import effective_context, source_observation
    from app.evidence_selection import _web_page_identity
    from app.web_focus import content_matches
    if effective_context(state).get("data_class") != "public":
        return

    queries = {node.node_id: _web_sweep_query(node) for node in deserialize_dag(state["dag"]).nodes
               if node.node_type == "search"}
    automatic_reads = {row["node_id"] for row in (state.get("plan_manifest") or {}).get("source_reads", [])
                       if row.get("node_id") and not row.get("public_work_read")}
    receipts = {op: row for op, row in admitted["accepted_tool_operations"].items()
                if op not in (state.get("accepted_tool_operations") or {})
                and (queries.get(row.get("node_id")) or row.get("node_id") in automatic_reads)}
    origins = {eid: row["node_id"] for row in receipts.values() for eid in row.get("evidence_ids", [])}
    if not origins:
        return
    existing = state.get("collected_evidence") or []
    seen = {_web_page_identity(row) for row in existing}
    seen.update((row.get("acquisition") or {}).get("landing_url") for row in existing)
    prior_leads = {eid for receipt in (state.get("accepted_tool_operations") or {}).values()
                   if receipt.get("plan_version") == (state.get("plan_manifest") or {}).get("plan_version")
                   and queries.get(receipt.get("node_id")) for eid in receipt.get("evidence_ids", [])}
    slots -= sum(row.get("evidence_id") in prior_leads and
                 (row.get("acquisition") or {}).get("coverage") == "discovery_only" for row in existing)
    dropped = set()
    for row in admitted["collected_evidence"]:
        origin = origins.get(row.get("evidence_id"))
        if (not origin or row.get("source_channel") != "web"
                or source_observation(row)["data_class"] != "public"):
            continue
        text = f"{row.get('source_title', '')} {row.get('content', '')}"
        if origin in automatic_reads:
            if not content_matches(state["user_query"], state["user_query"], text):
                dropped.add(row["evidence_id"])
            continue
        if (row.get("acquisition") or {}).get("coverage") != "discovery_only":
            continue
        url = _web_page_identity(row)
        if (slots <= 0 or not url or url in seen or
                not content_matches(state["user_query"], queries[origin], text, discovery=True)):
            dropped.add(row["evidence_id"])
        else:
            seen.add(url)
            slots -= 1
    if not dropped:
        return
    admitted["collected_evidence"] = [row for row in admitted["collected_evidence"]
                                      if row["evidence_id"] not in dropped]
    for receipt in receipts.values():
        ids = receipt.get("evidence_ids", [])
        ids[:] = [eid for eid in ids if eid not in dropped]
    for outcome in admitted["node_outcomes"]:
        receipt = receipts.get(outcome.get("operation_id"))
        if receipt and outcome.get("status") == "success":
            outcome["result_count"] = len(receipt["evidence_ids"])
    admitted["agent_trace"].append({
        "agent": "search", "event_type": "result_selection", "discarded_leads": len(dropped),
        "content": f"按研究主题、已读网址及正文缺口筛选，排除 {len(dropped)} 条补充材料。",
    })


def _retained_web_reads(state):
    """Use only current, retained public web bodies as input to incremental discovery."""
    from collections import Counter
    from app.data_governance import source_observation
    from app.evidence_selection import _read_pages
    from app.wide_web_crawler import canonicalize_url

    rows = [row for row in state.get("collected_evidence") or []
            if (row.get("acquisition") or {}).get("format") == "wide_web_page" or (
                row.get("source_channel") == "web" and row.get("collected_by") == "browser"
                and source_observation(row)["data_class"] == "public")]
    reads, _ = _read_pages(rows)
    retained, seen, domains = [], set(), Counter()
    for index in sorted(reads):
        row = rows[index - 1]
        canonical = canonicalize_url(row["source_url"])
        if not canonical or canonical[0] in seen:
            continue
        retained.append(row)
        seen.add(canonical[0])
        domains[canonical[1]] += 1
        for field in ("landing_url", "requested_url", "final_url"):
            original = (row.get("acquisition") or {}).get(field)
            if original and (origin := canonicalize_url(original)):
                seen.add(origin[0])
    return retained, seen, dict(domains)


def _new_sweep_evidence(state, candidates, retained_urls):
    """Never revise an existing ledger entry or issue fresh receipts for retained reads."""
    from app.wide_web_crawler import canonicalize_url

    ids = {row.get("evidence_id") for row in state.get("collected_evidence") or []}
    ids.update((state.get("evidence_ledger") or {}).get("events") or {})
    seen = set(retained_urls)
    fresh = []
    for item in candidates:
        canonical = canonicalize_url(item.source_url)
        if item.evidence_id in ids or not canonical or canonical[0] in seen:
            continue
        ids.add(item.evidence_id)
        seen.add(canonical[0])
        fresh.append(item)
    return fresh


def _sweep_discoveries(state, sweep, retained):
    """Union candidate identities without treating a second appearance as discovery."""
    from app.data_governance import read_identity
    from app.wide_web_crawler import canonicalize_url

    identities = dict(state.get("wide_discoveries") or {})
    leads = getattr(sweep.get("crawl_result"), "leads", [])
    for url in [*(row["source_url"] for row in retained), *(lead.canonical_url for lead in leads)]:
        if canonical := canonicalize_url(url):
            identities[read_identity(canonical[0])] = canonical[1]
    return identities


def _skip_covered_searches(state, dag, pending, completed, fetched_count, *, repeated_only=False, exhausted=False, discovery_limit=False):
    from app.observability.trace import EventType
    # Missing outcomes would be interpreted as "no evidence" by a conditional child.
    condition_inputs = {dependency for child in dag.nodes if child.condition != "always"
                        and child.status == StepStatus.PENDING for dependency in child.depends_on}
    trace = []
    for node in pending:
        if (node.status != StepStatus.PENDING or node.condition != "always"
                or node.depends_on or node.node_id in condition_inputs):
            continue
        node.status = StepStatus.SKIPPED
        if discovery_limit:
            node.last_error_category = "wide_web_discovery_limit"
            message = f"已达到候选网址上限，取得 {fetched_count} 页正文。停止新增开放搜索，保留尚未补齐的证据缺口。"
        elif exhausted:
            node.last_error_category = "wide_web_query_exhausted"
            message = f"已用完本轮检索计划，实际取得 {fetched_count} 页正文。此检索词已派发，未单独补齐，保留缺口。"
        elif repeated_only:
            node.last_error_category = "wide_web_query_already_read"
            message = "同一检索词已取得原文节选，跳过重复的开放检索。"
        else:
            node.last_error_category = "wide_web_target_reached"
            message = f"已取得 {fetched_count} 页正文，跳过本轮重复的开放检索。"
        completed.add(node.node_id)
        trace.append(_append_trace_event(
            state, EventType.AGENT_COMPLETE, "wide_web_sweep",
            message,
            {"kind": "step_skipped", "node_id": node.node_id, "reason": node.last_error_category},
        ))
    return trace


def _should_run_wide_web_sweep(state: ResearchState) -> bool:
    """Enable multi-wave wide-web sweep for comprehensive/deep_web public tasks."""
    from app.data_governance import effective_context
    from app.organization_corpus import source_scope
    from app.query_scale import is_wide_web_enabled

    scope_contract = (state.get("query_understanding") or {}).get("scope_contract")
    if not is_wide_web_enabled(scope_contract):
        return False
    if effective_context(state).get("data_class") != "public":
        return False
    org_config = state.get("organization_research")
    if ((org_config or {}).get("corpus") or {}).get("collection_mode") == "seeds_only":
        return False
    if source_scope(org_config):
        return False
    decision_dict = state.get("guardrail_decision")
    enabled_tools = _effective_tool_allowlist(state, decision_dict or {})
    if "search" not in enabled_tools or "browser" not in enabled_tools:
        return False
    require_approval, _ = should_require_action_approval(
        tool_name="duckduckgo_search",
        decision=build_guardrail_decision(
            _guardrail_question(state),
            user_confirmed=state.get("user_confirmed", False),
        ) if decision_dict else None,
        readonly=True,
    )
    if require_approval:
        return False
    if _build_budget_state(state).get("hard_stop_reason"):
        return False
    plan_version = (state.get("plan_manifest") or {}).get("plan_version")
    if plan_version and (state.get("crawl_telemetry") or {}).get("swept_plan_version") == plan_version:
        return False
    if not state.get("dag"):
        return False
    dag = deserialize_dag(state["dag"])
    return bool(_ready_sweep_nodes(state, dag))


def _public_fetch_failures(result):
    """Count final per-URL failures without exposing URLs or arbitrary exception text."""
    import re
    from collections import Counter

    known = {
        "ConnectError", "ConnectTimeout", "ReadError", "ReadTimeout", "TimeoutError",
        "RemoteProtocolError", "PoolTimeout", "egress_dns_temporary", "egress_dns_resolution_failed",
        "egress_non_public_ip_blocked", "host_circuit_open", "request_budget_exhausted",
        "publication_already_read", "publication_site_limit", "abstract_only", "repository_record_only",
        "pdf_incomplete_or_invalid", "pdf_extraction_failed", "empty_extracted_content",
        "not_substantive_or_irrelevant", "publication_navigation_only", "publication_contents_only",
        "fetch_failed",
    }
    counts = Counter()
    for reason in (getattr(result, "failed_urls", None) or {}).values():
        safe = reason in known or re.fullmatch(r"(?:http_status|publication_unavailable)_[1-5][0-9]{2}", reason or "")
        counts[reason if safe else "other"] += 1
    return dict(counts)


def _crawl_task_totals(previous, current, waves):
    # The scheduler and tool history need plan-local costs. Only the delivery
    # view should add earlier sweeps, never the individual wave snapshots.
    totals = {"sweeps": int(previous.get("sweeps", bool(previous))) + 1,
              "waves_completed": int(previous.get("waves_completed") or 0) + waves}
    for key in ("requests_dispatched", "queries_dispatched", "provider_calls", "failed_total",
                "elapsed_ms", "cache_hits", "index_reads", "stream_screened_pages",
                "browser_attempts", "browser_errors"):
        totals[key] = int(previous.get(key) or 0) + int(current.get(key) or 0)
    first = previous.get("time_to_first_page_ms")
    if first is None and current.get("time_to_first_page_ms") is not None:
        first = int(previous.get("elapsed_ms") or 0) + int(current["time_to_first_page_ms"])
    totals["time_to_first_page_ms"] = first
    failures = dict(previous.get("fetch_failures") or {})
    for reason, count in (current.get("fetch_failures") or {}).items():
        failures[reason] = failures.get(reason, 0) + count
    totals["fetch_failures"] = failures
    return totals


async def wide_web_sweep_node(state: ResearchState) -> dict:
    """Multi-wave concurrent wide-web crawl + fast-fetch node (100-350+ URLs, 40-100 pages)."""
    from collections import Counter

    from app.agents.search import SearchAgent
    from app.data_governance import sensitive_url
    from app.execution_control import check_execution
    from app.observability.sse_manager import get_sse_manager
    from app.observability.trace import EventType
    from app.channels.execution import public_url

    check_execution()
    session_id = str(state.get("task_id") or "")
    owner_id = (state.get("session") or {}).get("owner_id")
    await refresh_kill_switches()
    SearchAgent._check_wide_web_control(owner_id=owner_id, session_id=session_id, tool_name="wide_web_crawl")

    if not _should_run_wide_web_sweep(state):
        return {}

    dag = deserialize_dag(state["dag"])
    # Normalize legacy pre-ledger counts before adding this sweep's operations.
    state = {**state, "budget_state": _build_budget_state(state)}
    understanding = state.get("query_understanding") or {}
    scope_contract = understanding.get("scope_contract") or {}
    remaining_calls, remaining_seconds = _sweep_allowance(state, scope_contract)
    deadline = time.monotonic() + remaining_seconds
    pending_search_nodes = _ready_sweep_nodes(state, dag)[:remaining_calls]
    if not pending_search_nodes or remaining_seconds <= 0:
        return {}

    from app.data_governance import network_context as _build_network_context
    network_context = (state.get("query_understanding") or {}).get("network_context") or _build_network_context(state)
    seed_queries = [{"query": _web_sweep_query(node), "facet": "plan_seed"} for node in pending_search_nodes]
    plan_version = (state.get("plan_manifest") or {}).get("plan_version") or "v1"
    target = int(scope_contract.get("target_fetched_pages") or 0)
    retained, seen_urls, prior_domains = _retained_web_reads(state)
    previous_queries = set(state.get("wide_search_terms") or [])
    discovery_cap = int(scope_contract.get("target_discovered_urls") or 0)
    # A direct browser node may have added new originals between sweeps.
    # Wide reads have already spent a discovery slot in their own batch.
    prior = _sweep_discoveries(state, {}, [
        row for row in retained if (row.get("acquisition") or {}).get("format") != "wide_web_page"
    ])
    prior_count = len(prior)
    capped = bool(discovery_cap and prior_count >= discovery_cap)
    enough_pages = bool(target and len(retained) >= target)
    if (enough_pages or capped) and not state.get("organization_research"):
        from app.evidence_selection import compute_crawl_coverage_summary
        telemetry = dict(state.get("crawl_telemetry") or {})
        if prior:
            from app.web_focus import source_site
            telemetry["discovered_domains"] = len({source_site(host) for host in prior.values()})
        coverage = compute_crawl_coverage_summary(retained, telemetry)
        telemetry.update(swept_plan_version=plan_version, target_reached=enough_pages, target_fetched_pages=target,
                         discovery_limit_reached=capped,
                         discovered_total=prior_count or int(telemetry.get("discovered_total") or 0),
                         fetched_total=len(retained), new_pages=0, retained_pages=len(retained),
                         **{k: coverage[k] for k in ("unique_domains", "discovered_domains",
                                                      "complete_pages", "truncated_pages", "top_domains")})
        completed = set(state.get("completed_nodes") or [])
        trace = _skip_covered_searches(state, dag, pending_search_nodes, completed, len(retained),
                                       discovery_limit=capped and not enough_pages)
        return {"dag": serialize_dag(dag), "completed_nodes": list(completed), "agent_trace": trace,
                "crawl_telemetry": telemetry, "fetched_pages_count": len(retained),
                "wide_discoveries": prior, "discovered_urls_count": telemetry["discovered_total"]}
    revision_count = int(state.get("revision_count") or 0)
    manifest = state.get("plan_manifest") or {}
    lineages = {}
    if manifest.get("execution_id") and "revision" in manifest:
        from app.planning_control import make_handoff
        # Bind every seed to the exact network context sent to this sweep.
        # Reclassifying all retained bodies twice per seed is redundant. Do
        # not persist this derived context or reuse it after evidence changes.
        dispatch = {**state, "query_understanding": {**understanding, "network_context": network_context}}
        lineages = {node.node_id: make_handoff(dispatch, node, call_allowance=remaining_calls,
                    seconds=remaining_seconds) for node in pending_search_nodes}

    start_event = _append_trace_event(
        state,
        EventType.AGENT_START,
        "wide_web_sweep",
        f"启动多波次全网深潜扫源（初始种子查询 {len(seed_queries)} 条）",
        {"kind": "wide_web_start", "seed_query_count": len(seed_queries)},
    )
    tool_history = _make_tool_history(
        agent_type=AgentType.SEARCH,
        tool_name="wide_web_crawl",
        task_id=session_id,
        query=state["user_query"],
    )

    sse = get_sse_manager()
    last_saved, last_pages = None, 0
    previous = state.get("crawl_telemetry") or {}
    prior_costs = previous.get("task_totals") or previous
    sweep_number = int(prior_costs.get("sweeps", bool(prior_costs))) + 1
    browser_attempts = 0
    browser_errors = 0
    sweep_browser = None
    from app.wide_web_crawler import WideWebCrawler, MAX_BROWSER_FALLBACKS

    async def _telemetry_cb(payload: dict[str, Any], persist: bool) -> None:
        nonlocal last_saved, last_pages
        if not session_id:
            return
        try:
            now = time.monotonic()
            pages = int(payload.get("fetched_total") or 0)
            persist = (persist or last_saved is None or pages >= last_pages + 5 or now-last_saved >= 1.5
                       or payload.get("phase") in {"wave_complete", "completed"})
            if persist:
                last_saved, last_pages = now, pages
            await sse.publish(session_id, "web_crawl_wave", {**payload, "sweep_number": sweep_number},
                              persist=persist)
        except Exception:
            logger.debug("Non-fatal web_crawl_wave SSE publish error", exc_info=True)

    async def _browser_fallback(url: str) -> str | None:
        nonlocal browser_attempts, browser_errors, sweep_browser
        if (not url or sensitive_url(url) or time.monotonic() >= deadline
                or browser_attempts >= min(remaining_calls, MAX_BROWSER_FALLBACKS)):
            return None
        browser_attempts += 1  # Crawler reserves the shared request before calling us.
        try:
            await asyncio.to_thread(public_url, url, resolve=True, deadline=deadline)
            from app.agents.browser import BrowserAgent
            check_execution()
            if time.monotonic() >= deadline:
                return None
            # The sweep owns one lazy driver. Each page still gets a separate
            # gateway, request allowance and isolated browser context.
            if sweep_browser is None:
                sweep_browser = BrowserAgent()
            result = await sweep_browser.open_and_browse(
                url, user_query=state["user_query"], extraction_level="deep", max_chars=12000,
                max_calls=1, timeout_seconds=max(0.001, deadline - time.monotonic()))
            if result and result.extracted_content and not result.error_message:
                return str(result.extracted_content)
            browser_errors += 1
        except ExecutionControlSignal:
            raise
        except Exception as exc:
            browser_errors += 1
            logger.warning("Wide-web browser fallback failed: %s", type(exc).__name__)
        return None

    agent = SearchAgent()
    crawler = None
    policy_version = network_context.get("policy_id") or (state.get("guardrail_decision") or {}).get("policy_version")
    try:
        # Keep the request counter reachable even if a wave times out or raises.
        scope = scope_contract or {}
        from app.crawl_cache import get_research_cache
        crawler = WideWebCrawler(
            session_id=session_id, owner_id=owner_id, network_context=network_context,
            cache=get_research_cache(understanding),
            max_total_requests=remaining_calls, deadline_monotonic=deadline, policy_version=policy_version,
            max_waves=scope.get("crawl_waves", 4), max_per_domain=scope.get("max_per_domain", 5),
            fetch_concurrency=scope.get("fetch_concurrency", 20),
            telemetry_callback=_telemetry_cb, browser_fallback=_browser_fallback,
            cancel_check=lambda: SearchAgent._check_wide_web_control(
                owner_id=owner_id, session_id=session_id, tool_name="wide_web_crawl"))
        incremental = {}
        if discovery_cap and prior_count and not state.get("organization_research"):
            incremental["target_discovered_urls"] = discovery_cap - prior_count
            crawler.prior_discovery_ids = set(prior)
            crawler.prior_discovered_domains = Counter(prior.values())
        if retained:
            crawler.retain_reads(seen_urls, prior_domains)
            incremental.update(previous_evidence=retained, previous_queries=previous_queries)
            if target > len(retained):
                incremental["target_fetched_pages"] = target - len(retained)
        async with asyncio.timeout(max(0, deadline-time.monotonic())):
            sweep = await agent.execute_wide_web_research_async(
                state["user_query"], seed_queries=seed_queries, scope_contract=scope_contract,
                query_understanding=state.get("query_understanding"), session_id=session_id,
                owner_id=owner_id, network_context=network_context, policy_version=policy_version,
                max_total_requests=remaining_calls, deadline_monotonic=deadline, crawler=crawler,
                telemetry_callback=_telemetry_cb, browser_fallback=_browser_fallback,
                **incremental,
            )
    except ExecutionControlSignal:
        raise
    except Exception as exc:
        logger.warning("Wide-web sweep degraded to standard DAG search: %s", exc)
        _finish_tool_history(tool_history, status="error", error=str(exc))
        err_event = _append_trace_event(
            state,
            EventType.TOOL_ERROR,
            "wide_web_sweep",
            f"全网并发扫源回退至标准节点检索：{exc}",
            {"kind": "wide_web_fallback", "error": str(exc)},
        )
        _update_tool_safety(tool_history, channel_attempts=[{
            "channel": "web", "backend": "wide_web_crawler", "status": "failed",
            "call_count": crawler.budget.used if crawler else 0, "result_count": 0}])
        return {
            "budget_state": _build_budget_state({**state, "tool_histories": [
                *state.get("tool_histories", []), tool_history]}),
            "tool_histories": [tool_history],
            "agent_trace": [start_event, err_event],
        }
    finally:
        # Both crawl modes drain their workers before returning or raising.
        # Release the browser here, outside the crawl timeout, before analysis.
        if sweep_browser is not None:
            await sweep_browser._cleanup_browser()

    from app.evidence_selection import compute_crawl_coverage_summary
    evidence_items = _new_sweep_evidence(state, sweep["evidence"], seen_urls)
    telemetry = dict(sweep["telemetry"] or {})
    telemetry["swept_plan_version"] = plan_version
    telemetry["fetch_failures"] = _public_fetch_failures(sweep.get("crawl_result"))
    discoveries = _sweep_discoveries(state, sweep, retained)
    batch_discovered = int(sweep["discovered_urls_count"] or 0)
    # A batch can exhaust its own allowance before the last scheduled
    # wave, even when cross-plan URL deduplication leaves global headroom.
    allocation = incremental.get("target_discovered_urls")
    spent_allocation = bool(allocation and batch_discovered >= allocation)
    if discoveries:
        from app.web_focus import source_site
        counts = Counter(source_site(host) for host in discoveries.values())
        if getattr(sweep.get("crawl_result"), "leads", None):
            # Union by request identity after redirects, including prior plans.
            batch_discovered = len(discoveries)
            telemetry["discovered_total"] = batch_discovered
            telemetry["discovered_domains"] = len(counts)
        else:
            telemetry["discovered_domains"] = max(len(counts), int(telemetry.get("discovered_domains") or 0))
        telemetry["top_domains"] = counts.most_common(12)
    coverage = compute_crawl_coverage_summary([*retained, *evidence_items], telemetry)
    fetched_count = coverage["fetched_pages"]
    new_pages = fetched_count - len(retained)
    discovered_count = max(len(discoveries), batch_discovered, coverage["discovered_pages"],
                           int(state.get("discovered_urls_count") or 0))
    telemetry.update(fetched_total=fetched_count,
                     target_fetched_pages=target, new_pages=new_pages, retained_pages=len(retained),
                     discovered_total=discovered_count,
                     target_discovered_urls=discovery_cap,
                     discovery_limit_reached=bool(discovery_cap and discovered_count >= discovery_cap),
                     target_reached=bool(target and fetched_count >= target),
                     **{k: coverage[k] for k in ("unique_domains", "discovered_domains",
                                                  "complete_pages", "truncated_pages", "top_domains")})
    waves_completed = int(sweep["waves_completed"] or 0)
    requests = max(crawler.budget.used, int(sweep.get("requests_dispatched") or telemetry.get("requests_dispatched") or 0))
    telemetry.update(waves_completed=waves_completed, requests_dispatched=requests,
                     browser_attempts=browser_attempts, browser_errors=browser_errors)
    telemetry["task_totals"] = _crawl_task_totals(prior_costs, telemetry, waves_completed)

    _finish_tool_history(
        tool_history,
        status="success" if new_pages else "error",
        result_summary=f"waves={waves_completed}, discovered={batch_discovered}, fetched={new_pages}, retained={len(retained)}",
        error=None if new_pages else "wide_web_no_evidence",
    )
    _update_tool_safety(
        tool_history,
        schema_validated=True,
        channel_attempts=[{
            "channel": "web",
            "backend": "wide_web_crawler",
            "status": "success" if new_pages else "failed",
            "provider_errors": telemetry.get("provider_errors") or {},
            "call_count": requests,
            "result_count": len(evidence_items),
            "discovered_total": batch_discovered,
            "fetched_total": new_pages,
            "waves_completed": waves_completed,
        }],
    )

    # A returned full page carries the originating provider query. A truncated
    # seed, a discovery snippet or an unrelated snowball URL cannot satisfy it.
    completed = set(state.get("completed_nodes", []))
    node_outcomes = []
    accepted_ops = dict(state.get("accepted_tool_operations") or {})
    pages = getattr(sweep.get("crawl_result"), "pages", [])
    leads = {page.lead.canonical_url: page.lead for page in pages}
    by_query = {}
    excerpt_queries = set()
    for ev in evidence_items:
        lead = leads.get(ev.source_url)
        if (not lead or (ev.acquisition or {}).get("coverage") != "full_text"
                or len(ev.content.strip()) < 200):
            continue
        from_search = lead.engine != "snowball_hop1" and not (ev.acquisition or {}).get("indexed")
        direct = from_search and not (ev.acquisition or {}).get("truncated")
        if not direct and from_search:
            excerpt_queries.add(lead.query.strip().casefold())
        key = lead.query.strip().casefold() if direct else ""
        by_query.setdefault(key, []).append(ev.evidence_id)
    seeds = {}
    for node, seed in zip(pending_search_nodes, seed_queries):
        seeds.setdefault(seed["query"].casefold(), node)
    for index, (key, ids) in enumerate(by_query.items()):
        node = seeds.get(key) if key else None
        lineage = lineages.get(node.node_id, {}) if node else {}
        receipt_key = lineage.get("operation_id") or f"wide_web:{plan_version}:r{revision_count}:{index}"
        accepted_ops[receipt_key] = {
            "operation_id": receipt_key, "status": "accepted", "tool_name": "wide_web_crawl",
            "node_id": node.node_id if node else None, "plan_version": plan_version, "lineage": lineage,
            "node_ids": [node.node_id] if node else [], "evidence_ids": ids,
            "completed_at": utc_now_naive().isoformat(),
        }
        if not node:
            continue
        node.status = StepStatus.DONE
        node.last_error = node.last_error_category = None
        node.terminal_failure = False
        node.evidence_ids = list(ids)
        node.result = {"result_count": len(ids), "wide_web": True, "evidence_ids": ids}
        completed.add(node.node_id)
        outcome = _make_node_outcome(node_id=node.node_id, tool_history=tool_history,
            tool_name="wide_web_crawl", status="success", retry_count=node.retry_count, result_count=len(ids))
        outcome.update(operation_id=receipt_key, plan_version=plan_version)
        node_outcomes.append(outcome)

    evidence_rows = [ev.model_dump() for ev in evidence_items]
    swept = {**state, "crawl_telemetry": telemetry,
             "collected_evidence": [*state.get("collected_evidence", []), *evidence_rows],
             "tool_histories": [*state.get("tool_histories", []), tool_history]}
    swept["budget_state"] = _build_budget_state(swept)
    skip_trace = []
    if _public_sweep_satisfied(swept):
        skip_trace = _skip_covered_searches(state, dag, pending_search_nodes, completed, fetched_count)
    elif telemetry["discovery_limit_reached"] and not state.get("organization_research"):
        skip_trace = _skip_covered_searches(state, dag, pending_search_nodes, completed, fetched_count,
                                            discovery_limit=True)
    elif (not state.get("organization_research") and target > 120
          and (waves_completed >= int(scope.get("crawl_waves") or 6) or spent_allocation)
          and fetched_count * 4 >= 3 * target and discovered_count >= 1000):
        # A dispatched open query is not proof of a successful read. Only
        # deduplicate optional searches. Preserve gaps, explicit reads and
        # conditional dependencies even after a high-coverage partial sweep.
        from app.query_understanding import identity
        plan = (state.get("plan_history") or [{}])[-1]
        refill = (plan.get("plan_version") == plan_version
                  and str(plan.get("reason")).startswith("public_read_shortfall:")
                  and not (state.get("session") or {}).get("discussion_acquisition"))
        # The refill planner regenerates automatic discovery anchors. The
        # crawler filters out previously sent terms before dispatch, so they
        # cannot appear in this sweep's own receipts. Do not reissue them
        # as serial fallback jobs. Keep explicit and conditional work intact.
        repeated = []
        for node in pending_search_nodes:
            term = _web_sweep_query(node).casefold()
            if term in crawler.budget.query_terms or (
                refill and term in previous_queries and not node.retry_count and not node.evidence_ids
                and node.node_id == "discover_" + identity({"query": node.query})[:20]
            ):
                repeated.append(node)
        skip_trace = _skip_covered_searches(state, dag, repeated, completed, fetched_count, exhausted=True)
    elif _initial_public_read_gap(swept, sparse_only=True):
        # The first pass was sparse. Skip only standalone optional terms
        # actually dispatched in this pass, never a retry or an unsent seed.
        dispatched = [node for node in pending_search_nodes if not node.retry_count and not node.evidence_ids
                      and _web_sweep_query(node).casefold() in crawler.budget.query_terms]
        skip_trace = _skip_covered_searches(state, dag, dispatched, completed, fetched_count, exhausted=True)
    elif not state.get("organization_research") and excerpt_queries:
        repeated = excerpt_queries & crawler.budget.query_terms
        skip_trace = _skip_covered_searches(
            state, dag, [node for node in pending_search_nodes if _web_sweep_query(node).casefold() in repeated],
            completed, fetched_count, repeated_only=True)

    summary_event = _append_trace_event(
        state,
        EventType.AGENT_COMPLETE,
        "wide_web_sweep",
        f"{waves_completed} 轮检索新增 {new_pages} 页正文，累计取得 {fetched_count} 页正文"
        f"（含 {coverage['truncated_pages']} 页节选），覆盖 {coverage['unique_domains']} 个域名。",
        {
            "kind": "web_crawl_wave",
            "crawl_telemetry": telemetry,
            "discovered_urls_count": discovered_count,
            "fetched_pages_count": fetched_count,
        },
    )

    organization_result = {**(state.get("organization_result") or {}), "crawl_telemetry": telemetry}

    return {
        "dag": serialize_dag(dag),
        "completed_nodes": list(completed),
        "collected_evidence": evidence_rows,
        "tool_histories": [tool_history],
        "node_outcomes": node_outcomes,
        "accepted_tool_operations": accepted_ops,
        "crawl_telemetry": telemetry,
        "wide_search_terms": sorted(previous_queries | crawler.budget.query_terms),
        "wide_discoveries": discoveries,
        "discovered_urls_count": discovered_count,
        "fetched_pages_count": fetched_count,
        "organization_result": organization_result,
        "budget_state": swept["budget_state"],
        "agent_trace": [start_event, *skip_trace, summary_event],
    }


# ==============================================================
# 主题 1 & 2: DAG 执行 Node - 按拓扑序执行
# ==============================================================

def dag_executor_node(state: ResearchState) -> dict:
    """
    DAG 执行器：按拓扑序分发 DAG 节点（主题 1 & 2）。

    主题 2: 根据 DAG 的节点依赖关系，分发到对应的工具 Agent
    主题 3: 使用 Send API 实现并行执行

    输入: dag（DAGDefinition）
    输出: current_executing_nodes, agent_trace
    """
    from app.observability.trace import EventType, emit_event

    dag = apply_source_policy(
        deserialize_dag(state["dag"]), state["user_query"],
        use_internal_docs=bool(state.get("use_internal_docs", False)), ensure_sources=False,
    )
    from app.discovery_handoff import extend_reads
    remaining_calls, remaining_seconds = _channel_budget(state, [])
    discovery_manifest, discovery_reads = state.get("plan_manifest"), []
    slots = _open_read_slots(state)
    if (slots != 0 and not _public_sweep_satisfied(state)
            and not _initial_public_read_gap(state, sparse_only=True)):
        dag, discovery_manifest, discovery_reads = extend_reads(state, dag,
            remaining_calls=min(remaining_calls, slots) if slots is not None else remaining_calls,
            remaining_seconds=remaining_seconds,
            allowed_tools=_effective_tool_allowlist(state, state.get('guardrail_decision') or {}))
    state = {**state, 'plan_manifest': discovery_manifest or state.get('plan_manifest')}
    plan_history = list(state.get('plan_history') or [])
    discovery_trace = []
    if discovery_reads:
        plan_history = [*plan_history, {key: discovery_manifest[key] for key in
            ('plan_version','revision','reason','strategy','adjustments')}][-32:]
        discovery_trace.append(_append_trace_event(state, EventType.AGENT_COMPLETE, 'dag_executor',
            f'从已保留线索安排 {len(discovery_reads)} 次正文读取。',
            {'kind':'plan_changed','plan_manifest':discovery_manifest,'source_reads':discovery_reads}))
    execution_order = dependency_batches(dag.nodes)
    budget_state = _build_budget_state(state)
    failure_memory = state.get("failure_memory")

    # 当前批次节点
    all_completed = set(state.get("completed_nodes", []))
    all_completed.update(node.node_id for node in dag.nodes if node.status in (StepStatus.DONE, StepStatus.SKIPPED))
    enabled_tools = _effective_tool_allowlist(state, state.get("guardrail_decision") or {})
    for node in dag.nodes:
        if node.node_type in TOOL_NODE_TYPES and node.node_type not in enabled_tools:
            node.status = StepStatus.SKIPPED
            all_completed.add(node.node_id)
    current_batch = []
    deferred_retries: list[dict[str, Any]] = []
    scheduling_trace = list(discovery_trace)
    policy = _effective_planning_policy(state)
    remaining_calls, remaining_seconds = _channel_budget(state, [])
    parallel_limit = 0 if remaining_seconds <= 0 else min(policy.max_parallel, max(0, remaining_calls))
    from app.lats_search import configured as lats_configured, choose_action, READ_TOOLS as LATS_READ_TOOLS
    tree_search = lats_configured(state) is not None
    current_plan_version = (state.get("plan_manifest") or {}).get("plan_version")
    current_handoffs = state.get("tool_handoffs") or {}
    latest_outcomes: dict[str, dict[str, Any]] = {}
    for item in state.get("node_outcomes", []):
        if not isinstance(item, dict) or not item.get("node_id"):
            continue
        item_plan_version = item.get("plan_version")
        if current_plan_version and item_plan_version and item_plan_version != current_plan_version:
            continue
        handoff_entry = current_handoffs.get(item["node_id"])
        if handoff_entry and item.get("operation_id") and item.get("operation_id") != handoff_entry.get("operation_id"):
            continue
        latest_outcomes[item["node_id"]] = item

    def _collect_runnable_batch() -> tuple[list[str], list[dict[str, Any]]]:
        batch_ids: list[str] = []
        deferred: list[dict[str, Any]] = []
        for node in dag.nodes:
            if node.node_type not in TOOL_NODE_TYPES:
                continue
            should_retry, reason = _should_retry_node(node, budget_state, failure_memory)
            if should_retry:
                node.status = StepStatus.PENDING
            elif reason == "backoff_active":
                for item in (failure_memory or {}).get("records", []):
                    if item.get("node_type") == node.node_type and item.get("query") == node.query:
                        deferred.append({
                            "node_id": node.node_id,
                            "next_retry_at": item.get("next_retry_at"),
                            "backoff_seconds": item.get("backoff_seconds", 0),
                        })
                        break

        nodes_by_id = {node.node_id: node for node in dag.nodes}
        for batch in execution_order:
            for node_id in batch:
                node = nodes_by_id[node_id]
                if node_id in all_completed or node.node_type not in TOOL_NODE_TYPES:
                    continue
                if node.status not in (StepStatus.PENDING, StepStatus.RUNNING):
                    continue
                failed_dependencies = []
                for dependency_id in node.depends_on:
                    dependency = nodes_by_id[dependency_id]
                    if dependency.status == StepStatus.SKIPPED and dependency.last_error_category in {
                            'dependency_failed','tool_not_allowed','budget_exceeded','unsupported_condition','lats_search_limit'}:
                        failed_dependencies.append(dependency_id)
                    if dependency.status == StepStatus.FAILED:
                        retry, retry_reason = _should_retry_node(dependency, budget_state, failure_memory)
                        if not retry and retry_reason != 'backoff_active':
                            failed_dependencies.append(dependency_id)
                decision = 'dependency_failed' if failed_dependencies else condition_decision(node, all_completed, latest_outcomes)
                if decision in {'dependency_failed', 'condition_not_met', 'unsupported_condition'}:
                    node.status, node.last_error_category = StepStatus.SKIPPED, decision
                    all_completed.add(node_id)
                    scheduling_trace.append(_append_trace_event(state, EventType.AGENT_COMPLETE, 'dag_executor',
                        '当前步骤未执行，原因已记录。', {'node_id':node_id,'reason':decision,
                            'failed_dependencies':failed_dependencies,'condition':node.condition,'kind':'step_skipped'}))
                    continue
                if decision != 'run' or parallel_limit == 0:
                    continue
                if not tree_search and not node.parallel and batch_ids:
                    break
                batch_ids.append(node_id)
                if not tree_search and (not node.parallel or len(batch_ids) >= parallel_limit):
                    break
            if batch_ids and not tree_search:
                break
        return batch_ids, deferred

    current_batch, deferred_retries = _collect_runnable_batch()
    # WFL-09: Wait once inside dag_executor_node instead of spinning up to 12 graph supersteps.
    if not current_batch and deferred_retries and remaining_calls > 0 and remaining_seconds > 0:
        next_retry_at = min(
            (
                datetime.fromisoformat(item["next_retry_at"])
                for item in deferred_retries
                if item.get("next_retry_at")
            ),
            default=None,
        )
        if next_retry_at is not None:
            delay_seconds = max(0.0, min((next_retry_at - utc_now_naive()).total_seconds(), float(remaining_seconds), 60.0))
            if delay_seconds > 0:
                from app.execution_control import current_control
                control = current_control()
                if control:
                    control.event.wait(delay_seconds)
                    control.check()
                else:
                    time.sleep(delay_seconds)
            budget_state = _build_budget_state(state)
            remaining_calls, remaining_seconds = _channel_budget(state, [])
            parallel_limit = 0 if remaining_seconds <= 0 else min(policy.max_parallel, max(0, remaining_calls))
            current_batch, deferred_retries = _collect_runnable_batch()

    method_update = {}
    if tree_search and current_batch:
        current_batch, method_update = choose_action(state, dag, current_batch)
        if not current_batch:
            for node in dag.nodes:
                if node.node_type in LATS_READ_TOOLS and node.node_id not in all_completed:
                    node.status, node.last_error_category = StepStatus.SKIPPED, 'lats_search_limit'
                    all_completed.add(node.node_id)
            scheduling_trace.append(_append_trace_event(state,EventType.AGENT_COMPLETE,'dag_executor',
                '已到本次树搜索的范围上限，保留未完成问题并使用已取得材料继续。',
                {'kind':'research_method_stopped','research_method_status':method_update.get('research_method_status')}))

    if not current_batch:
        # 所有节点都已执行完成
        if tree_search and not method_update:
            from app.lats_search import finish_frontier
            method_update=finish_frontier(state,waiting=bool(deferred_retries))
        emit_event(state, EventType.AGENT_COMPLETE, "dag_executor", "本轮暂无可执行取证步骤；等待或跳过原因分别记录。")
        trace = list(scheduling_trace)
        if deferred_retries:
            trace.append(_append_trace_event(
                state,
                EventType.AGENT_COMPLETE,
                "retry_scheduler",
                f"Deferred {len(deferred_retries)} retryable node(s) by exponential backoff.",
                {"deferred_retries": deferred_retries},
            ))
        return {"dag": serialize_dag(dag), "completed_nodes": list(all_completed), "current_executing_nodes": [],
            **method_update,
            'plan_manifest':state.get('plan_manifest'),'plan_history':plan_history, "agent_trace": trace}

    emit_event(
        state, EventType.AGENT_START, "dag_executor",
        f"Executing bounded batch: {current_batch}"
    )

    manifest = state.get('plan_manifest')
    if not manifest:
        from app.query_understanding import identity
        manifest = {'schema_version':'adrs-planning-control-v1', 'task_id':state['task_id'],
            'execution_id':state.get('session',{}).get('execution_id'), 'revision':state.get('revision_count',0)+1,
            'legacy_compatibility':'restored_dag_statuses_preserved_not_replanned'}
        manifest['plan_version'] = identity({'binding':manifest,'dag':serialize_dag(dag)})
    handoffs = prepare_handoffs({**state,'plan_manifest':manifest}, dag, current_batch, remaining_calls, remaining_seconds)
    return {
        "dag": serialize_dag(dag),
        'plan_manifest':manifest, 'plan_history':plan_history, 'tool_handoffs':handoffs,
        **method_update,
        "current_executing_nodes": current_batch,
        "completed_nodes": list(all_completed),
        "agent_trace": scheduling_trace + ([
            _append_trace_event(
                state,
                EventType.AGENT_COMPLETE,
                "retry_scheduler",
                f"Deferred {len(deferred_retries)} retryable node(s) by exponential backoff.",
                {"deferred_retries": deferred_retries},
            ),
        ] if deferred_retries else []) + [_append_trace_event(state, EventType.AGENT_COMPLETE, 'dag_executor',
            '已按依赖、条件和并发限制选择取证步骤。', {'kind':'batch_scheduled','node_ids':current_batch,
                'parallel_limit':parallel_limit,'parallel_reason':'bounded_tool_requests_with_completed_declared_dependencies',
                'budget_allocations':{key:value['budget_allocation'] for key,value in handoffs.items() if value.get('budget_allocation')},
                'autonomous_research_subagents_created':0})],
    }


async def dag_results_aggregator(state: ResearchState) -> dict:
    """
    DAG 结果聚合器：收集工具 Agent 的结果，更新 DAG 状态（主题 2）。

    当一批并行节点执行完成后，调用此函数更新 DAG 状态。
    """
    from app.observability.trace import EventType

    if state.get('tool_handoffs') and not await current_execution({
            'task_id':state['task_id'], 'owner_id':state['session']['owner_id'],
            'execution_id':state['session']['execution_id']}):
        raise PlanningError('execution_no_longer_current')
    admitted = accept_results(state)
    _filter_public_supplements(state, admitted)
    from app.lats_search import observe_results
    method_update = observe_results(state, admitted)
    # Graph list reducers append deltas; work on a local combined view and return
    # only newly accepted records, rather than rebroadcasting all prior data.
    state = {**state, **{key: [*state.get(key,[]), *admitted[key]] for key in
        ('collected_evidence','tool_histories','node_outcomes','agent_trace','pending_approvals')}}
    dag = deserialize_dag(state["dag"])
    current_nodes = set(state.get("current_executing_nodes", []))
    latest_outcomes = {
        outcome["node_id"]: outcome
        for outcome in state.get("node_outcomes", [])
        if isinstance(outcome, dict) and outcome.get("node_id") in current_nodes
        and (not state.get('tool_handoffs') or outcome.get('operation_id') ==
            (state['tool_handoffs'].get(outcome['node_id']) or {}).get('operation_id'))
    }

    completed = set(state.get("completed_nodes", []))
    runtime_status = (RuntimeStatus.AWAITING_APPROVAL.value if state.get('pending_approvals')
                      else RuntimeStatus.RUNNING.value)

    for node in dag.nodes:
        if node.node_id not in current_nodes:
            continue
        outcome = latest_outcomes.get(node.node_id)
        if not outcome and node.status == StepStatus.DONE:
            completed.add(node.node_id)
            continue
        if not outcome and node.result is not None and node.status != StepStatus.FAILED and not node.waiting_approval:
            node.status = StepStatus.DONE
            completed.add(node.node_id)
            continue
        if not outcome:
            continue
        outcome_status = outcome.get("status")
        node.last_error = outcome.get("error_message")
        node.last_error_category = outcome.get("error_category")
        node.waiting_approval = outcome_status == "awaiting_approval"
        node.terminal_failure = outcome_status == "terminal_error"
        node.retry_count = max(node.retry_count, int(outcome.get("retry_count") or 0))

        if outcome_status == "success":
            node.status = StepStatus.DONE
            node.result = {'result_count':int(outcome.get('result_count') or 0)}
            completed.add(node.node_id)
        elif outcome_status == "skipped":
            node.status = StepStatus.SKIPPED
            completed.add(node.node_id)
        elif outcome_status == "awaiting_approval":
            node.status = StepStatus.PENDING
            runtime_status = RuntimeStatus.AWAITING_APPROVAL.value
        elif outcome_status == "terminal_error":
            node.status = StepStatus.FAILED
        elif outcome_status == "retryable_error":
            node.status = StepStatus.FAILED

    completed_list = list(completed)
    retrieval_policy = {
        "mode": "web_with_internal_docs" if state.get("use_internal_docs", False) else "public_web",
        "use_internal_docs": bool(state.get("use_internal_docs", False)),
        "rag_group": state.get("rag_group") if state.get("use_internal_docs", False) else None,
    }
    budget_state = _build_budget_state(state)

    rag_hit_count = sum(
        _result_count(node)
        for node in dag.nodes
        if node.node_type == "rag" and node.status == StepStatus.DONE
    )
    retrieval_policy["rag_hit_count"] = rag_hit_count

    trace = []
    if current_nodes and any(node.node_type == "rag" for node in dag.nodes if node.node_id in current_nodes):
        trace.append(_append_trace_event(
            state,
            EventType.AGENT_COMPLETE,
            "retrieval_policy",
            f"Internal documents returned {rag_hit_count} chunks as supplementary evidence.",
            {"retrieval_policy": retrieval_policy},
        ))

    breaker_skipped_nodes: list[str] = []
    if budget_state.get("warning"):
        trace.append(_append_trace_event(
            state,
            EventType.AGENT_COMPLETE,
            "budget_guardrail",
            f"Budget warning: tool_calls={budget_state['used_tool_calls']}, "
            f"tokens={budget_state['used_total_tokens']}, cost={budget_state['used_cost_usd']}, "
            f"wall_clock={budget_state['elapsed_wall_clock_seconds']}s",
            {"budget_state": budget_state},
        ))
    if budget_state.get("hard_stop_reason"):
        dag, breaker_skipped_nodes = _apply_budget_breaker(dag, budget_state)
        if breaker_skipped_nodes:
            completed_list = list(set(completed_list) | set(breaker_skipped_nodes))
        runtime_status = RuntimeStatus.TERMINAL_FAILED.value
        trace.append(_append_trace_event(
            state,
            EventType.AGENT_COMPLETE,
            "budget_guardrail",
            f"Budget breaker triggered: {budget_state['hard_stop_reason']}. "
            f"Skipped {len(breaker_skipped_nodes)} pending tool nodes.",
            {
                "budget_state": budget_state,
                "skipped_nodes": breaker_skipped_nodes,
            },
        ))

    failure_memory = _build_failure_memory(state, dag)
    if failure_memory.get("records"):
        trace.append(_append_trace_event(
            state,
            EventType.AGENT_COMPLETE,
            "failure_memory",
            f"Captured {len(failure_memory['records'])} failure memory records",
            {"failure_memory": failure_memory},
        ))

    # The final tool batch used to route directly to analysis, bypassing the
    # executor's extension point. Admit follow-up reads after accepting results
    # and updating every node status, including when no old tools remain.
    manifest = state.get('plan_manifest')
    history = list(state.get('plan_history') or [])
    from app.discovery_handoff import extend_reads, FOCUSED_VERSIONS
    followup = (((state.get('query_understanding') or {}).get('research_strategy') or {}).get('source_followup') or {})
    slots = _open_read_slots(state)
    owner_read = (state.get('session') or {}).get('discussion_acquisition')
    resumed = {}
    rows = []
    if (followup.get('version') in FOCUSED_VERSIONS and not budget_state.get('hard_stop_reason')
            and not state.get('pending_approvals') and slots != 0 and not _public_sweep_satisfied(state)
            and not _initial_public_read_gap({**state, "budget_state": budget_state}, sparse_only=True)):
        updated_state = {**state, 'budget_state': budget_state,
                         'accepted_tool_operations': admitted['accepted_tool_operations']}
        remaining_calls, remaining_seconds = _channel_budget(updated_state, [])
        dag, manifest, rows = extend_reads(updated_state, dag,
            remaining_calls=min(remaining_calls, slots) if slots is not None else remaining_calls,
            remaining_seconds=remaining_seconds,
            allowed_tools=_effective_tool_allowlist(updated_state,updated_state.get('guardrail_decision') or {}))
        if rows:
            history = [*history,{key:manifest[key] for key in
                ('plan_version','revision','reason','strategy','adjustments')}][-32:]
            trace.append(_append_trace_event(updated_state,EventType.AGENT_COMPLETE,'dag_executor',
                f'从已保留线索安排 {len(rows)} 次正文读取。',
                {'kind':'plan_changed','plan_manifest':manifest,'source_reads':rows}))

    if owner_read and not state.get('pending_approvals'):
        waiting_on = set(owner_read['node_ids'])
        finished = {node.node_id for node in dag.nodes if node.status in (StepStatus.DONE, StepStatus.SKIPPED)
                    or (node.status == StepStatus.FAILED and
                        (node.terminal_failure or node.retry_count >= node.max_retries))}
        if waiting_on <= finished:
            root = dict(state['session'])
            if rows:
                root['discussion_acquisition'] = {'node_ids':[row['node_id'] for row in rows], 'max_reads':0}
            else:
                root.pop('discussion_acquisition', None)
            resumed['session'] = root

    return {
        **resumed,
        "dag": serialize_dag(dag),
        "plan_manifest": manifest, "plan_history": history,
        "completed_nodes": completed_list,
        "retrieval_policy": retrieval_policy,
        "runtime_status": runtime_status,
        "budget_state": budget_state,
        "failure_memory": failure_memory,
        **method_update,
        **{key:value for key,value in admitted.items() if key != 'agent_trace'},
        "agent_trace": [*admitted['agent_trace'], *trace],
    }


def _initial_public_read_gap(state: ResearchState, *, sparse_only: bool = False) -> int:
    """Prioritize incomplete public reading before the first full synthesis."""
    root = state.get("session") or {}
    understanding = state.get("query_understanding") or {}
    scope = understanding.get("scope_contract") or {}
    crawl = state.get("crawl_telemetry") or {}
    target = int(scope.get("target_fetched_pages") or 0)
    discovered = int(crawl.get("discovered_total") or 0)
    version = (state.get("plan_manifest") or {}).get("plan_version")
    if (scope.get("tier") != "deep_web" or target <= 120 or scope.get("max_sources") != target
            or not version or crawl.get("swept_plan_version") != version
            or crawl.get("target_reached") is not False or crawl.get("discovery_limit_reached")
            or not 0 < discovered < int(scope.get("target_discovered_urls") or 0)
            or int(crawl.get("waves_completed") or 0) < int(scope.get("crawl_waves") or 6)
            or state.get("status") != "running"
            or state.get("analysis") or state.get("verification") or state.get("analysis_workflow")
            or state.get("iteration_control") or state.get("pending_approvals")
            or state.get("organization_research") or state.get("use_internal_docs") is not False
            or root.get("channels") != ["web"] or root.get("discussion_acquisition")
            or int(root.get("max_revisions", 3)) <= 0 or understanding.get("research_methods")
            or state.get("evidence_access_gaps") or (state.get("budget_state") or {}).get("hard_stop_reason")):
        return 0
    policy = _effective_planning_policy(state)
    if policy.autonomy == "single_pass" or policy.strategy == "fixed" or policy.max_replans == 0:
        return 0
    revision = int(state.get("revision_count") or 0)
    gap = _open_read_slots(state)
    if not gap:
        return 0
    sparse = discovered < 1000 or gap * 4 > target
    if sparse_only and not sparse:
        return 0
    limit = int(root.get("max_revisions", 3))
    if policy.max_replans is not None:
        limit = min(limit, policy.max_replans)
    if sparse:
        # Optional link expansion replaces the plan version. Defer it for
        # the initial sweep or its productive first refill, subject to the
        # same lineage and reserved review slot as a smaller shortfall.
        if (limit < 2 or int(scope["target_discovered_urls"]) < 1000
                or int((crawl.get("task_totals") or {}).get("sweeps", 1)) != revision + 1
                or int(crawl.get("new_pages") or 0) < 1
                or int(crawl.get("retained_pages") or 0) >= int(crawl.get("fetched_total") or 0)):
            return 0
    if revision:
        # Only continue our own productive refill. Give the analyst a chance
        # to ask a substantive follow-up even when more pages are available.
        previous = (state.get("plan_history") or [{}])[-1]
        if (revision != 1 or revision + 1 >= limit
                or previous.get("plan_version") != version
                or not str(previous.get("reason")).startswith("public_read_shortfall:")
                or int(crawl.get("new_pages") or 0) < 1
                or int(crawl.get("retained_pages") or 0) >= int(crawl.get("fetched_total") or 0)):
            return 0
    from app.data_governance import effective_context
    calls, seconds = _channel_budget(state, [])
    if (calls < 1 or seconds <= 0 or effective_context(state)["data_class"] != "public"
            or not {"search", "browser"} <= _effective_tool_allowlist(state, state.get("guardrail_decision") or {})):
        return 0
    return gap


def should_continue_dag(state: ResearchState) -> str:
    """
    判断 DAG 是否还有未执行的节点（主题 1 & 2）。

    返回:
    - "continue": 还有节点需要执行
    - "analyst": 所有节点都已执行，进入分析阶段
    """
    dag = deserialize_dag(state["dag"])
    completed = set(state.get("completed_nodes", []))
    if state.get("pending_approvals"):
        return "approval_reviewer"
    budget_state = state.get("budget_state") or {}
    if budget_state.get("hard_stop_reason"):
        return "analyst"

    pending = [
        n for n in dag.nodes
        if n.node_type in TOOL_NODE_TYPES
        and n.node_id not in completed
        and n.status != StepStatus.SKIPPED
        and not getattr(n, "waiting_approval", False)
    ]

    deferred_retry_exists = False
    failure_memory = state.get("failure_memory") or {}
    if pending:
        for node in pending:
            if node.status in (StepStatus.PENDING, StepStatus.RUNNING):
                deferred_retry_exists = True
                break
            retry, retry_reason = _should_retry_node(node, budget_state, failure_memory)
            deferred_retry_exists = retry or retry_reason == 'backoff_active'
            if deferred_retry_exists:
                break

    if deferred_retry_exists:
        return "continue"
    if _initial_public_read_gap(state):
        return "replan"
    return "analyst"


def approval_reviewer_node(state: ResearchState) -> dict:
    """Independent reviewer branch for action-level approvals."""
    from app.graph.state import AgentEvent

    pending = [
        approval for approval in state.get("pending_approvals", [])
        if isinstance(approval, dict) and approval.get("status", "pending") == "pending"
    ]
    budget_state = _clock_pause(state, _build_budget_state(state))
    trace = [AgentEvent(
        agent="approval_reviewer",
        event_type="agent_complete",
        content=f"Paused for {len(pending)} approval request(s)",
    ).model_dump()]
    return {
        "runtime_status": RuntimeStatus.AWAITING_APPROVAL.value,
        "status": TaskStatus.PAUSED.value,
        "budget_state": budget_state,
        "agent_trace": trace,
    }


# ==============================================================
# 主题 3: 工具 Agent Nodes - Search / Browser / RAG
# ==============================================================

def search_node(state: ResearchState) -> dict:
    """
    Search Agent: 执行搜索工具（主题 3）。

    主题 3: 工具驱动多 Agent
    - 从 DAG 获取当前批次中类型为 search 的节点
    - 执行搜索工具
    - 记录工具调用历史

    输入: dag, current_executing_nodes
    输出: collected_evidence, tool_histories, agent_trace
    """
    from app.agents.search import SearchAgent
    from app.graph.state import AgentEvent, Evidence
    from app.guardrails import record_guardrail_event, validate_tool_invocation
    from app.observability.trace import EventType

    dag = deserialize_dag(state["dag"])
    executing_nodes = state.get("executing_nodes", state.get("current_executing_nodes", []))

    # 找出当前批次中分配给 search 的节点
    search_nodes = [
        n for n in dag.nodes
        if n.node_id in executing_nodes and n.node_type == "search"
    ]

    if not search_nodes:
        return {"collected_evidence": [], "tool_histories": [], "agent_trace": [], "node_outcomes": []}

    trace = [
        _append_trace_event(state, EventType.AGENT_START, "search", f"Executing {len(search_nodes)} search nodes")
    ]

    agent = SearchAgent()
    all_evidence = []
    tool_histories = []
    node_outcomes = []
    budget = _research_budget(state)
    max_queries = budget.get("search_max_queries", 4)
    max_results = budget.get("search_max_results", 10)

    for node in search_nodes[max_queries:]:
        node_outcomes.append(_make_node_outcome(node_id=node.node_id,tool_history={},tool_name='execute_search',
            status='skipped',error_category='search_node_limit'))

    for position,node in enumerate(search_nodes[:max_queries]):
        remaining_calls, remaining_seconds = _channel_budget(state, tool_histories)
        if not remaining_calls or not remaining_seconds:
            node_outcomes.append(_make_node_outcome(node_id=node.node_id, tool_history={}, tool_name="execute_search", status="skipped", error_category="budget_exceeded"))
            continue
        trace.append(_append_trace_event(
            state,
            EventType.TOOL_START,
            "search",
            f"Searching: {node.query}",
            {"tool_name": "duckduckgo_search", "args": {"query": node.query}},
        ))
        tool_history = _make_tool_history(
            agent_type=AgentType.SEARCH,
            tool_name="execute_search",
            task_id=state.get("task_id"),
            query=node.query,
        )
        valid, reason = validate_tool_invocation("duckduckgo_search", {"query": node.query})
        if not valid:
            node.status = StepStatus.FAILED
            node.terminal_failure = True
            node.last_error = reason or "invalid_args"
            node.last_error_category = "schema_validation"
            _update_tool_safety(tool_history, schema_validated=False, sanitized_error=True)
            _finish_tool_history(tool_history, status="error", error=reason or "invalid_args")
            record_guardrail_event(
                state,
                agent="search",
                event_type="tool_blocked",
                content=reason or "invalid_args",
                metadata={"tool": "duckduckgo_search", "query": node.query},
            )
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="duckduckgo_search",
                status="terminal_error",
                retry_count=node.retry_count,
                error_category="schema_validation",
                error_message=reason or "invalid_args",
            ))
            continue
        require_approval, approval_reason = should_require_action_approval(
            tool_name="duckduckgo_search",
            decision=state.get("guardrail_decision") and build_guardrail_decision(
                _guardrail_question(state),
                user_confirmed=state.get("user_confirmed", False),
            ),
            readonly=True,
        )
        search_payload = build_approval_payload(node, "duckduckgo_search") or {"query": node.query}
        if require_approval and not approved_action(state, node, "duckduckgo_search", search_payload):
            approval = _make_approval_request(
                node_id=node.node_id,
                tool_name="duckduckgo_search",
                reason=approval_reason or "action_requires_approval",
                request_payload=search_payload,
                state=state,
                node=node,
            )
            node.waiting_approval = True
            _update_tool_safety(
                tool_history,
                schema_validated=True,
                approval_required=True,
                sanitized_error=True,
            )
            _finish_tool_history(tool_history, status="error", error=approval["reason"])
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="duckduckgo_search",
                status="awaiting_approval",
                retry_count=node.retry_count,
                error_category="approval_required",
                error_message=approval["reason"],
                approval_request_id=approval["approval_id"],
            ))
            return {
                "collected_evidence": [e.model_dump() for e in all_evidence],
                "tool_histories": tool_histories,
                "node_outcomes": node_outcomes,
                "pending_approvals": [approval],
                "agent_trace": trace,
            }
        # 更新节点状态为 RUNNING
        node.status = StepStatus.RUNNING

        try:
            from app.organization_corpus import source_scope
            policy = source_scope(state.get('organization_research'))
            if ((state.get('organization_research') or {}).get('corpus') or {}).get('collection_mode') == 'seeds_only':
                from app.channels.models import ChannelError
                raise ChannelError('source_out_of_scope')
            from app.query_rewriting import search_route
            route=search_route(node.query,state.get('query_understanding'),channels=state.get('session',{}).get('channels'),
                remaining_calls=remaining_calls,remaining_seconds=remaining_seconds,
                remaining_nodes=len(search_nodes[:max_queries])-position,max_results=max_results,web_only=bool(policy))
            _update_tool_safety(tool_history,query_route=route)
            trace.append(_append_trace_event(state,EventType.TOOL_COMPLETE,'search',
                f"检索分配：{len(route['variants'])}个查询、{len(route['channels'])}个渠道，最多{route['max_calls']}次调用",
                {'query_route':route,'tool_name':'query_routing','node_id':node.node_id}))
            if not route['variants'] or not route['channels']:
                from app.channels.models import ChannelError
                raise ChannelError('query_route_has_no_admitted_request')
            search_queries=[item['query'] for item in route['variants']]
            from app.data_governance import authorize_network
            from app.channels.catalog import route_query
            for query in search_queries:
                _,operation,value=route_query(query)
                authorize_network(value,(state.get('query_understanding') or {}).get('network_context'),operation=operation)
            if policy:
                from app.channels.catalog import route_query
                from app.channels.models import ChannelError
                admitted=[]
                for query in search_queries:
                    channel, operation, value = route_query(query)
                    if channel != 'web' or operation != 'search':
                        raise ChannelError('unsupported_source_transport')
                    admitted.append(policy.search_query(value))
                search_queries=admitted
            _update_tool_safety(tool_history,admitted_queries=search_queries)
            search_query=search_queries[0]
            from app.candidate_fusion import frozen_policy
            from app.research_judgments import discovery_query_terms
            query_context=state.get('query_understanding') or {}
            strategy=query_context.get('research_strategy') or {'source_followup':query_context.get('source_followup')}
            required_terms=discovery_query_terms(strategy,search_query)
            public_failover=(strategy.get('source_followup') or {}).get('rate_limit_policy')=='public_provider_scoped_v1'
            _update_tool_safety(tool_history,required_topic_terms=required_terms,
                                rate_limit_policy='public_provider_scoped_v1' if public_failover else None)
            results = agent.execute_search(search_query, channels=route['channels'],
                                           owner_id=state.get("session", {}).get("owner_id"), limit=route['top_k'],
                                           max_calls=route['max_calls'], timeout_seconds=route['timeout_seconds'],
                                           query_variants=list(dict.fromkeys(search_queries)),
                                           fusion=frozen_policy((state.get('query_understanding') or {}).get('candidate_fusion')),
                                           query_type=(state.get('query_understanding') or {}).get('query_type'),source_policy=policy,
                                           required_terms=required_terms,public_search_failover=public_failover)[:max_results]
            if policy:
                accepted, rejected = policy.filter_leads(results)
                allowed = {item['url'] for item in accepted}
                results = [result for result in results if result.url in allowed]
                _update_tool_safety(tool_history, source_query=search_query, rejected_sources=rejected)
            attempts = getattr(agent, "last_channel_attempts", [])
            if attempts:
                trace.append(_append_trace_event(state, EventType.TOOL_COMPLETE if results else EventType.TOOL_ERROR,
                                                "search", "渠道采集结果", {"channel_attempts": attempts,"candidate_fusion":agent.last_fusion}))
                _update_tool_safety(tool_history, channel_attempts=attempts,candidate_fusion=agent.last_fusion)
                if not results:
                    category = _search_error_category(attempts)
                    if not policy or category not in {None, 'empty_content'}:
                        raise RuntimeError(category or 'empty_content')
                    _update_tool_safety(tool_history, empty_discovery=True,
                        discovery_status='provider_empty_or_no_in_scope_leads', in_scope_lead_count=0)
            node.result = {"results": [r.model_dump() for r in results],"candidate_fusion":agent.last_fusion}
            node.confidence = 0.9 if results else 0.0
            _finish_tool_history(
                tool_history,
                status="success",
                result_summary=f"{len(results)} search results",
            )
            _update_tool_safety(tool_history, schema_validated=True)
            node.status = StepStatus.DONE
            node.last_error = None
            node.last_error_category = None
            node.terminal_failure = False

            # 转换为 Evidence
            for r in results:
                evidence = Evidence(
                    content=f"{r.title}: {r.snippet}",
                    acquisition={'format': 'search_snippet', 'coverage': 'discovery_only', 'truncated': False,
                        'candidate_fusion':r.candidate_fusion,'data_governance':r.data_governance},
                    source_url=r.url,
                    source_title=r.title,
                    source_type="web",
                    collected_by=AgentType.SEARCH,
                    source_channel=r.channel,
                    source_backend=r.backend,
                    **({"collected_at": r.collected_at} if r.collected_at else {}),
                )
                all_evidence.append(evidence)

            trace.append(_append_trace_event(
                state,
                EventType.TOOL_COMPLETE if results or policy else EventType.TOOL_ERROR,
                "search",
                f"Found {len(results)} results for: {node.query}" if results else f"No in-scope discovery leads; preserve sample gaps: {node.query}",
                {
                    "tool_name": "duckduckgo_search",
                    "status": "success" if results else ('empty' if policy else 'error'),
                    "result_summary": f"{len(results)} search results",
                    "error": None if results or policy else "no_search_results",
                },
            ))
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="duckduckgo_search",
                status="success",
                retry_count=node.retry_count,
                result_count=len(results),
            ))
        except ExecutionControlSignal:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
            node.status = StepStatus.FAILED
            node.retry_count += 1
            category = _classify_error_category(str(e))
            node.last_error = str(e)
            node.last_error_category = category
            node.terminal_failure = _is_terminal_error_category(category)
            trace.append(_append_trace_event(
                state,
                EventType.TOOL_ERROR,
                "search",
                f"Search failed: {e!s}",
                {"tool_name": "duckduckgo_search", "status": "error", "error": str(e)},
            ))
            _finish_tool_history(tool_history, status="error", error=str(e))
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="duckduckgo_search",
                status="terminal_error" if node.terminal_failure else "retryable_error",
                retry_count=node.retry_count,
                error_category=category,
                error_message=str(e),
            ))
        tool_histories.append(tool_history)

    trace.append(AgentEvent(
        agent="search",
        event_type="agent_complete",
        content=f"Collected {len(all_evidence)} evidence from search"
    ).model_dump())

    return {
        "collected_evidence": [e.model_dump() for e in all_evidence],
        "tool_histories": tool_histories,
        "node_outcomes": node_outcomes,
        "agent_trace": trace,
    }


def browser_node(state: ResearchState) -> dict:
    """
    Browser Agent: 执行浏览器工具（主题 3）。

    主题 3: 工具驱动多 Agent
    - 从 DAG 获取当前批次中类型为 browser 的节点
    - 执行 Playwright 浏览器工具
    - 支持深度页面提取

    输入: dag, current_executing_nodes
    输出: collected_evidence, tool_histories, agent_trace
    """
    from app.agents.browser import BrowserAgent
    from app.graph.state import AgentEvent, Evidence
    from app.guardrails import record_guardrail_event, validate_tool_invocation
    from app.observability.trace import EventType

    dag = deserialize_dag(state["dag"])
    executing_nodes = state.get("executing_nodes", state.get("current_executing_nodes", []))

    browser_nodes = [
        n for n in dag.nodes
        if n.node_id in executing_nodes and n.node_type == "browser"
    ]

    if not browser_nodes:
        return {"collected_evidence": [], "tool_histories": [], "agent_trace": [], "node_outcomes": []}

    trace = [
        _append_trace_event(state, EventType.AGENT_START, "browser", f"Executing {len(browser_nodes)} browser nodes")
    ]

    agent = BrowserAgent()
    all_evidence = []
    tool_histories = []
    node_outcomes = []
    budget = _research_budget(state)
    max_results = budget.get("browser_max_results", 2)

    for node in browser_nodes[:max_results]:
        remaining_calls, remaining_seconds = _channel_budget(state, tool_histories)
        if not remaining_calls or not remaining_seconds:
            node_outcomes.append(_make_node_outcome(node_id=node.node_id, tool_history={}, tool_name="execute_browse", status="skipped", error_category="budget_exceeded"))
            continue
        trace.append(_append_trace_event(
            state,
            EventType.TOOL_START,
            "browser",
            f"Browsing: {node.query}",
            {"tool_name": "browse_webpage", "args": {"query": node.query, "url": node.query}},
        ))
        tool_history = _make_tool_history(
            agent_type=AgentType.BROWSER,
            tool_name="execute_browse",
            task_id=state.get("task_id"),
            query=node.query,
        )
        valid, reason = validate_tool_invocation("browse_webpage", {"url": node.query, "max_chars": 2000})
        if not valid:
            node.status = StepStatus.FAILED
            node.terminal_failure = True
            node.last_error = reason or "invalid_args"
            node.last_error_category = "schema_validation"
            _update_tool_safety(tool_history, schema_validated=False, sanitized_error=True)
            _finish_tool_history(tool_history, status="error", error=reason or "invalid_args")
            record_guardrail_event(
                state,
                agent="browser",
                event_type="tool_blocked",
                content=reason or "invalid_args",
                metadata={"tool": "browse_webpage", "url": node.query},
            )
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="browse_webpage",
                status="terminal_error",
                retry_count=node.retry_count,
                error_category="schema_validation",
                error_message=reason or "invalid_args",
            ))
            continue
        require_approval, approval_reason = should_require_action_approval(
            tool_name="browse_webpage",
            decision=state.get("guardrail_decision") and build_guardrail_decision(
                _guardrail_question(state),
                user_confirmed=state.get("user_confirmed", False),
            ),
            readonly=True,
        )
        browse_payload = build_approval_payload(node, "browse_webpage", max_chars=2000) or {"url": node.query, "max_chars": 2000}
        if require_approval and not approved_action(state, node, "browse_webpage", browse_payload):
            approval = _make_approval_request(
                node_id=node.node_id,
                tool_name="browse_webpage",
                reason=approval_reason or "action_requires_approval",
                request_payload=browse_payload,
                state=state,
                node=node,
            )
            node.waiting_approval = True
            _update_tool_safety(
                tool_history,
                schema_validated=True,
                approval_required=True,
                sanitized_error=True,
            )
            _finish_tool_history(tool_history, status="error", error=approval["reason"])
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="browse_webpage",
                status="awaiting_approval",
                retry_count=node.retry_count,
                error_category="approval_required",
                error_message=approval["reason"],
                approval_request_id=approval["approval_id"],
            ))
            return {
                "collected_evidence": [e.model_dump() for e in all_evidence],
                "tool_histories": tool_histories,
                "node_outcomes": node_outcomes,
                "pending_approvals": [approval],
                "agent_trace": trace,
            }
        node.status = StepStatus.RUNNING

        try:
            from app.organization_corpus import admit_corpus_request
            from app.external_evidence import reusable_task_source,observed_instant,freshness
            from app.data_governance import authorize_network,classify_source
            authorize_network(node.query,(state.get('query_understanding') or {}).get('network_context'),operation='read')
            org_config = state.get('organization_research')
            validator=admit_corpus_request(node.query,org_config)
            candidates=[item for item in state.get('collected_evidence',[]) if reusable_task_source(item,node.query,state.get('query_understanding'))]
            # Freshness uses the observed fetch instant. Legacy collection labels
            # may be naive or absent even when transport metadata is trustworthy.
            cached=max(candidates,key=lambda item:observed_instant(
                (item.get('acquisition') or {}).get('source_fetched_at') or item.get('collected_at'))) if candidates else None
            if cached:
                validator(cached['source_url'])
                from app.graph.state import BrowserResult
                results = [BrowserResult(url=cached['source_url'], title=cached.get('source_title') or cached['source_url'],
                    extracted_content=cached['content'], acquisition=cached.get('acquisition'),
                    collected_at=cached.get('collected_at'), backend=cached['source_backend'], channel='web')]
                agent.last_channel_attempts=[{'channel':'web','backend':'task-cache','status':'success','call_count':0,'result_count':1}]
                _update_tool_safety(tool_history, reused_task_evidence=True, evidence_id=cached['evidence_id'],
                    freshness=freshness(cached,state.get('query_understanding'),for_cache=True))
            else:
                from app.external_evidence import collect_public_source
                check_worker_tool("browse_webpage", owner_id=(state.get("session") or {}).get("owner_id"),
                                  session_id=state.get("task_id"))
                results=collect_public_source(node.query,org_config,state.get('query_understanding'),agent,
                    owner_id=state.get('session',{}).get('owner_id'),max_calls=remaining_calls,timeout_seconds=remaining_seconds)
            browser_error = next((r.error_message for r in results if r.error_message), None)
            results = [r for r in results if (r.extracted_content or '').strip() and not r.error_message]
            attempts = getattr(agent, "last_channel_attempts", [])
            if not results:
                # A successful navigation with no extracted text cannot
                # satisfy an evidence_found dependency. Retain its request cost.
                agent.last_channel_attempts = [
                    {**row, 'status': 'failed', 'result_count': 0, 'error_category': 'empty_content'}
                    if row.get('status') == 'success' else row for row in attempts]
                raise RuntimeError(browser_error or 'empty_content')
            if attempts:
                trace.append(_append_trace_event(state, EventType.TOOL_COMPLETE if any(r.extracted_content for r in results) else EventType.TOOL_ERROR,
                                                "browser", "渠道读取结果", {"channel_attempts": attempts}))
                _update_tool_safety(tool_history, channel_attempts=attempts)
            node.result = {"results": [r.model_dump() for r in results]}
            node.confidence = 0.85 if results else 0.0
            _finish_tool_history(
                tool_history,
                status="success",
                result_summary=f"{len(results)} browser pages",
            )
            _update_tool_safety(tool_history, schema_validated=True)
            node.status = StepStatus.DONE
            node.last_error = None
            node.last_error_category = None
            node.terminal_failure = False

            for r in results:
                if cached:
                    continue
                if not r.extracted_content.strip():
                    continue
                evidence = Evidence(
                    content=r.extracted_content,
                    acquisition={**(r.acquisition or {}),'data_governance':classify_source(
                        backend=r.backend,channel=r.channel,url=node.query,content=r.extracted_content,
                        declared=((r.acquisition or {}).get('data_governance') or {}).get('data_class'))},
                    source_url=r.url,
                    source_title=r.title,
                    source_type="web",
                    collected_by=AgentType.BROWSER,
                    source_channel=r.channel,
                    source_backend=r.backend,
                    **({"collected_at": r.collected_at} if r.collected_at else {}),
                )
                all_evidence.append(evidence)

            trace.append(_append_trace_event(
                state, EventType.TOOL_COMPLETE, "browser",
                f"Extracted {len(results)} pages for: {node.query}",
                {"tool_name": "browse_webpage", "status": "success", "result_summary": f"{len(results)} browser pages"},
            ))
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="browse_webpage",
                status="success",
                retry_count=node.retry_count,
                result_count=len(results),
            ))
        except ExecutionControlSignal:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
            node.status = StepStatus.FAILED
            node.retry_count += 1
            category = _classify_error_category(str(e))
            node.last_error = str(e)
            node.last_error_category = category
            node.terminal_failure = category == 'empty_content' or _is_terminal_error_category(category)
            trace.append(_append_trace_event(
                state,
                EventType.TOOL_ERROR,
                "browser",
                f"Browse failed: {e!s}",
                {"tool_name": "browse_webpage", "status": "error", "error": str(e)},
            ))
            attempts=getattr(agent,'last_channel_attempts',[])
            if getattr(e,'channel_attempts',None) is not None:attempts=e.channel_attempts
            elif getattr(e,'network_call_count',None) is not None:
                attempts=[{'channel':'web','backend':'pinned-http','status':'failed',
                    'call_count':e.network_call_count,'result_count':0,'error_category':category}]
            if attempts:_update_tool_safety(tool_history,channel_attempts=attempts)
            if getattr(e,'diagnostics',None):_update_tool_safety(tool_history,read_failure=e.diagnostics)
            _finish_tool_history(tool_history, status="error", error=str(e))
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="browse_webpage",
                status="terminal_error" if node.terminal_failure else "retryable_error",
                retry_count=node.retry_count,
                error_category=category,
                error_message=str(e),
            ))
        tool_histories.append(tool_history)

    for skipped_node in browser_nodes[max_results:]:
        node_outcomes.append(_make_node_outcome(
            node_id=skipped_node.node_id,
            tool_history={},
            tool_name="browse_webpage",
            status="skipped",
            error_category="browser_node_limit",
        ))

    trace.append(AgentEvent(
        agent="browser",
        event_type="agent_complete",
        content=f"Collected {len(all_evidence)} evidence from browser"
    ).model_dump())

    return {
        "collected_evidence": [e.model_dump() for e in all_evidence],
        "tool_histories": tool_histories,
        "node_outcomes": node_outcomes,
        "agent_trace": trace,
    }


def rag_node(state: ResearchState) -> dict:
    """
    内部资料检索工具：用户启用后补充研究证据（主题 3）。

    主题 3: 工具驱动多 Agent
    - 从 DAG 获取当前批次中类型为 rag 的节点
    - 执行混合检索（Rerank + Citation）
    - 使用 pgvector 向量检索

    输入: dag, current_executing_nodes
    输出: collected_evidence, tool_histories, agent_trace
    """
    from app.graph.state import AgentEvent, Evidence
    from app.guardrails import record_guardrail_event, validate_tool_invocation
    from app.observability.trace import EventType

    dag = deserialize_dag(state["dag"])
    executing_nodes = state.get("executing_nodes", state.get("current_executing_nodes", []))

    rag_nodes = [
        n for n in dag.nodes
        if n.node_id in executing_nodes and n.node_type == "rag"
    ]

    if not rag_nodes:
        return {"collected_evidence": [], "tool_histories": [], "agent_trace": [], "node_outcomes": []}

    if "rag" not in _effective_tool_allowlist(state, state.get("guardrail_decision") or {}):
        return {
            "collected_evidence": [], "tool_histories": [], "agent_trace": [],
            "node_outcomes": [
                _make_node_outcome(node_id=node.node_id, tool_history={}, tool_name="knowledge_base_search", status="skipped", error_category="internal_docs_not_allowed")
                for node in rag_nodes
            ],
        }

    from app.agents.rag import RAGAgent

    trace = [
        _append_trace_event(state, EventType.AGENT_START, "rag", f"Executing {len(rag_nodes)} RAG nodes")
    ]

    agent = RAGAgent()
    all_evidence = []
    tool_histories = []
    node_outcomes = []
    budget = _research_budget(state)
    max_results = budget.get("rag_max_results", 8)

    for node in rag_nodes:
        remaining_calls,remaining_seconds=_channel_budget(state, tool_histories)
        if not remaining_calls or not remaining_seconds:
            node_outcomes.append(_make_node_outcome(node_id=node.node_id, tool_history={}, tool_name="execute_rag", status="skipped", error_category="budget_exceeded"))
            continue
        trace.append(_append_trace_event(
            state,
            EventType.TOOL_START,
            "rag",
            f"Retrieving: {node.query}",
            {"tool_name": "knowledge_base_search", "args": {"query": node.query}},
        ))
        tool_history = _make_tool_history(
            agent_type=AgentType.RAG,
            tool_name="execute_retrieval",
            task_id=state.get("task_id"),
            query=node.query,
        )
        rag_args = build_approval_payload(node, "knowledge_base_search") or {"query": node.query, "top_k": 10, **({"source_ids": node.source_ids} if node.source_ids else {})}
        valid, reason = validate_tool_invocation("knowledge_base_search", rag_args)
        if not valid:
            node.status = StepStatus.FAILED
            node.terminal_failure = True
            node.last_error = reason or "invalid_args"
            node.last_error_category = "schema_validation"
            _update_tool_safety(tool_history, schema_validated=False, sanitized_error=True)
            _finish_tool_history(tool_history, status="error", error=reason or "invalid_args")
            record_guardrail_event(
                state,
                agent="rag",
                event_type="tool_blocked",
                content=reason or "invalid_args",
                metadata={"tool": "knowledge_base_search", "query": node.query},
            )
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="knowledge_base_search",
                status="terminal_error",
                retry_count=node.retry_count,
                error_category="schema_validation",
                error_message=reason or "invalid_args",
            ))
            continue
        require_approval, approval_reason = should_require_action_approval(
            tool_name="knowledge_base_search",
            decision=state.get("guardrail_decision") and build_guardrail_decision(
                _guardrail_question(state),
                user_confirmed=state.get("user_confirmed", False),
            ),
            readonly=True,
        )
        if require_approval and not approved_action(state, node, "knowledge_base_search", rag_args):
            approval = _make_approval_request(
                node_id=node.node_id,
                tool_name="knowledge_base_search",
                reason=approval_reason or "action_requires_approval",
                request_payload=rag_args,
                state=state,
                node=node,
            )
            node.waiting_approval = True
            _update_tool_safety(
                tool_history,
                schema_validated=True,
                approval_required=True,
                sanitized_error=True,
            )
            _finish_tool_history(tool_history, status="error", error=approval["reason"])
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="knowledge_base_search",
                status="awaiting_approval",
                retry_count=node.retry_count,
                error_category="approval_required",
                error_message=approval["reason"],
                approval_request_id=approval["approval_id"],
            ))
            return {
                "collected_evidence": [e.model_dump() for e in all_evidence],
                "tool_histories": tool_histories,
                "node_outcomes": node_outcomes,
                "pending_approvals": [approval],
                "agent_trace": trace,
            }
        node.status = StepStatus.RUNNING

        try:
            from app.retrieval_filters import frozen_filter_policy
            business_filter=frozen_filter_policy((state.get('query_understanding') or {}).get('internal_filter'))
            from app.retrieval_candidates import VERSION as CANDIDATE_VERSION
            retrieval_policy=(state.get('query_understanding') or {}).get('internal_retrieval') or {}
            if retrieval_policy and retrieval_policy.get('version')!=CANDIDATE_VERSION:
                raise ValueError('frozen_internal_retrieval_contract_invalid')
            from app.candidate_fusion import frozen_policy
            if node.source_ids and len(node.source_ids)>max_results:
                raise ValueError('source_read_result_limit_smaller_than_explicit_batch')
            results = agent.execute_retrieval(
                node.query,
                state["user_query"],
                group=state.get("rag_group"),
                owner_id=state.get("session", {}).get("owner_id"),
                session_id=state.get("session", {}).get("session_id"),
                filters=business_filter,
                timeout_seconds=remaining_seconds,
                mode=retrieval_policy.get('mode','hybrid'),
                channels=retrieval_policy.get('channels',[]),
                channel_settings=retrieval_policy.get('model_settings',{}),
                fusion=frozen_policy((state.get('query_understanding') or {}).get('candidate_fusion')),
                query_type=(state.get('query_understanding') or {}).get('query_type'),
                source_ids=node.source_ids,
                corpus_membership=((state.get('organization_research') or {}).get('corpus') or {}).get('rag_membership'),
            )[:max_results]
            node.result = {"results": [r.model_dump() for r in results],"retrieval_channels":agent.last_channel_status,
                **({'source_read_gaps':agent.last_source_gaps} if node.source_ids else {})}
            node.confidence = 0.88 if results else 0.0
            _finish_tool_history(
                tool_history,
                status="success",
                result_summary=f"{len(results)} rag chunks",
            )
            _update_tool_safety(tool_history, schema_validated=True,retrieval_channels=agent.last_channel_status,
                **({'source_ids':node.source_ids,'source_read_gaps':agent.last_source_gaps,
                    'rag_corpus_scope_id':((state.get('organization_research') or {}).get('corpus') or {}).get('rag_membership',{}).get('scope_id')}
                   if node.source_ids else {}))
            node.status = StepStatus.DONE
            node.last_error = None
            node.last_error_category = None
            node.terminal_failure = False

            for r in results:
                source_identity={}
                if node.source_ids:
                    from uuid import uuid5,NAMESPACE_URL
                    source_identity['evidence_id']=str(uuid5(NAMESPACE_URL,str(state['task_id'])+':'+
                        r.metadata['source_id']+':'+r.metadata['parse_version_id']+':'+str(r.metadata['source_access_revision'])))
                evidence = Evidence(
                    **source_identity,
                    content=r.content,
                    source_url=r.metadata.get("url") if r.metadata else None,
                    source_title=(r.metadata.get("title") or r.metadata.get('source_name') or r.metadata.get('file_name')) if r.metadata else None,
                    source_type="knowledge_base",
                    collected_by=AgentType.RAG,
                    acquisition={'format':'internal_chunk','coverage':'retrieved_internal_chunk',
                        **({'source_reference':{'source_id':r.metadata['source_id'],'start':0,'end':len(r.content)}}
                           if node.source_ids else {'chunk_id':r.chunk_id}),
                        **(r.metadata.get('retained_source') or {}),
                        **({'corpus_scope_id':r.metadata['corpus_scope_id']} if node.source_ids else {}),
                        **({'research_record':r.metadata['research_record'],
                            'available_material_kind':r.metadata['research_record'].get('kind')}
                           if isinstance(r.metadata.get('research_record'),dict) else {}),
                        'source_document_id':r.metadata.get('source_id'),'source_content_version':r.metadata.get('content_hash'),
                        'parse_version_id':r.metadata.get('parse_version_id'),'document_structure_reference':r.metadata.get('document_structure_reference'),
                        'chunk_reference':r.metadata.get('chunk_reference'),'chunk_profile_id':r.metadata.get('chunk_profile_id'),
                        'returned_span':r.metadata.get('returned_span'),'parent_context_gap':r.metadata.get('parent_context_gap'),
                        'source_lead_excerpt':r.metadata.get('source_lead_excerpt'),
                        'source_summary':r.metadata.get('source_summary'),'source_summary_gap':r.metadata.get('source_summary_gap'),
                        'model_entity_candidates':r.metadata.get('model_entity_candidates'),'linked_entities':r.metadata.get('linked_entities'),
                        'feature_profile_id':r.metadata.get('feature_profile_id'),
                        'dense_profile':r.metadata.get('dense_profile'),'dense_input_coverage':r.metadata.get('dense_input_coverage'),
                        'retrieval_channel_status':r.metadata.get('retrieval_channel_status'),'temporal_view':r.metadata.get('temporal_view'),
                        'retrieval_routes':r.metadata.get('retrieval_routes'),'retrieval_selector':r.metadata.get('retrieval_selector'),
                        'structure_path':r.metadata.get('structure_path'),'image_match':r.metadata.get('image_match'),'beam_path':r.metadata.get('beam_path'),
                        'candidate_fusion':r.metadata.get('candidate_fusion'),
                        'index_generation_id':r.metadata.get('index_generation_id'),'lexical_statistics':r.metadata.get('lexical_statistics'),
                        'source_access_revision':r.metadata.get('source_access_revision'),
                        'source_access_snapshot':r.metadata.get('source_access_snapshot'),
                        'retrieval_score_scope':r.metadata.get('retrieval_score_scope'),
                        'chunk_index':r.metadata.get('chunk_index'),'chunk_count':r.metadata.get('chunk_count')},
                )
                all_evidence.append(evidence)

            trace.append(_append_trace_event(
                state, EventType.TOOL_COMPLETE, "rag",
                f"Retrieved {len(results)} chunks for: {node.query}",
                {"tool_name": "knowledge_base_search", "status": "success", "result_summary": f"{len(results)} rag chunks",
                    'retrieval_channels':agent.last_channel_status},
            ))
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="knowledge_base_search",
                status="success",
                retry_count=node.retry_count,
                result_count=len(results),
            ))
        except ExecutionControlSignal:
            raise
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as e:
            node.status = StepStatus.FAILED
            node.retry_count += 1
            category = _classify_error_category(str(e))
            node.last_error = str(e)
            node.last_error_category = category
            node.terminal_failure = _is_terminal_error_category(category)
            trace.append(_append_trace_event(
                state,
                EventType.TOOL_ERROR,
                "rag",
                f"RAG retrieval failed: {e!s}",
                {"tool_name": "knowledge_base_search", "status": "error", "error": str(e),
                    'retrieval_channels':agent.last_channel_status},
            ))
            _update_tool_safety(tool_history,retrieval_channels=agent.last_channel_status,
                **({'source_ids':node.source_ids,
                    'rag_corpus_scope_id':((state.get('organization_research') or {}).get('corpus') or {}).get('rag_membership',{}).get('scope_id'),
                    'source_read_gaps':[{'source_id':source_id,'reason':'explicit_source_read_failed',
                        'error_category':category,'meaning':'attempt_failure_not_proof_source_missing'} for source_id in node.source_ids]}
                   if node.source_ids else {}))
            _finish_tool_history(tool_history, status="error", error=str(e))
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name="knowledge_base_search",
                status="terminal_error" if node.terminal_failure else "retryable_error",
                retry_count=node.retry_count,
                error_category=category,
                error_message=str(e),
            ))
        tool_histories.append(tool_history)

    trace.append(AgentEvent(
        agent="rag",
        event_type="agent_complete",
        content=f"Collected {len(all_evidence)} evidence from RAG"
    ).model_dump())

    return {
        "collected_evidence": [e.model_dump() for e in all_evidence],
        "tool_histories": tool_histories,
        "node_outcomes": node_outcomes,
        "agent_trace": trace,
    }


# ==============================================================
# 主题 1 & 3: 批量执行 - Fan-out / Fan-in
# ==============================================================

def execute_tool_batch(state: ResearchState) -> list[Send]:
    """
    批量执行工具（主题 1 & 3）。

    主题 1: 自主工作流的并行执行
    主题 3: 工具驱动的多 Agent 协作

    从当前批次节点中，根据节点类型分发到对应的工具 Agent。
    返回 Send 列表，实现并行执行。
    """
    executing_nodes = state.get("current_executing_nodes", [])

    if not executing_nodes:
        return [Send("dag_aggregator", state)]

    dag = deserialize_dag(state["dag"])
    decision = state.get("guardrail_decision") or {}
    enabled_tools = _effective_tool_allowlist(state, decision)
    sends = []
    # Re-evaluate today's grants after the scheduler boundary. Worker
    # projections copy them and cannot mutate a sibling's authority.
    from app.planning_control import tool_batch_state
    dispatch = state

    for node_id in executing_nodes:
        node = next((n for n in dag.nodes if n.node_id == node_id), None)
        if not node:
            continue

        # 根据节点类型分发
        if node.node_type in ("search", "browser", "rag", "mcp") and node.node_type in enabled_tools:
            dispatch = tool_batch_state(dispatch, node.node_type)
            sends.append(Send(node.node_type, tool_payload(dispatch, dag, node)))

    return sends or [Send("dag_aggregator", state)]


# ==============================================================
# 主题 1 & 5: Analyst / Reflection / Report Nodes
# ==============================================================

def _public_read_profile(state, original):
    """Bind strict reads to the frozen catalog, independently of synthesis-only projections."""
    from app.query_understanding import identity

    understanding = state.get("query_understanding") or {}
    if (state.get("organization_research") or state.get("use_internal_docs") is not False
            or (state.get("session") or {}).get("channels") != ["web"]
            or (understanding.get("data_governance") or {}).get("initial_class") != "public"
            or int((understanding.get("scope_contract") or {}).get("target_fetched_pages") or 0) <= 120
            or any(e.get("source_type") != "web" or e.get("source_channel") != "web" for e in original)):
        return None
    compilation = _skill_context(state).get("stage_compilation") or {}
    base = stage_profile(compilation, "analyst") or {}
    entries = base.get("entries") or []
    if not entries or any(e.get("activation") != "registered_metadata_match" for e in entries):
        return None
    # A rejected discovery may stay in the ledger. Never reuse its text,
    # or proceed on missing evidence, a rejected body or a changed policy.
    gaps = state.get("evidence_access_gaps") or []
    denied = {gap.get("evidence_id") for gap in gaps}
    excluded = [e for e in original if e.get("evidence_id") in denied]
    if (len(denied) != len(gaps) or None in denied or len(excluded) != len(denied)
            or {e.get("evidence_id") for e in excluded} != denied
            or any(g.get("reason") != "current_public_source_scope_not_established" for g in gaps)
            or any((e.get("acquisition") or {}).get("coverage") != "discovery_only" for e in excluded)
            or any(e.get("evidence_id") in denied for e in state.get("collected_evidence", []))):
        return None
    return identity([compilation.get("compilation_id"), base, gaps, excluded])


async def analyst_node(state: ResearchState) -> dict:
    """Run an optional native acquisition episode before ordinary synthesis."""
    configuration=((state.get('query_understanding') or {}).get('research_methods') or {}).get('search_r1')
    if configuration is None: return await _analyze_evidence_node(state)
    from app.source_lifecycle import current_synthesis_state
    from app.agents.analyst import AnalystAgent
    from app.search_r1 import advance_search_r1
    state=await current_synthesis_state(state)
    agent=AnalystAgent()
    agent.request_budget=_stage_model_budget(state,'analyst')
    async def checkpoint():
        from app.governance.runtime import RuntimePersistence
        current=await current_synthesis_state(state)
        if current.get('collected_evidence')!=state.get('collected_evidence'):
            raise TokenBudgetExceeded('search_r1_source_access_changed')
        session,budget=_apply_llm_usage_to_state(state,'analyst',_agent_model_usage(agent))
        saved={**state,'session':session,'budget_state':budget}
        sequence=await RuntimePersistence().persist_model_checkpoint(str(state['task_id']),saved,include_analysis=False)
        if sequence is None: raise TokenBudgetExceeded('analysis_checkpoint_unavailable')
        state['session']['checkpoint_seq']=sequence
    try:
        calls,seconds=_channel_budget(state,[])
        update=await advance_search_r1(state,agent.request_budget,checkpoint,
            allowed_tools=_effective_tool_allowlist(state,state.get('guardrail_decision') or {}),
            remaining_calls=calls,remaining_seconds=seconds)
        session,budget=_apply_llm_usage_to_state(state,'analyst',_agent_model_usage(agent))
        state={**state,**update,'session':session,'budget_state':budget}
        if (update.get('research_method_status') or {}).get('search_r1',{}).get('status')=='awaiting_acquisition':
            return {**update,'session':session,'budget_state':budget,'status':'running','runtime_status':'running',
                'agent_trace':[_append_trace_event(state,EventType.AGENT_COMPLETE,'analyst',
                    '专用检索模型提出了补证问题，已交给原计划执行器。',
                    {'kind':'plan_changed','plan_manifest':state.get('plan_manifest')})]}
        result=await _analyze_evidence_node(state)
        return {'method_workflow':state.get('method_workflow'),'research_method_status':state.get('research_method_status'),**result}
    except TokenBudgetExceeded as error:
        return _model_budget_pause(state,agent,'analyst',error)


def _schedule_crag_supplement(
    state: ResearchState,
    crag: dict[str, Any],
    *,
    allowed_tools: set[str],
    remaining_calls: int,
    remaining_seconds: float,
) -> tuple[DAGDefinition, dict[str, Any], list[dict[str, Any]]] | None:
    """Append up to 2 bounded CRAG supplemental search nodes (max 1 round, zero extra LLM calls)."""
    if (
        not crag.get("supplement_recommended")
        or not crag.get("suggested_queries")
        or "search" not in allowed_tools
        or remaining_calls <= 0
        or remaining_seconds <= 15
        or not state.get("dag")
        or not state.get("plan_manifest")
    ):
        return None
    from copy import deepcopy
    from app.graph.state import PlanEdge
    from app.query_understanding import identity

    dag = deserialize_dag(state["dag"])
    manifest = state["plan_manifest"]
    policy = _effective_planning_policy(state)
    existing_queries = {n.query.strip().casefold() for n in dag.nodes if n.node_type == "search"}
    existing_ids = {n.node_id for n in dag.nodes}
    max_add = min(2, remaining_calls, max(0, policy.max_plan_nodes - len(dag.nodes)))
    if max_add <= 0:
        return None

    rows: list[dict[str, Any]] = []
    for raw_query in crag.get("suggested_queries") or []:
        if len(rows) >= max_add:
            break
        q = str(raw_query or "").strip()
        if len(q) < 2 or q.casefold() in existing_queries:
            continue
        node_id = "crag_sup_" + identity({"query": q, "rev": manifest.get("revision", 0)})[:14]
        if node_id in existing_ids:
            continue
        node = PlanNode(
            node_id=node_id,
            node_type="search",
            query=q,
            depends_on=[],
            parallel=True,
            timeout_seconds=max(10, min(60, int(remaining_seconds))),
            max_retries=1,
        )
        dag.nodes.append(node)
        existing_queries.add(q.casefold())
        existing_ids.add(node_id)
        rows.append({
            "node_id": node_id,
            "node_type": "search",
            "query": q,
            "depends_on": [],
            "parallel": True,
            "condition": "always",
            "status": "pending",
            "purpose": "CRAG证据充分性单轮补证检索",
        })
    if not rows:
        return None
    for node in dag.nodes:
        if node.node_type == "analyst":
            node.depends_on = list(dict.fromkeys([*node.depends_on, *(row["node_id"] for row in rows)]))
    dag.edges = [
        PlanEdge(from_node=dep, to_node=node.node_id)
        for node in dag.nodes
        for dep in node.depends_on
    ]
    updated = deepcopy(manifest)
    updated.update(
        parent_plan_version=manifest.get("plan_version"),
        revision=int(manifest.get("revision", 0)) + 1,
        reason="crag_insufficient_evidence_supplement",
        dependency_batches=dependency_batches(dag.nodes),
    )
    nodes_by_id = {node.node_id: node for node in dag.nodes}
    updated["steps"] = [
        {**step, "depends_on": list(nodes_by_id[step["node_id"]].depends_on)}
        if isinstance(step, dict) and step.get("node_id") in nodes_by_id
        else step
        for step in manifest.get("steps", [])
    ] + rows
    updated["adjustments"] = [{
        "reason": "crag_insufficient_evidence_supplement",
        "grade": crag.get("grade"),
        "gaps": crag.get("gaps") or [],
        "node_ids": [row["node_id"] for row in rows],
        "extra_model_calls": 0,
        "root_budget_changed": False,
    }]
    updated.pop("plan_version", None)
    updated["plan_version"] = identity(updated)
    return dag, updated, rows


async def _analyze_evidence_node(state: ResearchState) -> dict:
    """
    Analyst Agent: 综合证据生成分析（主题 1）。

    主题 1: 自主工作流中的分析阶段
    输入所有收集到的证据，生成结构化分析

    输入: collected_evidence
    输出: analysis, agent_trace
    """
    from app.agents.analyst import AnalystAgent
    from app.source_lifecycle import current_synthesis_state
    before_access = state.get('analysis_workflow') or {}
    original_evidence = state.get('collected_evidence') or []
    state=await current_synthesis_state(state)
    lineage=before_access.get('public_work_reads') or {}
    pending_read=lineage.get('pending')
    if before_access.get('public_read_access_invalidated') or (pending_read and
            (not state.get('analysis_workflow') or
             (state.get('evidence_access_gaps') or [])!=pending_read.get('prior_access_gaps',[]))):
        paused=_model_budget_pause(state,AnalystAgent(),'analyst',TokenBudgetExceeded('analysis_sources_changed'))
        return {**paused,'analysis':'','verification':None,'organization_result':None,'analysis_workflow':{
            'status':'paused','stop_reason':'analysis_sources_changed','public_read_access_invalidated':True,
            'paid_phase_ids':before_access.get('paid_phase_ids') or list(before_access.get('completed',{}))}}
    # A failed acquisition remains a failed step, while the root is actively
    # synthesizing the retained material. Do not mirror it as a failed root.
    state={**state,'runtime_status':RuntimeStatus.RUNNING.value}
    from app.organization_findings import build_organization_findings
    from app.graph.state import AgentEvent, deserialize_evidence
    from app.observability.trace import EventType

    from app.research_context import reuse_retained_synthesis
    reused=None if lineage.get('pending') else reuse_retained_synthesis(state,_synthesis_question(state),
        _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst'))
    if reused is not None:
        control={**(state.get('iteration_control') or {}),'action':'report',
            'reason':'unchanged_material_analysis_reused',
            'no_gain_rounds':int((state.get('iteration_control') or {}).get('no_gain_rounds') or 0)+1,
            'semantic_review':'final_report_claim_audit_still_required'}
        return {**reused,'runtime_status':RuntimeStatus.RUNNING.value,
            'evidence_access_gaps':state.get('evidence_access_gaps',[]),
            'revision_needed':False,'iteration_control':control,
            'agent_trace':[_append_trace_event(state,EventType.AGENT_COMPLETE,'analyst',
                '补证未增加正文或资料版本，保留已完成分析并进入正文审核；不代表原结论已核实。',
                {'reason':control['reason'],'model_calls':0})]}

    evidence_list = [deserialize_evidence(e) for e in state.get("collected_evidence", [])]
    organization_result = build_organization_findings(state.get("organization_research"), state.get("collected_evidence", []), None)
    evidence_gate = build_evidence_gate(evidence_list)
    decision = state.get("guardrail_decision") or {}
    reject_if_no_evidence = bool(decision.get("reject_if_no_evidence", True))

    start_event = _append_trace_event(
        state, EventType.AGENT_START, "analyst",
        f"Analyzing {len(evidence_list)} evidence items"
    )

    if not evidence_gate.allowed and reject_if_no_evidence:
        message = build_answer_gate_message(evidence_gate)
        record_guardrail_event(
            state,
            agent="analyst",
            event_type="answer_gate",
            content=message,
            metadata=evidence_gate.model_dump(),
        )
        trace = [start_event, AgentEvent(
            agent="analyst",
            event_type="agent_complete",
            content=message,
        ).model_dump()]
        return {
            "analysis": message,
            "runtime_status": RuntimeStatus.RUNNING.value,
            'evidence_access_gaps':state.get('evidence_access_gaps',[]),
            "organization_result": organization_result,
            "evidence_status": evidence_gate.model_dump(),
            "revision_needed": False,
            "agent_trace": trace,
        }

    # Bounded 1-round zero-LLM CRAG evidence sufficiency gate before synthesis.
    from app.evidence_selection import assess_evidence_sufficiency, publication_leads
    from app.research_perspectives import perspective_context
    leads = publication_leads(evidence_list)
    crag_sub_questions = [
        str(p.get("question") or p.get("title") or "").strip()
        for p in perspective_context(state)
        if isinstance(p, dict) and (p.get("question") or p.get("title"))
    ] or None
    crag = assess_evidence_sufficiency(
        state["user_query"],
        [ev for num, ev in enumerate(evidence_list, 1) if num not in leads and ev.content.strip()
         and (ev.acquisition or {}).get("coverage") not in {"metadata_only", "snippet_only", "metadata"}],
        sub_questions=crag_sub_questions,
        scope_contract=(state.get("query_understanding") or {}).get("scope_contract"),
    )
    organization_result = {**(organization_result or {}), "evidence_sufficiency": crag}
    prev_control = dict(state.get("iteration_control") or {})
    crag_rounds = int(prev_control.get("crag_supplement_rounds") or 0)
    seeds_only = ((state.get("organization_research") or {}).get("corpus") or {}).get("collection_mode") == "seeds_only"
    if (
        crag.get("supplement_recommended")
        and crag_rounds < 1
        and not state.get("analysis_workflow")
        and not seeds_only
    ):
        crag_budget = _build_budget_state(state)
        if not crag_budget.get("hard_stop_reason"):
            calls, seconds = _channel_budget(state, [])
            scheduled = _schedule_crag_supplement(
                state,
                crag,
                allowed_tools=_effective_tool_allowlist(state, decision),
                remaining_calls=calls,
                remaining_seconds=seconds,
            )
            if scheduled is not None:
                sup_dag, sup_manifest, sup_rows = scheduled
                sup_control = {
                    **prev_control,
                    "crag_supplement_rounds": crag_rounds + 1,
                    "crag_status": "awaiting_supplement",
                    "crag_assessment": crag,
                }
                sup_event = _append_trace_event(
                    state,
                    EventType.AGENT_COMPLETE,
                    "analyst",
                    f"证据充分性检查为 {crag['grade']}，已安排 {len(sup_rows)} 条单轮定向补证检索。",
                    {
                        "kind": "crag_supplement",
                        "evidence_sufficiency": crag,
                        "plan_manifest": sup_manifest,
                        "supplement_nodes": sup_rows,
                    },
                )
                return {
                    "dag": serialize_dag(sup_dag),
                    "plan_manifest": sup_manifest,
                    "plan_history": [
                        *(state.get("plan_history") or []),
                        {key: sup_manifest[key] for key in ("plan_version", "revision", "reason", "strategy", "adjustments") if key in sup_manifest},
                    ][-32:],
                    "organization_result": organization_result,
                    "iteration_control": sup_control,
                    "status": TaskStatus.RUNNING.value,
                    "runtime_status": RuntimeStatus.RUNNING.value,
                    "agent_trace": [start_event, sup_event],
                }
    crag_control_update: dict[str, Any] = {}
    if prev_control.get("crag_status") == "awaiting_supplement":
        crag_control_update = {
            "iteration_control": {
                **prev_control,
                "crag_status": "completed",
                "crag_assessment": crag,
            }
        }

    agent = AnalystAgent()
    from app.public_work_supplement import PublicReadScheduled, enabled as public_read_enabled
    if public_read_enabled(state.get('organization_research')):
        from app.discovery_handoff import extend_reads
        agent.public_work_state = state
        def schedule_public_work(output, source_ids):
            if not state.get('dag') or not state.get('plan_manifest'):
                return None
            calls,seconds = _channel_budget(state, [])
            dag,manifest,rows = extend_reads(state,deserialize_dag(state['dag']),
                remaining_calls=calls,remaining_seconds=seconds,
                allowed_tools=_effective_tool_allowlist(state, decision),
                public_work={'output':output,'source_ids':source_ids})
            return PublicReadScheduled(dag,manifest,rows) if rows else None
        agent.schedule_public_work = schedule_public_work
    agent.request_budget = _stage_model_budget(state,'analyst')
    agent.model_routing=state.get('model_routing')
    agent.research_strategy=(state.get('query_understanding') or {}).get('research_strategy')
    agent.scope_contract=(state.get('query_understanding') or {}).get('scope_contract')
    agent.crawl_telemetry=state.get('crawl_telemetry')
    loop=asyncio.get_running_loop()
    checkpoint_sequence=int(state.get('session',{}).get('checkpoint_seq') or 0)
    checkpoint_step='not_started'
    async def save_question(progress):
        nonlocal checkpoint_sequence,checkpoint_step
        checkpoint_step='current_source_access'
        from app.governance.runtime import RuntimePersistence
        from app.observability.sse_manager import get_sse_manager
        if progress.get('status')=='running' and progress.get('active_phase') not in progress.get('completed',{}):
            current=await current_synthesis_state(state)
            retained={item.get('evidence_id') for item in current.get('collected_evidence',[])}
            if (retained!={item.evidence_id for item in evidence_list}
                    or current.get('collected_evidence')!=state.get('collected_evidence')):
                state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
                state['collected_evidence']=current.get('collected_evidence',[])
                state['analysis_workflow']=None;state['analysis']='';state['organization_result']=None;state['verification']=None
                agent.last_workflow=None
                raise TokenBudgetExceeded('analysis_sources_changed')
        session,budget=_apply_llm_usage_to_state(state,'analyst',_agent_model_usage(agent))
        checkpoint={**state,'analysis_workflow':progress,'session':session,'budget_state':budget}
        checkpoint_step='database_checkpoint'
        sequence=await RuntimePersistence().persist_analysis_checkpoint(str(state['task_id']),checkpoint)
        if sequence is None:raise TokenBudgetExceeded('analysis_checkpoint_unavailable')
        checkpoint_sequence=sequence
        # Persistence reconciles current receipts; publish that exact snapshot,
        # not the pre-transaction budget or its private ledger.
        retained_budget=checkpoint['budget_state']
        state['session']['checkpoint_seq']=sequence
        state['analysis_workflow']=progress
        checkpoint_step='committed_progress_stream'
        # The DB checkpoint is authoritative. The existing root/stage mirror
        # owns file delivery; waiting for its entire historical JSON here can
        # turn a committed question into a false 30-second checkpoint failure.
        recovered=progress.get('active_phase') in progress.get('completed',{}) and bool(
            (progress.get('recovery_counts') or {}).get(progress.get('active_phase')))
        event={
            'agent':'analyst','status':'running','session_id':str(state['task_id']),
            'execution_id':str(session['execution_id']),'checkpoint_seq':sequence,
            'plan_version':(state.get('plan_manifest') or {}).get('plan_version'),
            'budget_state':{key:retained_budget[key] for key in (
                'unlimited','used_total_tokens','max_total_tokens','used_tool_calls','max_tool_calls',
                'elapsed_wall_clock_seconds','max_wall_clock_seconds','inflight_model_requests') if key in retained_budget},
            'analysis_progress':{'phase':progress.get('active_phase'),
                'status':progress['status'],'completed_steps':len(progress['completed']),
                'stop_reason':progress.get('stop_reason') if progress['status']=='paused' else None,
                **({'reading_selection':{'selected_count':len(progress['representative_reading']['selected_output_ids']),
                    'accepted_count':progress['representative_reading']['accepted_output_count']}}
                    if progress.get('representative_reading') else {})},
            **({'recovery':{'status':'resolved','message':'自动修复后，当前分析问题已完成。'}} if recovered else {})}
        try:await get_sse_manager().publish(str(state['task_id']),EventType.STATE_UPDATE.value,event)
        except Exception:
            logger.warning('Analysis progress stream unavailable after committed checkpoint %s',sequence)
        checkpoint_step='committed'
    def on_question(progress):
        future=asyncio.run_coroutine_threadsafe(save_question(progress),loop)
        try:future.result(timeout=30)
        except TokenBudgetExceeded:raise
        except Exception as error:
            future.cancel()
            failure=TokenBudgetExceeded('analysis_checkpoint_unavailable')
            failure.admission={'reason':'analysis_checkpoint_operation_unavailable','operation':checkpoint_step,
                'error_type':type(error).__name__,'last_committed_checkpoint_seq':checkpoint_sequence}
            raise failure from error
    agent.on_capability_upgrade=lambda decision:on_question(agent.last_workflow)
    try:
        from app.research_methods import prepare_raptor
        async def save_method():
            nonlocal checkpoint_sequence
            from app.governance.runtime import RuntimePersistence
            current=await current_synthesis_state(state)
            if current.get('collected_evidence')!=state.get('collected_evidence'):
                state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
                state['collected_evidence']=current.get('collected_evidence',[])
                raise TokenBudgetExceeded('analysis_sources_changed')
            session,budget=_apply_llm_usage_to_state(state,'analyst',_agent_model_usage(agent))
            checkpoint={**state,'session':session,'budget_state':budget}
            sequence=await RuntimePersistence().persist_model_checkpoint(str(state['task_id']),checkpoint,include_analysis=False)
            if sequence is None:raise TokenBudgetExceeded('analysis_checkpoint_unavailable')
            checkpoint_sequence=sequence
            state['session']['checkpoint_seq']=sequence
        await prepare_raptor(state,agent,save_method)
        from app.native_research import prepare_self_rag
        await prepare_self_rag(state,agent,save_method)
        from app.evidence_selection import detect_evidence_contradictions
        evidence_contradictions = detect_evidence_contradictions(
            evidence_list,
            _synthesis_question(state),
        )
        effective_analyst_hints = _agent_skill_hints(state, "analyst")
        agent.analysis_binding_hints = effective_analyst_hints
        if evidence_contradictions.get("contradictions"):
            conflict_lines = [
                f"- {c.get('entity', '')} / {c.get('metric', '')}: "
                + " vs ".join(
                    f"[{item.get('source_id', '?')}] {item.get('raw', item.get('value', ''))}"
                    for item in (c.get("claims") or [])[:3]
                )
                for c in (evidence_contradictions.get("contradictions") or [])[:5]
            ]
            conflict_note = (
                "跨源数值/事实分歧提醒（请在分析中显式对比并注明来源差异，不要静默平均）：\n"
                + "\n".join(conflict_lines)
            )
            effective_analyst_hints = [*(effective_analyst_hints or []), conflict_note]
        question = _synthesis_question(state)
        session_scope = state.get("session") or {}
        profile = _public_read_profile(state, original_evidence)
        if (not state.get("organization_research") and (not state.get("evidence_access_gaps") or profile)
                and state.get("task_id") and session_scope.get("owner_id") and session_scope.get("execution_id")):
            from app.query_understanding import identity
            guidance = (state.get("method_workflow") or {}).get("perspective_guidance")
            authority = identity({
                "task": state["task_id"], "owner": session_scope["owner_id"],
                "execution": session_scope["execution_id"], "guardrail": decision,
                "policy": (state.get("query_understanding") or {}).get("data_governance"),
                "guidance": guidance, "strategy": agent.research_strategy,
            })
            stable = question if guidance else _synthesis_question(state, include_perspectives=False)
            agent.wide_reading_context = (question, stable, authority)
            agent.wide_reading_profile = profile
        analysis_text = await asyncio.to_thread(agent.analyze,question,evidence_list,
            skill_prompt=_skill_prompt(state, 'analyst') or None,
            analyst_hints=effective_analyst_hints,organization_research=state.get("organization_research"),
            resume_state=state.get('analysis_workflow'),on_progress=on_question)
    except PublicReadScheduled as scheduled:
        session,budget_state = _apply_llm_usage_to_state(state,'analyst',_agent_model_usage(agent))
        session['checkpoint_seq'] = checkpoint_sequence
        result = {'analysis_workflow':agent.last_workflow,'session':session,'budget_state':budget_state,
                  'method_workflow':state.get('method_workflow'),'research_method_status':state.get('research_method_status'),
                  'status':TaskStatus.RUNNING.value,'runtime_status':RuntimeStatus.RUNNING.value}
        if scheduled.rows:
            manifest = scheduled.manifest
            result.update(dag=serialize_dag(scheduled.dag),plan_manifest=manifest,
                plan_history=[*(state.get('plan_history') or []),{key:manifest[key] for key in
                    ('plan_version','revision','reason','strategy','adjustments') if key in manifest}][-32:],
                agent_trace=[_append_trace_event(state,EventType.AGENT_COMPLETE,'analyst',
                    '已为缺少全文证据的作品安排同版本 PDF 补读。',
                    {'kind':'plan_changed','plan_manifest':manifest,'source_reads':scheduled.rows})])
        return result
    except TokenBudgetExceeded as error:
        if error.reason in {'insufficient_context_budget','token_budget_exhausted'}:
            from app.research_context import retained_revision_handoff
            handoff=retained_revision_handoff(state,_synthesis_question(state),
                _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst'))
            if handoff is not None:
                session,budget_state=_apply_llm_usage_to_state(state,'analyst',_agent_model_usage(agent))
                return {**handoff,'session':session,'budget_state':budget_state,
                    'status':TaskStatus.RUNNING.value,'runtime_status':RuntimeStatus.RUNNING.value,
                    'agent_trace':[_append_trace_event(state,EventType.AGENT_COMPLETE,'analyst',
                        '修订阶段输入空间不足，保留完整分析及新增资料，转入报告纠正和逐项核对。',
                        {'reason':'retained_revision_handoff','completed_analysis_reused':True})]}
        return _model_budget_pause(state,agent,'analyst',error)
    organization_result = build_organization_findings(
        state.get("organization_research"), state.get("collected_evidence", []), agent.last_organization_data,
    )
    if evidence_contradictions.get("contradictions"):
        organization_result = {**(organization_result or {}), "evidence_contradictions": evidence_contradictions}
    from app.organization_deep_dive import reconcile_retained_technical, uses_phase_locations
    if (organization_result and organization_result.get('technical_reading')
            and uses_phase_locations(state.get('organization_research'))):
        organization_result['technical_reading']=reconcile_retained_technical(
            state['organization_research'],organization_result,state.get('collected_evidence',[]),agent.last_workflow)
    from app.research_judgments import VERSION as JUDGMENT_VERSION, build_judgments
    actual_strategy=getattr(agent,'active_research_strategy_version',None) if state.get('organization_research') else (
        (agent.research_strategy or {}).get('version'))
    if actual_strategy==JUDGMENT_VERSION:
        judgments=agent.last_judgment_view or build_judgments(agent.last_judgments,
            state.get('collected_evidence',[]),agent.last_context_manifest,
            configuration=state.get('organization_research'),findings=organization_result)
        organization_result={**(organization_result or {}),'research_judgments':judgments}
    if organization_result and 'source_checks' in organization_result:
        organization_result['source_checks']['analyst_excerpt_evidence_ids'] = agent.last_evidence_ids
        organization_result['extraction'] = agent.last_extraction_status
        organization_result['analyst_context'] = agent.last_context_manifest
        if agent.last_workflow.get('representative_reading') and organization_result.get('technical_reading'):
            organization_result['technical_reading']['reading_selection']=agent.last_workflow['representative_reading']
    elif agent.last_context_manifest:
        organization_result={**(organization_result or {}),'analyst_context':agent.last_context_manifest}
    previous_drawing=(state.get('organization_result') or {}).get('chart_rendering')
    if isinstance(previous_drawing,dict) and previous_drawing.get('cache_id'):
        # Carry only a prior trusted result as a cache candidate. The renderer
        # still compares current data/policy/owner/evidence before any reuse.
        organization_result={**(organization_result or {}),'chart_rendering':previous_drawing}
    session, budget_state = _apply_llm_usage_to_state(state, "analyst", _agent_model_usage(agent))
    session['checkpoint_seq']=checkpoint_sequence

    complete_content = (
        "Analysis complete without external evidence"
        if not evidence_gate.allowed
        else "Analysis complete"
    )
    complete_event = _append_trace_event(state, EventType.AGENT_COMPLETE, "analyst", complete_content)

    trace = [start_event, complete_event, AgentEvent(
        agent="analyst",
        event_type="agent_complete",
        content=f"Generated {len(analysis_text)} chars of analysis from {len(evidence_list)} evidence items"
    ).model_dump()]

    analysis_workflow = agent.last_workflow
    if (not analysis_workflow and analysis_text and not state.get('organization_research')
            and (state.get('output_length') or session.get('output_length')) == 'long'):
        # The single-pass analyst has no organization phases. Bind its actual
        # inputs so the same continuation route can validate a saved long draft.
        from app.research_context import analysis_binding, CONTEXT_PACKING_VERSION, QUESTION_SEED_VERSION
        analysis_workflow = {
            'schema_version':'adrs-analysis-questions-v2', 'status':'completed',
            'question_seed_version':QUESTION_SEED_VERSION, 'context_packing_version':CONTEXT_PACKING_VERSION,
            'research_strategy_version':actual_strategy,
            'binding':analysis_binding(_synthesis_question(state), state.get('organization_research'),
                _skill_prompt(state,'analyst') or None, _agent_skill_hints(state,'analyst'), evidence_list,
                research_strategy_version=actual_strategy),
            'completed':{'synthesis':{'analysis_text':analysis_text}}, 'attempts':{'synthesis':1},
        }
    return {
        "analysis": analysis_text,
        "runtime_status": RuntimeStatus.RUNNING.value,
        'analysis_workflow':analysis_workflow or None,
        'method_workflow':state.get('method_workflow'),'research_method_status':state.get('research_method_status'),
        'evidence_access_gaps':state.get('evidence_access_gaps',[]),
        "organization_result": {**(organization_result or {}), "evidence_sufficiency": crag},
        "evidence_status": evidence_gate.model_dump(),
        "session": session,
        **crag_control_update,
        "budget_state": budget_state,
        "agent_trace": trace,
    }


async def reflection_node(state: ResearchState) -> dict:
    """
    Reflection Agent: 自校验与验证（主题 1 & 5）。

    主题 5: Self-Reflection & Verification
    - 校验分析的事实性、一致性、完整性
    - 检测幻觉声明
    - 决定是否需要重规划

    输入: analysis, collected_evidence
    输出: verification, revision_needed, agent_trace
    """
    from app.agents.reflection import ReflectionAgent
    from app.source_lifecycle import current_synthesis_state
    state=await current_synthesis_state(state)
    from app.graph.state import AgentEvent, deserialize_evidence
    from app.observability.trace import EventType, emit_event

    evidence_list = [deserialize_evidence(e) for e in state.get("collected_evidence", [])]
    if not evidence_list and (state.get("guardrail_decision") or {}).get("reject_if_no_evidence", True):
        verification = VerificationResult(needs_revision=False).model_dump()
        control = iteration_decision({**state, 'verification': verification, 'revision_needed': False},
            _effective_planning_policy(state))
        control.update(action='report', reason='no_accessible_evidence')
        return {"verification": verification, "revision_needed": False, 'iteration_control': control,
            'evidence_access_gaps':state.get('evidence_access_gaps',[]),'analysis':state.get('analysis',''),'organization_result':state.get('organization_result')}

    emit_event(
        state, EventType.AGENT_START, "reflection",
        f"Validating analysis with {len(evidence_list)} evidence items"
    )

    agent = ReflectionAgent()
    from app.research_learning import learning_context,ingest_learning
    agent.learning_context=learning_context(state)
    from app.research_perspectives import perspective_context, ingest_curation
    agent.perspective_context=perspective_context(state)
    agent.request_budget = _stage_model_budget(state,'reflection')
    agent.model_routing=state.get('model_routing')
    try:
        from app.agents.analyst import reflection_findings as review_inputs
        from app.organization_deep_dive import task_reading_progress
        progress=task_reading_progress(state.get('analysis_workflow'),configuration=state.get('organization_research'),
            evidence=[row.model_dump(mode='json') for row in evidence_list],tool_histories=state.get('tool_histories') or [])
        verification: VerificationResult = await asyncio.to_thread(agent.reflect,
            _research_question(state),state["analysis"],evidence_list,
            skill_prompt=_skill_prompt(state, 'reflection') or None,
            reflection_hints=_agent_skill_hints(state, "reflection"),organization_research=state.get('organization_research'),
            research_findings=review_inputs(state.get('organization_result'), evidence_list, state["analysis"]),
            reading_progress=progress)
    except TokenBudgetExceeded as error:
        if (not agent.request_budget.calls and state.get('analysis') and error.reason in {
                'token_budget_exhausted','insufficient_context_budget','model_time_reservation_exhausted'}):
            session,budget_state = _apply_llm_usage_to_state(state,'reflection',_agent_model_usage(agent))
            return {'session':session,'budget_state':budget_state,'revision_needed':False,
                'verification':VerificationResult(needs_revision=False).model_dump(),
                'iteration_control':{'action':'report','reason':'preserve_final_report_and_audit_allowance'},
                'agent_trace':[{'agent':'reflection','event_type':'agent_complete',
                    'content':'反思阶段余量不足，保留报告及最终审核额度；未执行本轮反思。'}]}
        return _model_budget_pause(state,agent,'reflection',error)
    session, budget_state = _apply_llm_usage_to_state(state, "reflection", _agent_model_usage(agent))
    verification_data=verification.model_dump()
    verification_data['response_status']=agent.last_context_manifest.get('status','response_error')
    readiness=agent.last_context_manifest.get('scope')=='key_research_judgments_not_final_report_verification'
    if readiness:verification_data['review_scope']=agent.last_context_manifest['scope']
    reflection_findings={**(state.get('organization_result') or {}),
        'reflection_context':agent.last_context_manifest}

    # 追踪校验结果
    if verification_data['response_status']!='valid':
        emit_event(state, EventType.REFLECTION, 'reflection',
            '反思响应未完成；已保留实际响应与用量，报告仍须完整核对。')
    elif readiness:
        emit_event(state,EventType.AGENT_COMPLETE,'reflection',
            '研究评审建议补充关键证据或调整计划。' if verification.needs_revision else '研究评审建议进入写作；成稿仍须事实、读者与图文审核。')
    elif verification.needs_revision:
        emit_event(
            state, EventType.AGENT_COMPLETE, "reflection",
            f"Verification failed: confidence={verification.overall_confidence:.2f}, "
            f"hallucination_rate={verification.hallucination_rate:.2%}, "
            f"needs_revision=True"
        )
    else:
        emit_event(
            state, EventType.AGENT_COMPLETE, "reflection",
            f"Verification passed: confidence={verification.overall_confidence:.2f}, "
            f"citation_coverage={verification.citation_coverage:.2%}"
        )

    trace = [AgentEvent(
        agent="reflection",
        event_type="agent_complete",
        content=((f"Research readiness: needs_revision={verification.needs_revision}; final report not certified" if readiness else
            f"Verification: confidence={verification.overall_confidence:.2f}, needs_revision={verification.needs_revision}")
            if verification_data['response_status']=='valid' else '反思格式恢复未完成；原响应与用量已保留。')
    ).model_dump()]

    learning=ingest_learning(state,agent.last_learning,agent.learning_context) if verification_data['response_status']=='valid' else {}
    curation=ingest_curation({**state, **learning},agent.last_perspective_curation) if verification_data['response_status']=='valid' else {}
    control = iteration_decision({**state, **curation, 'verification': verification_data,
        'revision_needed': verification.needs_revision, 'budget_state': budget_state},
        _effective_planning_policy(state))
    trace.append(AgentEvent(agent='reflection', event_type='iteration_decision',
        content=f"{control['action']}: {control['reason']}").model_dump())
    if learning:
        from app.research_learning import validate_episode_for_admission
        raw_episodes = ((learning.get('method_workflow') or {}).get('learning') or {}).get('episodes') or []
        new_episodes = [ep for ep in raw_episodes if isinstance(ep, dict) and validate_episode_for_admission(ep)[0]]
        owner_id = (state.get('session') or {}).get('owner_id')
        if new_episodes and owner_id:
            try:
                from app.db.connection import get_db_pool
                from app.db.presets import record_episodic_memory
                pool = await get_db_pool()
                async with pool.acquire() as conn:
                    await record_episodic_memory(
                        conn,
                        str(owner_id),
                        str(state.get('task_id') or ''),
                        str(state.get('user_query') or ''),
                        new_episodes,
                        conditions={'query_type': (state.get('query_understanding') or {}).get('query_type')},
                    )
            except Exception as ep_err:
                logger.warning(f"Failed to persist cross-task Reflexion episodes: {ep_err}")
    return {
        **learning,
        **curation,
        "verification": verification_data,
        'iteration_control': control,
        'evidence_access_gaps':state.get('evidence_access_gaps',[]),
        'analysis':state.get('analysis',''),'organization_result':reflection_findings,
        "revision_needed": verification.needs_revision,
        "session": session,
        "budget_state": budget_state,
        "agent_trace": trace,
    }


def should_revise(state: ResearchState) -> str:
    """
    条件路由：判断是否需要重规划（主题 5）。

    主题 5: 自校验失败 → 重规划循环
    - 检查 verification.needs_revision
    - 检查 revision_count < max_revisions
    """
    if state.get('status') == 'paused':
        return 'budget_stop'
    control = state.get('iteration_control') or iteration_decision(state, _effective_planning_policy(state))
    return {'replan': 'replan', 'pause': 'approval_reviewer'}.get(control['action'], 'generate_report')


def _format_replan_brief(state: ResearchState, revision_count: int, read_gap: int = 0) -> tuple[dict[str, Any], str]:
    """Build structured ReplanBrief from verification & iteration_control (WFL-10)."""
    verification = state.get("verification") or {}
    iteration_ctrl = state.get("iteration_control") or {}
    brief: dict[str, Any] = {
        "revision_count": revision_count,
        "revision_focus": verification.get("revision_focus"),
        "gap_reasons": list(iteration_ctrl.get("gap_reasons") or [])[:6],
        "hallucinated_claims": list(verification.get("hallucinated_claims") or [])[:5],
        "conflicts": list(verification.get("conflicts") or [])[:5],
        "missing_evidence": list(verification.get("missing_evidence") or [])[:5],
    }
    if read_gap:
        target = state["query_understanding"]["scope_contract"]["target_fetched_pages"]
        brief["gap_reasons"] = ["public_read_shortfall"]
        brief["revision_focus"] = (
            f"本轮公开检索后，{target} 页阅读目标还差 {read_gap} 页。请围绕原问题拟定不同的简短检索词，"
            "优先补充不同站点的原始研究、技术文档及可对照的反例，不放宽相关性或时间范围。")
    lines = [f"Replan Brief (round {revision_count}):"]
    if brief["revision_focus"]:
        lines.append(f"- Focus: {brief['revision_focus']}")
    if brief["gap_reasons"]:
        lines.append(f"- Gap reasons: {', '.join(str(x) for x in brief['gap_reasons'])}")
    if brief["hallucinated_claims"]:
        lines.append("- Unverified/hallucinated claims to verify: " + "; ".join(str(x)[:160] for x in brief["hallucinated_claims"]))
    if brief["conflicts"]:
        lines.append("- Conflicting claims to resolve: " + "; ".join(str(x)[:160] for x in brief["conflicts"]))
    if brief["missing_evidence"]:
        lines.append("- Missing evidence targets: " + "; ".join(str(x)[:160] for x in brief["missing_evidence"]))
    return brief, ("\n".join(lines) if len(lines) > 1 else "")


def replan_node(state: ResearchState) -> dict:
    """
    重规划节点：增加重规划计数，重置 DAG（主题 1 & 5）。

    主题 5: 重新调用 Planner Agent 生成新的 DAG
    主题 1: 自主工作流的迭代循环
    """
    import httpx
    import ssl
    from openai import APIConnectionError, InternalServerError, RateLimitError
    from app.research_context import capture_retained_synthesis
    retained=capture_retained_synthesis(state,_synthesis_question(state),
        _skill_prompt(state,'analyst') or None,_agent_skill_hints(state,'analyst'))
    revision_count = state.get("revision_count", 0) + 1
    previous_dag = deserialize_dag(state["dag"]) if state.get("dag") else None
    previous_plan_version = (state.get("plan_manifest") or {}).get("plan_version")

    session = state.get("session", {})
    session["revision_count"] = revision_count
    session["updated_at"] = utc_now_naive().isoformat()

    from app.agents.planner import PlannerAgent

    failure_memory = state.get("failure_memory")
    from app.research_learning import planner_learning_hints
    from app.research_perspectives import perspective_replan_hints, preserve_uncovered_questions
    cross_task_episodes = (state.get("session") or {}).get("cross_task_episodes")
    read_gap = _initial_public_read_gap(state)
    replan_brief, replan_brief_text = _format_replan_brief(state, revision_count, read_gap)
    planning_hints = "\n".join(
        part for part in (
            replan_brief_text,
            _format_failure_memory_notes(failure_memory),
            planner_learning_hints(state, cross_task_episodes=cross_task_episodes),
            perspective_replan_hints(state),
        ) if part and part.strip()
    )
    agent = PlannerAgent()
    agent.stage_skill_compilation=_skill_context(state).get('stage_compilation')
    agent.request_budget = _stage_model_budget(state,'replan')
    agent.model_routing=state.get('model_routing')
    agent.research_strategy=(state.get('query_understanding') or {}).get('research_strategy')
    try:
        dag = agent.create_dag(state['user_query'],query_contract=_plan_contract(state),
            planning_strategy=_effective_planning_policy(state).strategy,
            query_type=(state.get('query_understanding') or {}).get('query_type'),
            analysis_depth=((state.get('query_understanding') or {}).get('slots') or {}).get('depth', 'auto'),
            scope_contract=(state.get('query_understanding') or {}).get('scope_contract'),
            revision_focus=replan_brief.get('revision_focus'),
            hallucinated_claims=replan_brief.get('hallucinated_claims'),
            evidence_conflicts=replan_brief.get('conflicts'),
            guardrail_decision=state.get('guardrail_decision'),
            planning_hints=planning_hints or None,skill_prompt=_skill_prompt(state, 'planner') or None,
            planner_hints=_agent_skill_hints(state, "planner"),use_internal_docs=bool(state.get("use_internal_docs", False)),
            rag_group=state.get("rag_group"),organization_research=state.get("organization_research"))
    except TokenBudgetExceeded as error:
        return {**_model_budget_pause(state,agent,'replan',error),'retained_synthesis':retained}
    except (APIConnectionError, InternalServerError, RateLimitError, httpx.TimeoutException,
            httpx.NetworkError, httpx.RemoteProtocolError, TimeoutError, ConnectionError) as error:
        from app.research_interruption import temporary_planner_throttling
        if ((not state.get('analysis') and not read_gap) or not state.get('collected_evidence') or state.get('pending_approvals')
                or isinstance(error, RateLimitError) and not temporary_planner_throttling(error.body)
                or isinstance(error, InternalServerError) and error.status_code not in {500, 502, 503, 504}):
            raise
        cause = error
        for _ in range(6):
            if isinstance(cause, ssl.SSLCertVerificationError):
                raise
            cause = cause.__cause__
            if cause is None:
                break
        from app.observability.trace import EventType
        from app.execution_control import check_execution
        check_execution()
        session, budget_state = _apply_llm_usage_to_state(state, 'replan', _agent_model_usage(agent))
        # No new plan was accepted. Preserve its version, analysis, receipts
        # and unresolved review claims for the normal report and audit gates.
        manifest = state.get('plan_manifest') or {}
        control = state.get('iteration_control') or {}
        reason = 'read_refill_unavailable' if read_gap else 'supplementary_plan_unavailable'
        next_stage = 'analyst' if read_gap else 'report'
        adjustment = {'reason':reason, 'error_type':type(error).__name__, 'attempt':revision_count,
                      'next_stage':next_stage, 'gap_reasons':replan_brief['gap_reasons']}
        history = {key:manifest.get(key) for key in ('plan_version','revision','strategy')}
        history.update(reason=reason, adjustments=[adjustment])
        return {'revision_count':revision_count, 'session':session, 'budget_state':budget_state,
                'iteration_control':{**control, 'action':next_stage, 'reason':reason,
                                     'revision_count':revision_count, 'replan_failure':adjustment},
                'plan_history':[*state.get('plan_history', []), history][-32:],
                'agent_trace':[_append_trace_event(state, EventType.AGENT_COMPLETE, 'replan',
                    '补充规划暂未获得响应，先分析已取得的正文，保留未补齐的缺口。' if read_gap else
                    '补充规划暂未获得响应，继续使用已取得的正文和分析撰写报告。未解决的问题仍需核验。',
                    {'kind':'plan_changed', 'adjustment':adjustment})]}
    dag = apply_source_policy(dag, state["user_query"], use_internal_docs=bool(state.get("use_internal_docs", False)))
    session, budget_state = _apply_llm_usage_to_state(state, "replan", _agent_model_usage(agent))
    dag = seed_organization_sources(dag, state.get("organization_research"))
    reason = 'public_read_shortfall:' if read_gap else 'revision_request:'
    dag, manifest = _compile_execution_plan(state, dag, agent, reason + agent.last_plan_reason)
    preserve_uncovered_questions(state.get('plan_manifest'), dag, manifest)

    prev_nodes = [
        {"node_id": n.node_id, "node_type": n.node_type, "query": n.query, "status": n.status.value}
        for n in (previous_dag.nodes if previous_dag else [])
        if n.node_type in TOOL_NODE_TYPES
    ]
    prev_queries = {item["query"] for item in prev_nodes}
    new_nodes = [
        {"node_id": n.node_id, "node_type": n.node_type, "query": n.query}
        for n in dag.nodes
        if n.node_type in TOOL_NODE_TYPES
    ]
    replan_diff = {
        "revision_count": revision_count,
        "previous_plan_version": previous_plan_version,
        "new_plan_version": manifest.get("plan_version"),
        "revision_focus": replan_brief.get("revision_focus"),
        "gap_reasons": replan_brief.get("gap_reasons", []),
        "previous_node_count": len(prev_nodes),
        "new_node_count": len(new_nodes),
        "added_nodes": [item for item in new_nodes if item["query"] not in prev_queries],
        "new_nodes": new_nodes,
    }

    from app.observability.trace import EventType, emit_event, publish_live_event
    emit_event(
        state, EventType.AGENT_START, "replan",
        f"Replanning (attempt {revision_count})"
    )
    change = (f"还差 {read_gap} 页，先补充检索，再合并分析正文。" if read_gap else
              f"已根据评审反馈重规划（第 {revision_count} 轮），新增 {len(replan_diff['added_nodes'])} 个取证步骤。")
    publish_live_event(state, {
        "agent": "replan",
        "event_type": "replan_diff",
        "content": change,
        "replan_diff": replan_diff,
        "plan_manifest": manifest,
    })

    return {
        "revision_count": revision_count,
        'retained_synthesis':retained,
        'plan_manifest': manifest,
        'plan_history': [*(state.get('plan_history') or []), {key: manifest[key] for key in ('plan_version','revision','reason','strategy','adjustments')}][-32:],
        'agent_trace': [_append_trace_event(state, EventType.AGENT_COMPLETE, 'replan',
            change, {'plan_manifest':manifest,'kind':'replan_diff','replan_diff':replan_diff})],
        "session": session,
        "dag": serialize_dag(dag),
        "completed_nodes": [],
        "current_executing_nodes": [],
        # Preserved across replans via merge_evidence_by_id reducer.
        "collected_evidence": [],
        "analysis": "",
        # Replace stale outcomes and approvals from the superseded plan round (WFL-07).
        "node_outcomes": replace_list([]),
        "pending_approvals": replace_list([]),
        "failure_memory": failure_memory,
        "budget_state": budget_state,
    }


async def report_node(state: ResearchState) -> dict:
    """
    Report Generator: 生成最终报告（主题 1）。

    主题 1: 自主工作流的输出阶段
    - 基于分析、证据、引用生成 Markdown 报告
    - 添加置信度和来源信息

    输入: analysis, collected_evidence, verification
    输出: final_report, status
    """
    from app.agents.report import ReportAgent, ReportContractError
    from app.db.report_delivery import report_binding
    from app.disclosure import ensure_report_disclosure,redact_text
    from app.source_lifecycle import current_synthesis_state
    retained_state=state
    audit_resume=bool((state.get('session') or {}).get('audit_resume_mode'))
    candidate_resume=not audit_resume and bool((state.get('session') or {}).get('report_candidate_resume'))
    state=await current_synthesis_state(state)
    if (audit_resume or candidate_resume) and state.get('collected_evidence')!=retained_state.get('collected_evidence'):
        from app.graph.state import Citation
        agent=ReportAgent()
        agent.request_budget=_stage_model_budget(retained_state,'report')
        agent.last_audit=(retained_state.get('review_status') or {}).get('final_report_audit')
        retained_state['evidence_access_gaps']=state.get('evidence_access_gaps',[])
        return _model_budget_pause(retained_state,agent,'report',TokenBudgetExceeded('report_sources_changed_before_audit'),
            report=retained_state.get('final_report'),
            citations=[Citation.model_validate(item) for item in retained_state.get('citations',[])])
    from app.organization_findings import findings_context
    from app.organization_report import build_report_summary
    from app.organization_corpus import build_corpus
    from app.organization_actions import build_action_view
    from app.organization_statistics import build_statistics, apply_statistics
    from app.graph.state import AgentEvent, deserialize_evidence
    from app.llm_client import StreamInterruptedError
    from app.observability.sse_manager import get_sse_manager
    from app.observability.trace import EventType

    evidence_list = [deserialize_evidence(e) for e in state.get("collected_evidence", [])]
    evidence_gate = build_evidence_gate(evidence_list)
    decision = state.get("guardrail_decision") or {}
    reject_if_no_evidence = bool(decision.get("reject_if_no_evidence", True))
    verification = state.get("verification")
    session_id = state.get("task_id")
    sse = get_sse_manager()

    start_event = _append_trace_event(state, EventType.AGENT_START, "report", "Generating final report")
    organization_result = state.get('organization_result')
    from app.organization_taxonomy import classify_publications
    org_config = state.get('organization_research') or {}
    if not (audit_resume or candidate_resume):
        if org_config.get('taxonomy'):
            organization_result = {**(organization_result or {}), 'classification': classify_publications(
                org_config['taxonomy'], organization_result or {}, state.get('collected_evidence', []), org_config['scope'])}
        corpus = build_corpus(state.get('organization_research'), organization_result,
            state.get('collected_evidence', []), state.get('tool_histories', []),workflow=state.get('analysis_workflow'))
        if corpus:
            organization_result = {**(organization_result or {}), 'corpus': corpus}
        if org_config:
            source_id=str(state['task_id'])+':'+str(state.get('session',{}).get('execution_id') or 'execution-not-recorded')
            statistics=build_statistics(org_config,organization_result,state.get('collected_evidence',[]),source_id=source_id)
            organization_result=apply_statistics(organization_result or {},statistics)
        if (organization_result or {}).get('trend_view'):
            trend = {**organization_result['trend_view']}
            trend['coverage_snapshot']={**trend['coverage_snapshot'],'corpus_counts':(corpus or {}).get('counts'),
                'taxonomy_version':(org_config.get('taxonomy') or {}).get('version')}
            organization_result={**organization_result,'trend_view':trend}
        if org_config and 'actions' in org_config.get('modules',[]):
            organization_result={**(organization_result or {}),'actions':build_action_view(org_config,organization_result,
                state.get('collected_evidence',[]),(organization_result or {}).get('action_proposals'),state=state)}

    if not evidence_gate.allowed and reject_if_no_evidence:
        message = build_answer_gate_message(evidence_gate)
        record_guardrail_event(
            state,
            agent="report",
            event_type="answer_gate",
            content=message,
            metadata=evidence_gate.model_dump(),
        )
        trace = [start_event, AgentEvent(
            agent="report",
            event_type="agent_complete",
            content=message,
        ).model_dump()]
        session = dict(state.get("session", {}))
        session["status"] = TaskStatus.PAUSED.value
        session["completed_at"] = None
        from app.organization_purpose import analysis_snapshot, assemble_module_report
        empty_report = '# 研究报告\n\n现有资料不足以形成研究结论。\n'
        if analysis_snapshot(state.get('organization_research')):
            empty_report, delivery = assemble_module_report('', state['organization_research'], 0,
                statistics=(organization_result or {}).get('statistics'))
            organization_result = {**(organization_result or {}), 'module_report': delivery}
            summary = build_report_summary(state['organization_research'], organization_result, state.get('collected_evidence', []))
            organization_result['report_summary'] = summary
        return {
            "final_report": empty_report,
            'evidence_access_gaps':state.get('evidence_access_gaps',[]),
            "organization_result": organization_result,
            "citations": [],
            "status": TaskStatus.PAUSED.value,
            "runtime_status": RuntimeStatus.REPORT_PAUSED.value,
            "session": session,
            "review_status": {
                "blocked": True,
                "reason": "insufficient_evidence_for_report",
                **evidence_gate.model_dump(),
            },
            "agent_trace": trace,
        }

    agent = ReportAgent()
    agent.request_budget = _stage_model_budget(state,'report')
    agent.model_routing=state.get('model_routing')
    agent.crawl_telemetry=state.get('crawl_telemetry') or (organization_result or {}).get('crawl_telemetry')

    loop=asyncio.get_running_loop()

    async def save_report_upgrade(decision):
        from app.governance.runtime import RuntimePersistence
        current=await current_synthesis_state(state)
        if current.get('collected_evidence')!=state.get('collected_evidence'):
            state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
            raise TokenBudgetExceeded('model_upgrade_sources_changed')
        session,budget=_apply_llm_usage_to_state(state,'report',_agent_model_usage(agent))
        record={**(organization_result or {})}
        if agent.last_module_report is not None:record['module_report']=agent.last_module_report
        if agent.last_audit is not None:record['audit_before_upgrade']=agent.last_audit
        sequence=await RuntimePersistence().persist_model_checkpoint(str(session_id),{
            **state,'organization_result':record,'session':session,'budget_state':budget,
            'agent_trace':[*state.get('agent_trace',[]),*agent.recovery_events]},include_analysis=False)
        if sequence is None:raise TokenBudgetExceeded('model_upgrade_checkpoint_unavailable')
        state['session']['checkpoint_seq']=sequence
        await sse.publish(session_id,EventType.STATE_UPDATE.value,{'model_upgrade':decision,'status':'running'})

    def on_report_upgrade(decision):
        future=asyncio.run_coroutine_threadsafe(save_report_upgrade(decision),loop)
        try:future.result(timeout=30)
        except TokenBudgetExceeded:raise
        except Exception as error:
            future.cancel()
            raise TokenBudgetExceeded('model_upgrade_checkpoint_unavailable') from error
    agent.on_capability_upgrade=on_report_upgrade

    surface_view: dict[str, Any] = {}
    media: dict[str, Any] = {'pages': []}

    async def save_report_candidate(candidate):
        nonlocal organization_result
        from app.governance.runtime import RuntimePersistence
        current=await current_synthesis_state(state)
        if current.get('collected_evidence')!=state.get('collected_evidence'):
            raise RuntimeError('report_candidate_sources_changed')
        session,budget=_apply_llm_usage_to_state(state,'report',_agent_model_usage(agent))
        if candidate.get('stage')=='fact_audit_checkpoint':
            from app.query_understanding import identity
            from app.claim_verification import AUDIT_PROGRESS_POLICY
            from app.organization_purpose import REPORT_MATERIAL_POLICY
            progress=candidate.get('fact_audit_progress') or {}
            drafts=[agent.last_module_report or {},
                ((organization_result or {}).get('report_candidate_draft') or {}).get('module_report') or {}]
            reports=set()
            for draft in drafts:
                structure=draft.get('reading_structure') or {}
                main,appendix=structure.get('main_markdown'),structure.get('appendix_markdown')
                if isinstance(main,str) and isinstance(appendix,str):
                    reports.add(identity(main+('\n\n'+appendix if appendix else '')))
            if ((state.get('organization_research') or {}).get('report_material_policy')!=REPORT_MATERIAL_POLICY
                    or progress.get('policy')!=AUDIT_PROGRESS_POLICY or progress.get('report_content_id') not in reports
                    or not isinstance(progress.get('responses'),dict) or not isinstance(progress.get('scope_selections'),dict)):
                raise RuntimeError('fact_audit_checkpoint_report_changed')
            record={**(organization_result or {}),'fact_audit_progress':progress}
        elif candidate.get('stage')=='surface_review_checkpoint':
            from app.claim_verification import AUDIT_PROGRESS_POLICY
            from app.organization_purpose import REPORT_MATERIAL_POLICY
            from app.report_surface_review import POLICY as SURFACE_POLICY,surface_binding
            surface=candidate.get('surface_review') or {}
            progress=surface.get('fact_audit_progress') or {}
            if ((state.get('organization_research') or {}).get('report_material_policy')!=REPORT_MATERIAL_POLICY
                    or surface.get('policy')!=SURFACE_POLICY or surface.get('passed') is not False
                    or surface.get('status')!='incomplete'
                    or surface.get('binding')!=surface_binding(surface_view.get('charts') or [],media,surface_view.get('visual_requirements'))
                    or progress.get('policy')!=AUDIT_PROGRESS_POLICY
                    or not isinstance(progress.get('report_content_id'),str) or not progress['report_content_id']
                    or not isinstance(progress.get('responses'),dict) or not isinstance(progress.get('scope_selections'),dict)):
                raise RuntimeError('surface_review_checkpoint_binding_changed')
            record={**(organization_result or {}),'surface_review':surface}
        elif candidate.get('stage')=='reader_quality_checkpoint':
            from app.query_understanding import identity
            quality=candidate.get('reader_quality') or {}
            if quality.get('report_content_id')!=identity((agent.last_module_report or {}).get('reading_structure')):
                raise RuntimeError('reader_quality_checkpoint_report_changed')
            record={**(organization_result or {}),'reader_quality':quality}
        else:
            from app.db.report_delivery import candidate_input_binding
            candidate={**candidate,'binding':report_binding(state),'execution_id':session.get('execution_id'),
                'input_binding':candidate_input_binding({**state,'organization_result':organization_result})}
            record={**(organization_result or {}),'report_candidate':candidate}
        if candidate.get('stage')=='structural_revision_sections':
            record['report_editor_sections']={**candidate,
                'responses':((organization_result or {}).get('report_editor_sections') or {}).get('responses') or {}}
        if candidate.get('revision_request'):
            from app.query_understanding import identity
            request=candidate['revision_request']
            originals=[agent.last_module_report or {},
                ((organization_result or {}).get('report_candidate_draft') or {}).get('module_report') or {}]
            if (request.get('policy')!='adrs-reader-edit-response-v1'
                    or not isinstance(request.get('binding'),str) or not request['binding']
                    or request.get('content_unit_id')!='reader-revision:'+request['binding']
                    or request.get('original_report_id') not in {
                        identity(draft['raw_model_response']) for draft in originals if draft.get('raw_model_response')}):
                raise RuntimeError('reader_revision_checkpoint_report_changed')
            editor=record.get('report_editor_sections') or {}
            # Keep paid responses alongside the existing validated sections,
            # rather than stranding them when another editor step saves output.
            record['report_editor_sections']={**editor,'responses':{
                **(editor.get('responses') or {}),request['binding']:{
                    'raw_model_response':candidate.get('raw_model_response'),
                    'revision_request':request,'model':candidate.get('model')}}}
        if str(candidate.get('stage','')).startswith('writing_section:'):
            section_id=candidate['stage'].removeprefix('writing_section:')
            record['report_section_drafts']={**record.get('report_section_drafts',{}),section_id:candidate}
        if candidate.get('module_report') and not candidate['module_report'].get('issues'):
            record['report_candidate_draft']=candidate
        sequence=await RuntimePersistence().persist_model_checkpoint(str(session_id),{
            **state,'organization_result':record,'session':session,'budget_state':budget},include_analysis=False)
        if sequence is None:raise RuntimeError('report_candidate_checkpoint_unavailable')
        # Keep the same retained candidate in subsequent checkpoints and errors.
        organization_result=record
        state['organization_result']=record
        state['session']['checkpoint_seq']=sequence

    def on_report_candidate(candidate):
        future=asyncio.run_coroutine_threadsafe(save_report_candidate(candidate),loop)
        try:future.result(timeout=30)
        except Exception as error:
            future.cancel()
            raise RuntimeError('report_candidate_checkpoint_unavailable') from error
    agent.on_candidate=on_report_candidate

    if organization_result:
        from app.organization_deep_dive import reconcile_retained_technical
        organization_result['technical_reading']=reconcile_retained_technical(
            state.get('organization_research') or {},organization_result,
            [item.model_dump(mode='json') for item in evidence_list],state.get('analysis_workflow'))
        state['organization_result']=organization_result
    report_budget = _build_budget_state(state)
    remaining_report_tokens = None if report_budget.get('unlimited') else max(0, int(report_budget.get("max_total_tokens") or 0)
                                  - int(report_budget.get("used_total_tokens") or 0))
    remaining_report_seconds = None if report_budget.get('unlimited') else max(0, float(report_budget.get("max_wall_clock_seconds") or 0)
                                   - float(report_budget.get("elapsed_wall_clock_seconds") or 0))
    try:
        candidate=None;section_candidates={}
        if candidate_resume:
            from app.db.report_delivery import retained_report_candidate,retained_report_sections
            candidate=retained_report_candidate(state)
            section_candidates=retained_report_sections(state)
            if candidate is None and not section_candidates:raise TokenBudgetExceeded('report_candidate_binding_changed')
        quality_source = (state.get('session') or {}).get('quality_revision_source')
        if quality_source:
            from app.query_understanding import identity
            if (not candidate_resume or not section_candidates or quality_source != identity(state.get('final_report'))
                    or (state.get('review_status') or {}).get('report_binding') != report_binding(state)):
                raise TokenBudgetExceeded('report_candidate_binding_changed')
            agent.quality_revision = True
            agent.owner_clarification = state['session'].get('quality_revision_reply')
        if audit_resume or quality_source:
            report,citations=await asyncio.to_thread(agent.resume_audit,
                user_query=_synthesis_question(state),evidence_list=evidence_list,
                saved_report=state.get('final_report'),saved_citations=state.get('citations',[]),
                saved_audit=(state.get('review_status') or {}).get('final_report_audit') or {},
                module_report=(organization_result or {}).get('module_report') or {},
                organization_research=state.get('organization_research') or {},
                organization_statistics=(organization_result or {}).get('statistics'),
                technical_reading=(organization_result or {}).get('technical_reading'),
                analysis_workflow=state.get('analysis_workflow'),
                report_context=(organization_result or {}).get('report_context'),
                writing_plan=(organization_result or {}).get('writing_plan'),
                reader_revision=bool((state.get('session') or {}).get('reader_revision_mode')),
                reader_progress_resume=bool((state.get('session') or {}).get('reader_progress_resume_mode')),
                audit_unit_frontier=(state.get('session') or {}).get('audit_unit_frontier')
                    if (state.get('session') or {}).get('audit_unit_resume_mode') else None,
                supported_finalization=bool((state.get('session') or {}).get('supported_finalization_mode')),
                proposal_reassessment=bool((state.get('session') or {}).get('proposal_review_mode')),
                pending_excerpt_window=450 if (state.get('session') or {}).get('audit_pending_compaction') else None,
                organization_findings=organization_result,
                retained_requests=(state.get('budget_state') or {}).get('model_requests') or [])
        else:
            _report_loop = asyncio.get_running_loop()
            _draft_buf: list[str] = []
            _draft_chars = 0
            _draft_last_flush = [time.monotonic()]
            _draft_lock = threading.Lock()

            def _emit_draft_chunk(delta: str) -> None:
                nonlocal _draft_chars
                if not session_id or not delta:
                    return
                flush_text = ""
                now = time.monotonic()
                with _draft_lock:
                    _draft_buf.append(delta)
                    _draft_chars += len(delta)
                    if _draft_chars >= 200 or (now - _draft_last_flush[0]) >= 0.12:
                        flush_text = "".join(_draft_buf)
                        _draft_buf.clear()
                        _draft_chars = 0
                        _draft_last_flush[0] = now
                if flush_text:
                    try:
                        _report_loop.call_soon_threadsafe(
                            asyncio.create_task,
                            sse.publish(
                                session_id,
                                "report_draft_chunk",
                                {"agent": "report", "chunk": flush_text, "is_partial": True, "reviewed": False},
                                persist=False,
                            ),
                        )
                    except Exception:
                        pass

            report, citations = await asyncio.to_thread(agent.generate_stream,
                user_query=_synthesis_question(state),
                analysis=state["analysis"] + findings_context(organization_result),
                research_judgments=(organization_result or {}).get('research_judgments'),
                organization_findings=organization_result,
                retained_draft=candidate['raw_model_response'] if candidate else (
                    ((organization_result or {}).get('module_report') or {}).get('raw_model_response')
                    if (state.get('session') or {}).get('report_contract_resume') else None),
                retained_model=candidate['model'] if candidate else None,
                retained_sections=section_candidates,
                retained_record=candidate['module_report'] if candidate else None,
                retained_requests=(state.get('budget_state') or {}).get('model_requests') or [],
                evidence_list=evidence_list,
                reflection=verification,
                output_length=state.get("output_length") or state.get("session", {}).get("output_length"),
                skill_prompt=_skill_prompt(state, 'report') or None,
                report_hints=_agent_skill_hints(state, "report"),
                # Stream unreviewed draft tokens ephemerally (persist=False); reviewed REPORT_CHUNK publishes after audit.
                on_chunk=_emit_draft_chunk if session_id else None,on_citation=None,
                verification_token_budget=remaining_report_tokens,
                verification_timeout_seconds=remaining_report_seconds,
                organization_research=state.get("organization_research"),
                organization_statistics=(organization_result or {}).get('statistics'),
                technical_reading=(organization_result or {}).get('technical_reading'),
                analysis_workflow=state.get('analysis_workflow'),
                query_understanding=state.get('query_understanding'))
            if session_id:
                with _draft_lock:
                    tail_text = "".join(_draft_buf)
                    _draft_buf.clear()
                    _draft_chars = 0
                if tail_text:
                    await sse.publish(
                        session_id,
                        "report_draft_chunk",
                        {"agent": "report", "chunk": tail_text, "is_partial": True, "reviewed": False},
                        persist=False,
                    )
    except TokenBudgetExceeded as error:
        return _model_budget_pause(state,agent,'report',error,
            report=agent.last_draft,citations=agent.last_citations)
    except ReportContractError as error:
        session, budget_state = _apply_llm_usage_to_state(state, 'report', _agent_model_usage(agent))
        session['status'] = TaskStatus.FAILED.value
        from app.long_report import POLICY as LONG_POLICY
        long_failure = (agent.last_context_manifest or {}).get('version') == LONG_POLICY
        detail = {}
        message = '报告结构未通过校验。原始输出与用量已保留，可在剩余额度内修订。'
        if long_failure:
            cause = agent.last_context_manifest.get('editor_error') or str(error)
            detail = {'reason':'report_contract_invalid','recovery_reason':cause}
            message = {
                'counterevidence_missing_from_report':'整稿修订后仍缺少反例。已保留通过核对的来源批次。',
                'long_report_unbound_note':'本批引文与原文不符。只保留此前已核对的批次。',
                'long_report_no_relevant_material':'选段中没有相关材料，需要补充来源。'
            }.get(cause,'长报告未通过校验。已保存完成的阅读批次，可在原额度内继续。')
        return {'status': TaskStatus.FAILED.value, 'runtime_status': RuntimeStatus.RETRYABLE_FAILED.value,
            'session': session, 'budget_state': budget_state,
            'organization_result': {**(organization_result or {}), 'module_report': agent.last_module_report,
                'report_context': agent.last_context_manifest,'writing_plan':agent.last_writing_plan},
            'review_status': {'blocked': True, 'retryable': detail.get('recovery_reason')!='long_report_no_relevant_material',
                'last_error_category': 'report_contract_invalid', **detail,
                'output_stage':'report','report_binding':report_binding(state),
                'report_payload_kind':'partial_response',
                'partial_model_response': redact_text(agent.last_partial_response)},
            'agent_trace': [{'agent': 'report', 'event_type': 'agent_error',
                'content': message}]}
    except StreamInterruptedError:
        session,budget_state = _apply_llm_usage_to_state(state,'report',_agent_model_usage(agent))
        session["status"] = TaskStatus.FAILED.value
        return {
            "status": TaskStatus.FAILED.value,
            "runtime_status": RuntimeStatus.RETRYABLE_FAILED.value,
            "session": session,
            'budget_state':budget_state,
            'organization_result':{**(organization_result or {}),'module_report':agent.last_module_report,
                'report_context':agent.last_context_manifest,'writing_plan':agent.last_writing_plan},
            "review_status": {
                "blocked": False,
                "last_error_category": "llm_stream_interrupted",
                'output_stage':'report','report_binding':report_binding(state),
                'report_payload_kind':'partial_response',
                'partial_model_response':redact_text(agent.last_partial_response),
                "retryable": True,
            },
            "errors": ["llm_stream_interrupted_after_output"],
            "agent_trace": [start_event, AgentEvent(
                agent="report",
                event_type="agent_error",
                content="报告服务响应中断。已保留用量和完成的阶段，可在原额度内继续。",
            ).model_dump()],
        }
    if agent.last_module_report is not None:
        organization_result = {**(organization_result or {}), 'module_report': agent.last_module_report}
    if agent.last_context_manifest:
        organization_result = {**(organization_result or {}), 'report_context': agent.last_context_manifest}
    if agent.last_writing_plan:
        organization_result={**(organization_result or {}),'writing_plan':agent.last_writing_plan}
    report_summary = build_report_summary(state.get('organization_research'), organization_result,
                                         state.get('collected_evidence', []))
    if report_summary:
        organization_result = {**(organization_result or {}), 'report_summary': report_summary}
    # Statistics, provenance, configuration and audit belong to the saved
    # research record. The reader's report ends with its research and sources.
    if (agent.last_audit or {}).get('budget_incomplete') or (agent.last_audit or {}).get('audit_incomplete'):
        audit_reason='final_audit_budget_exhausted' if (agent.last_audit or {}).get('budget_incomplete') else 'final_audit_incomplete'
        paused = _model_budget_pause(state,agent,'report',TokenBudgetExceeded(audit_reason),
            report=report,citations=citations)
        paused['organization_result'] = organization_result
        return paused
    if not agent.last_audit or (agent.last_audit or {}).get('needs_review',True):
        paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('final_report_needs_revision'),
            report=report,citations=citations)
        paused['organization_result']=organization_result
        return paused
    if org_config.get('reader_quality_policy'):
        from app.report_quality import (review_reader_quality, reader_quality_satisfied,
            READER_REPAIR_PROGRESS_POLICY, reader_repair_decision, carry_reader_repair_history)
        from app.query_understanding import identity
        from app.organization_deep_dive import task_reading_progress
        reader_progress=task_reading_progress(state.get('analysis_workflow'),configuration=org_config,
            evidence=[row.model_dump(mode='json') for row in evidence_list],tool_histories=state.get('tool_histories') or [])
        adaptive_reader = org_config.get('reader_repair_progress_policy') == READER_REPAIR_PROGRESS_POLICY
        editorial_round = 0
        while True:
            # The root checkpoint can contain a newer paid response than the
            # fact-audit snapshot restored by resume_audit. Revalidate that raw
            # candidate instead of hiding it behind the older reader record.
            root_reader=(organization_result or {}).get('reader_quality')
            audit_reader=(agent.last_audit or {}).get('reader_quality')
            retained_reader=audit_reader or root_reader
            if org_config.get('reader_material_policy'):
                current_report_id=identity((agent.last_module_report or {}).get('reading_structure'))
                retained_reader=next((row for row in (root_reader,audit_reader)
                    if row and row.get('report_content_id')==current_report_id),root_reader or audit_reader)
            try:
                quality=await asyncio.to_thread(review_reader_quality,
                    question=_synthesis_question(state),configuration=org_config,
                    record=agent.last_module_report or {},findings={**(organization_result or {}),
                        'claim_review_scope':(agent.last_audit or {}).get('review_scope'),
                        'reader_quality':retained_reader},
                    client=agent.client,model=agent.model,budget=agent.request_budget,
                    evidence=state.get('collected_evidence') or [],
                    retained_requests=(state.get('budget_state') or {}).get('model_requests') or [],
                    retained_reviews=(root_reader,audit_reader),
                    on_progress=agent.retain_reader_quality,reading_progress=reader_progress)
            except TokenBudgetExceeded as error:
                quality={'policy':org_config['reader_quality_policy'],'status':'incomplete','passed':False,'reason':error.reason}
            finally:
                agent.last_usage=agent.request_budget.usage()
            organization_result={**(organization_result or {}),'reader_quality':quality}
            agent.last_audit={**agent.last_audit,'reader_quality':quality}
            module=agent.last_module_report or {}
            if quality.get('declared_dispositions'):
                corpus={**(organization_result.get('corpus') or {}),'declared_dispositions':quality['declared_dispositions']}
                organization_result['corpus']=corpus
                if organization_result.get('report_summary'):
                    organization_result['report_summary']={**organization_result['report_summary'],'corpus':corpus}
            if adaptive_reader:
                try:
                    continuation = reader_repair_decision(module, quality,
                        material_progress_policy=org_config.get('reader_material_progress_policy'))
                    quality['continuation'] = continuation
                    if continuation['action'] in {'edit', 'resume'}:
                        control = getattr(agent.request_budget, 'execution_control', None)
                        if control is None:
                            raise TokenBudgetExceeded('reader_revision_root_control_unavailable')
                        await asyncio.to_thread(control.check)
                    await asyncio.to_thread(agent.retain_candidate,module['raw_model_response'],
                        content=report,record=module,stage='reader_revision_progress')
                except TokenBudgetExceeded as error:
                    paused=_model_budget_pause(state,agent,'report',error,report=report,citations=citations)
                    paused['organization_result']={**(organization_result or {}),'module_report':module}
                    return paused
                if continuation['action'] not in {'edit', 'resume'}:break
            elif (quality['status']!='needs_revision' or editorial_round
                    or module.get('reader_revision') or module.get('structural_revision_attempted')):break
            # Save the actual pre-edit report and the consumed editorial attempt
            # before dispatch, so interruption cannot reset the bounded edit.
            module['structural_revision_attempted']=True
            try:
                await asyncio.to_thread(agent.retain_candidate,module['raw_model_response'],
                    content=report,record=module,stage='before_structural_revision')
                report,citations=await asyncio.to_thread(agent.resume_audit,
                    user_query=_synthesis_question(state),evidence_list=evidence_list,
                    saved_report=report,saved_citations=[item.model_dump() for item in citations],
                    saved_audit=agent.last_audit,module_report=module,organization_research=org_config,
                    organization_statistics=(organization_result or {}).get('statistics'),
                    technical_reading=(organization_result or {}).get('technical_reading'),
                    analysis_workflow=state.get('analysis_workflow'),report_context=agent.last_context_manifest,
                    writing_plan=agent.last_writing_plan,reader_revision=True,organization_findings=organization_result,
                    retained_requests=(state.get('budget_state') or {}).get('model_requests') or [])
                if adaptive_reader:
                    carry_reader_repair_history(module, agent.last_module_report, org_config)
            except TokenBudgetExceeded as error:
                paused=_model_budget_pause(state,agent,'report',error,
                    report=agent.last_draft,citations=agent.last_citations)
                paused['organization_result']={**(organization_result or {}),'module_report':agent.last_module_report}
                return paused
            organization_result={**(organization_result or {}),'module_report':agent.last_module_report}
            editorial_round += 1
            if (agent.last_audit or {}).get('needs_review',True):
                paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded(
                    'final_audit_incomplete' if agent.last_audit.get('audit_incomplete') else 'final_report_needs_revision'),
                    report=report,citations=citations)
                paused['organization_result']=organization_result
                return paused
        if not quality['passed'] or not reader_quality_satisfied(agent.last_module_report,agent.last_audit):
            paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded(
                'reader_quality_needs_revision' if quality['status']=='needs_revision' else 'reader_quality_incomplete'),
                report=report,citations=citations)
            paused['organization_result']=organization_result
            return paused
    if org_config.get('reader_quality_policy'):
        report_summary=build_report_summary(org_config,organization_result,state.get('collected_evidence',[]))
        if report_summary:organization_result={**(organization_result or {}),'report_summary':report_summary}
    try:
        ensure_report_disclosure(report)
    except TokenBudgetExceeded as error:
        paused=_model_budget_pause(state,agent,'report',error,report=report,citations=citations)
        paused['organization_result']=organization_result
        return paused
    # A2AB-06/18. The agent repairs drafts before its final semantic review.
    # No transformations are permitted between this binding and delivery.
    from app.claim_verification import reconcile_report_with_tool_receipts, verify_numeric_claims_deterministic
    from app.research_delivery import report_digest
    numeric_audit = verify_numeric_claims_deterministic(report, evidence_list)
    receipt_reconciliation = reconcile_report_with_tool_receipts(
        report, evidence_list, state.get("accepted_tool_operations"))
    surgical_repair_summary = agent.last_audit.get("surgical_repairs") or {"repaired_count": 0, "actions": []}
    digest = report_digest(report)
    agent.last_audit.update(numeric_audit=numeric_audit,
                            tool_receipt_reconciliation=receipt_reconciliation,
                            receipt_reconciliation=receipt_reconciliation)
    if (agent.last_audit.get("report_sha256") != digest or receipt_reconciliation["unreceipted_citations"]
            or numeric_audit["mismatch_count"]):
        agent.last_audit["needs_review"] = True
        paused = _model_budget_pause(state, agent, "report", TokenBudgetExceeded("final_report_needs_revision"),
                                     report=report, citations=citations)
        paused["organization_result"] = organization_result
        paused["review_status"].update(tool_receipt_reconciliation=receipt_reconciliation,
                                       numeric_audit=numeric_audit, audit_status="reconciliation_failed")
        return paused
    delivery_snapshot=((state.get('query_understanding') or {}).get('delivery') or {})
    drawing_mode=delivery_snapshot.get('drawing_mode','builtin')
    layout_view=None
    if delivery_snapshot.get('layout') is not None:
        from app.research_delivery import build_delivery_view
        current=await current_synthesis_state(state)
        if current.get('collected_evidence')!=state.get('collected_evidence'):
            state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
            return _model_budget_pause(state,agent,'report',TokenBudgetExceeded('report_sources_changed_before_publication'),report=report,citations=citations)
        layout_view=build_delivery_view(task_id=str(state['task_id']),execution_id=state.get('session',{}).get('execution_id'),
            query=state['user_query'],report=report,citations=[item.model_dump() for item in citations],
            understanding=state.get('query_understanding'),organization_result=organization_result,audit=agent.last_audit)
        binding=layout_view['layout_binding']
        organization_result={**(organization_result or {}),'layout_binding_status':{
            'schema_version':binding['schema_version'],'status':binding['status'],'missing':binding['missing']}}
        if binding['required_missing']:
            paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('layout_required_data_missing'),report=report,citations=citations)
            paused['organization_result']=organization_result
            paused['review_status']['layout_missing']=binding['required_missing']
            from app.research_diagnostics import diagnose_stop
            paused['review_status']['pause_diagnosis']=diagnose_stop({**state,**paused})
            paused['agent_trace'][-1]['content']=paused['review_status']['pause_diagnosis']['summary']
            return paused
    rendering_trace=[]
    layout_without_figures=layout_view is not None and not any(page.get('charts') for page in layout_view['pages'])
    if drawing_mode!='builtin' and not layout_without_figures:
        from app.research_delivery import build_delivery_view
        from app.research_figures import execute_drawing
        # The next model phase must not receive newly revoked private data.
        current=await current_synthesis_state(state)
        if current.get('collected_evidence')!=state.get('collected_evidence'):
            state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
            return _model_budget_pause(state,agent,'report',TokenBudgetExceeded('drawing_sources_changed'),report=report,citations=citations)
        view=layout_view or build_delivery_view(task_id=str(state['task_id']),execution_id=state.get('session',{}).get('execution_id'),
            query=state['user_query'],report=report,citations=[item.model_dump() for item in citations],
            understanding=state.get('query_understanding'),organization_result=organization_result,audit=agent.last_audit)
        policy=((state.get('query_understanding') or {}).get('delivery') or {}).get('drawing_policy') or {}
        from app.llm_budget import budgeted_client
        drawing_client,drawing_model=budgeted_client(agent.client,agent.request_budget,'render'),agent.model
        if state.get('model_routing'):
            from app.model_routing import routed_binding,data_bound_snapshot
            from app.llm_budget import budgeted_client
            try:
                raw,drawing_model,_=routed_binding('render',data_bound_snapshot(state['model_routing'],agent.request_budget.data_governance))
                drawing_client=budgeted_client(raw,agent.request_budget,'render')
            except TokenBudgetExceeded as error:
                paused=_model_budget_pause(state,agent,'report',error,report=report,citations=citations)
                paused['organization_result']=organization_result
                return paused
        from app.planning_control import retained_evidence_version
        drawing=await asyncio.to_thread(execute_drawing,view,policy,client=drawing_client,model=drawing_model,budget=agent.request_budget,
            previous=(organization_result or {}).get('chart_rendering'),
            cache_context={'owner_id':state.get('session',{}).get('owner_id'),'evidence_version':retained_evidence_version(state)})
        organization_result={**(organization_result or {}),'chart_rendering':drawing}
        if drawing['status']!='rendered':
            paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('drawing_skill_incomplete'),report=report,citations=citations)
            paused['organization_result']=organization_result
            paused['review_status']['drawing_reason']=drawing.get('reason')
            return paused
        rendering_trace.append(_append_trace_event(state,EventType.AGENT_COMPLETE,'report',
            f"{'复用有效图表' if drawing.get('cache_status')=='hit' else '绘图Skill已生成'}{len(drawing['assets'])}组SVG/PNG/PDF；图像人工复核尚未进行。"))
    if delivery_snapshot.get('source_media_policy')=='adrs-source-media-v2':
        from app.source_media import prepare_source_media
        media=await prepare_source_media(state,organization_result,deadline=agent.request_budget.deadline,
            report=report,citations=citations)
        organization_result={**(organization_result or {}),'source_media':media}
        if media['status']=='blocked':
            paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('source_media_incomplete'),report=report,citations=citations)
            paused['organization_result']=organization_result
            paused['review_status']['source_media_reason']=media.get('reason')
            return paused
        if media['pages']:
            figures=sum(len(page.get('figures') or []) for page in media['pages'])
            rendering_trace.append(_append_trace_event(state,EventType.AGENT_COMPLETE,'report',
                f"已保留{figures}组论文图块及对应原PDF。" if figures else f"已保留{len(media['pages'])}页原文图示及对应PDF。"))
    if org_config.get('surface_review_policy')=='adrs-report-surfaces-v1':
        if (state.get('session') or {}).get('source_page_context_finalization'):
            organization_result={**(organization_result or {}),'delivery_target':'main_and_appendix_pdf'}
        from app.research_delivery import build_delivery_view
        from app.report_surface_review import (review_surfaces, repair_table_cells, surface_binding,
            surface_repair_decision, merge_surface_corrections, restore_surface_pages, SURFACE_REPAIR_PROGRESS_POLICY)
        from app.research_context import reading_source_spans
        media=(organization_result or {}).get('source_media') or {'pages':[]}
        adaptive_surface=org_config.get('surface_repair_progress_policy')==SURFACE_REPAIR_PROGRESS_POLICY
        if media.get('pages'):
            from app.source_media_explanations import explain_source_pages
            try:
                media=await asyncio.to_thread(explain_source_pages,media,agent.last_module_report or {},evidence_list,
                    question=_synthesis_question(state),client=agent.client,model=agent.model,
                    budget=agent.request_budget,on_candidate=agent.retain_candidate,
                    retained=(organization_result or {}).get('report_candidate'),report_audit=agent.last_audit,
                    reuse_report_context=bool((state.get('session') or {}).get('source_page_context_finalization')))
            except TokenBudgetExceeded as error:
                paused=_model_budget_pause(state,agent,'report',error,report=report,citations=citations)
                paused['organization_result']=organization_result
                return paused
            if adaptive_surface:
                restore_surface_pages(media,(organization_result or {}).get('surface_corrections') or {})
            organization_result={**(organization_result or {}),'source_media':media}
        surface_view=build_delivery_view(task_id=str(state['task_id']),execution_id=state.get('session',{}).get('execution_id'),
            query=state['user_query'],report=report,citations=[item.model_dump() for item in citations],
            understanding=state.get('query_understanding'),organization_result=organization_result,
            audit=agent.last_audit,source_media=media)
        from app.organization_purpose import REPORT_MATERIAL_POLICY
        def retain_surface_progress(value):
            agent.on_candidate({'stage':'surface_review_checkpoint','surface_review':value})
        surface_progress=retain_surface_progress if org_config.get('report_material_policy')==REPORT_MATERIAL_POLICY else None
        reviewed_surface_report_id=None
        surface_relation_options={}
        if adaptive_surface:
            from app.planning_control import retained_evidence_version
            from app.query_understanding import identity
            surface_rounds=(organization_result or {}).get('surface_repair_rounds') or []
            root_control=getattr(agent.request_budget,'execution_control',None)
            root_scope=getattr(root_control,'binding',{}) or {}
            if root_control is not None and getattr(agent.request_budget,'resource_scheduler',None) is not None:
                reviewed_surface_report_id=identity(agent.last_module_report['raw_model_response'])
            surface_context=identity({'root':{key:root_scope.get(key) for key in ('owner_id','session_id')},
                'source_version':retained_evidence_version(state),'report':(agent.last_module_report or {}).get('raw_model_response'),
                'scope':(agent.last_audit or {}).get('review_scope'),'model':agent.model,
                'route':getattr(agent.client,'route_info',None),'governance':getattr(agent.request_budget,'data_governance',None)})
            from app.report_surface_review import SURFACE_REPAIR_RELATION_POLICY
            if org_config.get('surface_repair_relation_policy')==SURFACE_REPAIR_RELATION_POLICY:
                from app.report_material_packets import POLICY as SOURCE_POLICY, source_dependency
                question=_synthesis_question(state)
                surface_context=identity({'context':surface_context,'question':question,'citation_sources':[
                    source_dependency(item.model_dump(mode='json'),SOURCE_POLICY) for item in evidence_list]})
                surface_relation_options={'relation_policy':org_config['surface_repair_relation_policy'],
                    'repair_context':surface_context,'question':question}
        try:
            surfaces=await asyncio.to_thread(review_surfaces,surface_view,media,evidence_list,
                statistics=(organization_result or {}).get('statistics'),client=agent.client,model=agent.model,
                budget=agent.request_budget,source_spans=reading_source_spans(
                    (organization_result or {}).get('technical_reading'),evidence_list,state.get('analysis_workflow')),
                previous=(organization_result or {}).get('surface_review'),
                review_scope=(agent.last_audit or {}).get('review_scope'),report_audit=agent.last_audit,
                findings=organization_result,on_progress=surface_progress,track_locations=adaptive_surface,
                reviewed_report_id=reviewed_surface_report_id,source_window_policy=org_config.get('surface_source_window_policy'),
                **surface_relation_options)
        except TokenBudgetExceeded as error:
            surfaces={**((organization_result or {}).get('surface_review') or {}),
                'policy':'adrs-report-surfaces-v1','passed':False,'status':'incomplete','reason':error.reason}
        finally:agent.last_usage=agent.request_budget.usage()
        while True:
            resume_surface_repair=surfaces.get('binding')==(organization_result or {}).get('surface_repair_binding')
            if adaptive_surface:
                decision=surface_repair_decision(surface_view,media,surfaces,surface_rounds,surface_context)
                surfaces['continuation']=decision
                organization_result={**(organization_result or {}),'surface_repair_rounds':surface_rounds}
                if decision['action'] not in {'edit','resume'}:
                    if decision['action']=='stop' and surfaces['passed']:
                        surfaces.update(passed=False,status='needs_revision')
                    break
                # An interruption before a dispatch intent may start its original request.
                # The protected edit helper consumes any paid reply and refuses unknown dispatch.
                resume_surface_repair=False
            elif (surfaces['passed'] or surfaces.get('status')=='incomplete' or not surfaces.get('claim_audit')
                    or resume_surface_repair and surface_progress is None):
                break
            organization_result={**(organization_result or {}),'surface_repair_attempted':True,
                'surface_repair_binding':surfaces.get('binding'),'surface_review':surfaces}
            try:
                if adaptive_surface:
                    if root_control is None or surface_progress is None:
                        raise TokenBudgetExceeded('surface_revision_root_control_unavailable')
                    await asyncio.to_thread(root_control.check)
                await asyncio.to_thread(agent.retain_candidate,agent.last_module_report['raw_model_response'],
                    content=report,record=agent.last_module_report,stage='before_table_cell_revision')
                corrections=await asyncio.to_thread(repair_table_cells,surface_view,surfaces,
                    client=agent.client,model=agent.model,budget=agent.request_budget,on_candidate=agent.retain_candidate,media=media,
                    record=agent.last_module_report,configuration=org_config,findings=organization_result,evidence=evidence_list,
                    retained_requests=(state.get('budget_state') or {}).get('model_requests') or [],resume_only=resume_surface_repair,
                    reviewed_report_id=reviewed_surface_report_id)
                if corrections:
                    page_updates=corrections.get('pages',[])
                    if adaptive_surface:
                        active_round=surface_rounds[-1]
                        pending=active_round['targets']
                        updates=[*corrections.get('cells',[]),*corrections.get('pages',[])]
                        active_round['changed']=[row['cell_id'] for row in updates
                            if row['text']!=pending[row['cell_id']]['text']]
                        if active_round.get('relation_policy'):
                            active_round['edits']={row['cell_id']:{'before':pending[row['cell_id']]['text'],'after':row['text']}
                                for row in updates if row['cell_id'] in active_round['changed']}
                        corrections=merge_surface_corrections(organization_result.get('surface_corrections'),corrections,media)
                    for correction in page_updates:
                        for page in media.get('pages',[]):
                            if correction['cell_id']=='original_page:'+page['asset_id']+':'+str(page['page']):
                                page['explanation']=correction['text']
                    organization_result={**organization_result,'source_media':media}
                    # Retain earlier table repairs against their original descriptor
                    # binding when this pass only edits original-page explanations.
                    if not adaptive_surface and not corrections.get('cells') and organization_result.get('surface_corrections'):
                        corrections=organization_result['surface_corrections']
                    organization_result={**(organization_result or {}),'surface_corrections':corrections}
                    surface_view=build_delivery_view(task_id=str(state['task_id']),execution_id=state.get('session',{}).get('execution_id'),
                        query=state['user_query'],report=report,citations=[item.model_dump() for item in citations],
                        understanding=state.get('query_understanding'),organization_result=organization_result,
                        audit=agent.last_audit,source_media=media)
                    if adaptive_surface:
                        corrections['applied_chart_binding']=surface_binding(surface_view.get('charts',[]),None)
                        active_round.update(status='awaiting_review',candidate_binding=surface_binding(
                            surface_view.get('charts',[]),media,surface_view.get('visual_requirements')))
                        active_round.pop('targets')
                        await asyncio.to_thread(agent.retain_candidate,agent.last_module_report['raw_model_response'],
                            content=report,record=agent.last_module_report,stage='before_surface_revision_review')
                    surfaces=await asyncio.to_thread(review_surfaces,surface_view,media,evidence_list,
                        statistics=(organization_result or {}).get('statistics'),client=agent.client,model=agent.model,
                        budget=agent.request_budget,source_spans=reading_source_spans(
                            (organization_result or {}).get('technical_reading'),evidence_list,state.get('analysis_workflow')),
                        previous=surfaces,review_scope=(agent.last_audit or {}).get('review_scope'),
                        report_audit=agent.last_audit,findings=organization_result,on_progress=surface_progress,
                        track_locations=adaptive_surface,reviewed_report_id=reviewed_surface_report_id,
                        source_window_policy=org_config.get('surface_source_window_policy'),**surface_relation_options)
            except TokenBudgetExceeded as error:
                surfaces={**surfaces,**((organization_result or {}).get('surface_review') or {}),
                    'passed':False,'status':'incomplete','repair_reason':error.reason}
                break
            finally:agent.last_usage=agent.request_budget.usage()
            if not adaptive_surface or not corrections:break
        organization_result={**(organization_result or {}),'surface_review':surfaces}
        # Raw paid progress stays in the original root artifact, outside the
        # public audit copied to delivery views and report history.
        agent.last_audit={**agent.last_audit,'surface_review':{
            key:value for key,value in surfaces.items() if key!='fact_audit_progress'}}
        if (surfaces['passed'] and drawing_mode!='builtin' and not layout_without_figures
                and surface_view.get('drawing',{}).get('status')=='blocked'):
            current=await current_synthesis_state(state)
            if current.get('collected_evidence')!=state.get('collected_evidence'):
                state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
                return _model_budget_pause(state,agent,'report',TokenBudgetExceeded('drawing_sources_changed'),report=report,citations=citations)
            drawing=await asyncio.to_thread(execute_drawing,surface_view,policy,
                client=drawing_client,model=drawing_model,budget=agent.request_budget,
                previous=(organization_result or {}).get('chart_rendering'),
                cache_context={'owner_id':state.get('session',{}).get('owner_id'),
                    'evidence_version':retained_evidence_version(state)})
            organization_result={**(organization_result or {}),'chart_rendering':drawing}
            agent.last_usage=agent.request_budget.usage()
            if drawing['status']!='rendered':
                paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('drawing_requires_reviewed_data'),report=report,citations=citations)
                paused['organization_result']=organization_result
                return paused
            rendering_trace.append(_append_trace_event(state,EventType.AGENT_COMPLETE,'report',
                '图表文字修订已通过来源审核，静态图已按当前数据重新生成。'))
        if not surfaces['passed']:
            paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('report_surfaces_need_revision'),report=report,citations=citations)
            paused['organization_result']=organization_result
            return paused
    if not agent.request_budget.complete_audit(agent.last_audit):
        paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('final_audit_reservation_not_released'),report=report,citations=citations)
        paused['organization_result']=organization_result
        return paused
    session, budget_state = _apply_llm_usage_to_state(state, "report", _agent_model_usage(agent))
    if budget_state.get('hard_stop_reason') in {'token_limit','cost_limit','wall_clock_limit'}:
        reason='model_time_reservation_exhausted' if budget_state['hard_stop_reason']=='wall_clock_limit' else 'token_budget_exhausted'
        paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded(reason),report=report,citations=citations)
        paused['organization_result']=organization_result
        return paused

    current=await current_synthesis_state(state)
    if current.get('collected_evidence')!=state.get('collected_evidence'):
        state['evidence_access_gaps']=current.get('evidence_access_gaps',[])
        paused=_model_budget_pause(state,agent,'report',TokenBudgetExceeded('report_sources_changed_before_publication'),report=report,citations=citations)
        paused['organization_result']=organization_result
        return paused
    if session_id:
        await sse.publish(session_id,EventType.REPORT_CHUNK.value,
            {'agent':'report','chunk':report,'is_partial':False,'reviewed':True,'report_sha256':digest})
        for citation in citations:
            await sse.publish(session_id,EventType.REPORT_CITATION.value,{
                'agent':'report','citation_id':citation.citation_id,
                'source':citation.source_title or citation.source_url or '',
                'source_url':citation.source_url,'source_title':citation.source_title})

    # 更新会话状态
    session["status"] = TaskStatus.COMPLETED.value
    session.pop('audit_resume_mode',None)
    session.pop('quality_revision_source',None)
    session.pop('quality_revision_reply',None)
    session.pop('report_candidate_resume',None)
    session["completed_at"] = utc_now_naive().isoformat()

    complete_event = _append_trace_event(state, EventType.AGENT_COMPLETE, "report", f"Report generated: {len(report)} chars")

    trace = [start_event, *agent.recovery_events, *rendering_trace, complete_event, AgentEvent(
        agent="report",
        event_type="agent_complete",
        content=f"Report: {len(report)} chars, {len(citations)} citations"
    ).model_dump()]

    crawl_telemetry = state.get("crawl_telemetry") or (organization_result or {}).get("crawl_telemetry")
    from app.evidence_selection import compute_crawl_coverage_summary
    cited_ids = receipt_reconciliation["verified_ids"]
    summary = compute_crawl_coverage_summary(evidence_list, crawl_telemetry, cited_ids=cited_ids)
    organization_result = {**(organization_result or {}), "crawl_summary": summary,
                           **({"crawl_telemetry": crawl_telemetry} if crawl_telemetry else {})}
    agent.last_audit.update(cited_ids=cited_ids, crawl_summary=summary)

    return {
        "final_report": report,
        'evidence_access_gaps':state.get('evidence_access_gaps',[]),
        "organization_result": organization_result,
        "runtime_status": RuntimeStatus.COMPLETED.value,
        "citations": [c.model_dump() for c in citations],
        "status": TaskStatus.COMPLETED.value,
        "session": session,
        "budget_state": budget_state,
        "review_status": {
            "blocked": False,
            **evidence_gate.model_dump(),
            "verification": verification,
            "final_report_audit": agent.last_audit,
            "report_sha256": digest, "audit_status": "reviewed",
            "tool_receipt_reconciliation": receipt_reconciliation,
            "numeric_audit": numeric_audit,
            "surgical_repairs": surgical_repair_summary,
            **({"contradictions": (organization_result or {}).get("evidence_contradictions")}
               if isinstance((organization_result or {}).get("evidence_contradictions"), dict) else {}),
            **({"crawl_telemetry": crawl_telemetry} if isinstance(crawl_telemetry, dict) and crawl_telemetry else {}),
            'output_stage':'report','report_binding':report_binding(state),
            'report_payload_kind':'report',
        },
        "agent_trace": trace,
    }


# ==============================================================
# 主题 1: Graph 编译
# ==============================================================

def compile_research_graph() -> StateGraph:
    """
    编译并返回完整的研究 StateGraph（主题 1）。

    架构（5 大主题的整合）：

    START → planner (生成 DAG)
           ↓ (主题 2: DAG 生成)
      dag_executor (分发节点批次)
           ↓ (Send API: 主题 1 & 3 并行执行)
      search / browser / rag (工具调用)
           ↓ (主题 2: 结果聚合)
      should_continue_dag (条件路由)
           ↓ continue / analyst
      analyst (综合分析)
           ↓ (主题 5: 自校验)
      reflection (验证)
           ↓ (主题 5: 条件分支)
      replan ← (重规划循环，最多 3 次)
           ↓ generate_report
      report (报告生成)
           ↓
          END
    """
    settings = get_settings()

    # 构建图
    builder = StateGraph(ResearchState)

    def _resume_node_patch(state: ResearchState, *, clear_approvals: bool = False) -> dict[str, Any]:
        patch: dict[str, Any] = {
            "runtime_status": RuntimeStatus.RUNNING.value,
            "status": TaskStatus.RUNNING.value,
            "budget_state": _clock_resume(state),
        }
        if clear_approvals:
            patch["pending_approvals"] = replace_list([])
        return patch

    # === 节点定义 ===
    builder.add_node("planner", planner_node)
    builder.add_node("wide_web_sweep", wide_web_sweep_node)
    builder.add_node("dag_executor", dag_executor_node)
    builder.add_node("dag_aggregator", dag_results_aggregator)
    builder.add_node("approval_reviewer", approval_reviewer_node)
    builder.add_node("approval_resume", lambda state: _resume_node_patch(state, clear_approvals=True))
    builder.add_node("analysis_resume", lambda state: _resume_node_patch(state))
    builder.add_node("report_resume", lambda state: _resume_node_patch(state))
    builder.add_node("user_resume", lambda state: _resume_node_patch(state))
    builder.add_node("analyst", analyst_node)
    from app.research_recovery import automatic_recovery_node,recovery_eligible
    builder.add_node('automatic_recovery',automatic_recovery_node)
    builder.add_node("reflection", reflection_node)
    builder.add_node("replan", replan_node)
    builder.add_node("report", report_node)

    # 工具节点（通过 Send API 调用）
    builder.add_node("search", bound_tool_node(search_node))
    builder.add_node("browser", bound_tool_node(browser_node))
    builder.add_node("rag", bound_tool_node(rag_node))
    builder.add_node("mcp", bound_tool_node(mcp_node))

    # === 边定义 ===
    # 入口
    builder.add_edge(START, "planner")

    # Planner → Wide-Web Sweep (for comprehensive/deep_web) 或 DAG 执行器
    builder.add_conditional_edges(
        'planner',
        lambda state: 'stop' if state.get('status') == 'paused'
        else 'wide_web' if _should_run_wide_web_sweep(state)
        else 'continue',
        {'stop': END, 'wide_web': 'wide_web_sweep', 'continue': 'dag_executor'},
    )
    builder.add_edge('wide_web_sweep', 'dag_executor')

    # DAG 执行器 → 工具节点（并行）
    builder.add_conditional_edges(
        "dag_executor",
        execute_tool_batch,
        ["search", "browser", "rag", "mcp", "dag_aggregator"],
    )

    # 工具节点 → 结果聚合
    builder.add_edge("search", "dag_aggregator")
    builder.add_edge("browser", "dag_aggregator")
    builder.add_edge("rag", "dag_aggregator")
    builder.add_edge("mcp", "dag_aggregator")

    # 结果聚合 → 判断是否继续 DAG 或进入分析
    builder.add_conditional_edges(
        "dag_aggregator",
        should_continue_dag,
        {
            "continue": "dag_executor",  # 继续执行下一批节点
            "approval_reviewer": "approval_reviewer",
            "replan": "replan",
            "analyst": "analyst",         # DAG 全部完成，进入分析
        },
    )

    builder.add_edge("approval_reviewer", END)
    builder.add_edge("approval_resume", "dag_executor")
    builder.add_edge("analysis_resume", "analyst")
    builder.add_edge("report_resume", "report")
    from app.db.research_pause import RESUME_NODES
    builder.add_conditional_edges('user_resume',lambda state:state['session']['user_resume_node'],
        {node:node for node in RESUME_NODES})

    # 分析 → 反思
    builder.add_conditional_edges('analyst',lambda state:('recover' if recovery_eligible(state) else 'stop') if state.get('status') == 'paused'
        else 'public_read' if ((state.get('analysis_workflow') or {}).get('status')=='awaiting_public_work_read'
            or (state.get('research_method_status') or {}).get('search_r1',{}).get('status')=='awaiting_acquisition'
            or (state.get('iteration_control') or {}).get('crag_status')=='awaiting_supplement')
        else 'report' if (state.get('iteration_control') or {}).get('reason') in {
            'unchanged_material_analysis_reused','retained_analysis_requires_report_correction'}
        else 'continue', {'stop':END,'continue':'reflection','report':'report','recover':'automatic_recovery','public_read':'dag_executor'})
    builder.add_conditional_edges('automatic_recovery',lambda state:(state.get('session') or {}).get(
        'automatic_recovery_target','analyst') if state.get('status')=='running' else 'stop',
        {'analyst':'analyst','dag_executor':'dag_executor','stop':END})

    # 反思 → 重规划或报告（条件分支）
    builder.add_conditional_edges(
        "reflection",
        should_revise,
        {
            "replan": "replan",
            "generate_report": "report",
            "approval_reviewer": "approval_reviewer",
            'budget_stop':END,
        },
    )

    builder.add_conditional_edges(
        'replan',
        lambda state: 'stop' if state.get('status') == 'paused'
        else 'analyst' if (state.get('iteration_control') or {}).get('reason') == 'read_refill_unavailable'
        else 'report' if (state.get('iteration_control') or {}).get('reason') == 'supplementary_plan_unavailable'
        else 'wide_web' if _should_run_wide_web_sweep(state)
        else 'continue',
        {'stop': END, 'wide_web': 'wide_web_sweep', 'continue': 'dag_executor', 'report': 'report', 'analyst': 'analyst'},
    )

    # 报告 → 结束
    builder.add_edge("report", END)

    # === 检查点配置（主题 4）===
    from app.graph.checkpointer import build_checkpointer

    checkpointer = build_checkpointer(settings)

    return builder.compile(checkpointer=checkpointer)
async def mcp_node(state: ResearchState) -> dict:
    """MCP tool node guarded by McpPolicyProxy."""
    from app.graph.state import AgentEvent
    from app.observability.trace import EventType

    dag = deserialize_dag(state["dag"])
    executing_nodes = state.get("executing_nodes", state.get("current_executing_nodes", []))
    mcp_nodes = [n for n in dag.nodes if n.node_id in executing_nodes and n.node_type == "mcp"]
    if not mcp_nodes:
        return {"collected_evidence": [], "tool_histories": [], "agent_trace": [], "node_outcomes": []}

    from app.governance.mcp import build_default_mcp_executor, normalize_mcp_evidence

    proxy = McpPolicyProxy(executor=build_default_mcp_executor())
    trace = [
        _append_trace_event(state, EventType.AGENT_START, "mcp", f"Executing {len(mcp_nodes)} MCP nodes")
    ]
    tool_histories = []
    node_outcomes = []
    collected_evidence = []
    for node in mcp_nodes:
        if not _channel_budget(state, tool_histories)[0]:
            node_outcomes.append(_make_node_outcome(node_id=node.node_id, tool_history={}, tool_name="mcp_proxy", status="skipped", error_category="budget_exceeded"))
            continue
        tool_history = _make_tool_history(
            agent_type=AgentType.MCP,
            tool_name="mcp_proxy",
            task_id=state.get("task_id"),
            query=node.query,
        )
        from app.organization_corpus import source_scope
        org_config = state.get('organization_research')
        if source_scope(org_config) or ((org_config or {}).get('corpus') or {}).get('collection_mode') == 'seeds_only':
            _finish_tool_history(tool_history, status='error', error='unsupported_source_transport')
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(node_id=node.node_id, tool_history=tool_history,
                tool_name='mcp_proxy', status='terminal_error', error_category='unsupported_source_transport'))
            continue
        server, separator, tool = node.query.partition(':')
        original = state.get('user_query') or ''
        if server == 'adrs-metrics' or 'adrs-metrics:' in original:
            from app.governance.mcp import declared_rate_query, rate_instruction
            if (not declared_rate_query(node.query, original) or
                    (state.get('guardrail_decision') and rate_instruction(original) != node.query)):
                _finish_tool_history(tool_history, status='error', error='undeclared_comparison')
                tool_histories.append(tool_history)
                node_outcomes.append(_make_node_outcome(node_id=node.node_id,tool_history=tool_history,
                    tool_name='compare_rates',status='terminal_error',error_category='undeclared_comparison'))
                continue
            tool = 'compare_rates'
        request = McpToolRequest(
            session_id=state.get("task_id"),
            decision_id=None,
            tool_name=tool if separator else node.query,
            requested_args={"query": node.query},
            server_id=server if separator else "default",
            owner_id=state.get("session", {}).get("owner_id"),
            node_id=node.node_id,
            revision_count=state.get("revision_count", 0),
            data_class=((state.get('query_understanding') or {}).get('network_context') or {}).get('data_class','internal'),
            data_policy_id=((state.get('query_understanding') or {}).get('network_context') or {}).get('policy_id'),
        )
        _update_tool_safety(tool_history, mcp_server_id=request.server_id,
                            data_class=request.data_class, data_policy_id=request.data_policy_id)
        for approval in state.get("approval_decisions", []):
            if (approval.get("status") == "approved" and approval.get("node_id") == node.node_id
                    and approval.get("bound_query") == node.query
                    and approval.get("revision_count") == state.get("revision_count", 0)):
                request.approval_id = approval["approval_id"]
                break
        # Capture the approved registry identity before invoking the governed proxy.
        from app.db.connection import get_db_pool
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            approved_digest = await conn.fetchval("""SELECT COALESCE(secret_policy_json->>'pinned_manifest_sha256',fingerprint)
                FROM mcp_server_registry WHERE server_id=$1 AND trust_status='trusted'""", request.server_id)
        result = await proxy.invoke(request)
        if approved_digest:
            _update_tool_safety(tool_history, approved_manifest_sha256=approved_digest)
        if result.status == "awaiting_approval":
            mcp_payload = {"server_id": request.server_id, "args": request.requested_args}
            approval = result.approval_request or _make_approval_request(
                node_id=node.node_id,
                tool_name=request.tool_name,
                reason="mcp_write_requires_approval",
                request_payload=mcp_payload,
                state=state,
                node=node,
            )
            approval["node_id"] = node.node_id
            approval["approved_manifest_sha256"] = approved_digest or result.server_fingerprint
            approval["bound_query"] = node.query
            if not approval.get("action_digest"):
                auth_version = int((state.get("session") or {}).get("auth_version", 1) or 1)
                policy_version = str((state.get("plan_manifest") or {}).get("plan_version") or "v1")
                approval["auth_version"] = auth_version
                approval["policy_version"] = policy_version
                approval["action_digest"] = approval_digest(
                    state,
                    node,
                    request.tool_name,
                    approval.get("request_payload") or mcp_payload,
                    auth_version=auth_version,
                    policy_version=policy_version,
                )
                approval.setdefault(
                    "rendered_summary_json",
                    approval_summary(
                        node,
                        request.tool_name,
                        approval.get("request_payload") or mcp_payload,
                        reason=approval.get("reason") or "mcp_write_requires_approval",
                        risk_level=approval.get("risk_level") or "high",
                    ),
                )
            _update_tool_safety(
                tool_history,
                approval_required=True,
                sanitized_error=True,
                read_only_default=False,
            )
            _finish_tool_history(tool_history, status="error", error=approval["reason"])
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name=request.tool_name,
                status="awaiting_approval",
                retry_count=node.retry_count,
                error_category="approval_required",
                error_message=approval["reason"],
                approval_request_id=approval["approval_id"],
            ))
            return {
                "tool_histories": tool_histories,
                "node_outcomes": node_outcomes,
                "pending_approvals": [approval],
                "agent_trace": trace,
            }
        if result.status == "terminal_error":
            _update_tool_safety(
                tool_history,
                sanitized_error=True,
                redaction_applied=result.redaction_applied,
            )
            _finish_tool_history(tool_history, status="error", error=result.error_message or result.error_category or "mcp_error")
            tool_histories.append(tool_history)
            node_outcomes.append(_make_node_outcome(
                node_id=node.node_id,
                tool_history=tool_history,
                tool_name=request.tool_name,
                status="terminal_error",
                retry_count=node.retry_count,
                error_category=result.error_category,
                error_message=result.error_message,
            ))
            continue
        _finish_tool_history(tool_history, status="success", result_summary=result.result_summary or "mcp success")
        _update_tool_safety(
            tool_history,
            schema_validated=True,
            redaction_applied=result.redaction_applied,
            server_trusted=True,
        )
        tool_history["tool_calls"][-1]["server_fingerprint"] = result.server_fingerprint
        tool_histories.append(tool_history)
        mcp_ev = normalize_mcp_evidence(request, result)
        collected_evidence.extend(mcp_ev)
        node_outcomes.append(_make_node_outcome(
            node_id=node.node_id,
            tool_history=tool_history,
            tool_name=request.tool_name,
            status="success",
            retry_count=node.retry_count,
            result_count=len(mcp_ev) if mcp_ev else (1 if result.payload is not None else 0),
        ))
        trace.append(AgentEvent(
            agent="mcp",
            event_type="tool_complete",
            content=f"MCP tool {request.tool_name} succeeded",
        ).model_dump())
    return {
        "collected_evidence": collected_evidence,
        "tool_histories": tool_histories,
        "node_outcomes": node_outcomes,
        "agent_trace": trace,
    }
