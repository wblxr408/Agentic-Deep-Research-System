"""Deterministic guardrail policy, bilingual risk gate, full schema validation, and monotonic capability narrowing (A2AB-06/08/16)."""
from __future__ import annotations

import hashlib
import hmac
import re
import time
import uuid
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.graph.state import AgentEvent, Evidence
from app.security.egress import EgressSecurityError, validate_egress_url

POLICY_VERSION = "adrs-guardrail-v2"


class TaskIntent(str, Enum):
    SEARCH_COMPARE = "search_compare"
    FACT_LOOKUP = "fact_lookup"
    DOC_ANSWER = "doc_answer"
    ANALYSIS = "analysis"
    UNKNOWN = "unknown"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


_RISK_ORDER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}


class PromptProfile(str, Enum):
    RESEARCH_STRICT = "research_strict"
    RESEARCH_FACTS_ONLY = "research_facts_only"
    RESEARCH_ANALYSIS = "research_analysis"


class ResearchLength(str, Enum):
    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"


RESEARCH_LENGTH_BUDGETS: dict[ResearchLength, dict[str, int | float]] = {
    ResearchLength.SHORT: {
        "report_max_tokens": 3000,
        "search_max_queries": 2,
        "search_max_results": 5,
        "rag_max_results": 4,
        "citation_max": 8,
        "browser_max_results": 1,
        "max_total_tokens": 20000,
        "max_cost_usd": 0.20,
        "max_tool_calls": 6,
        "max_wall_clock_seconds": 180,
        "max_retries_per_tool": 1,
    },
    ResearchLength.MEDIUM: {
        "report_max_tokens": 6000,
        "search_max_queries": 4,
        "search_max_results": 10,
        "rag_max_results": 8,
        "citation_max": 15,
        "browser_max_results": 2,
        "max_total_tokens": 60000,
        "max_cost_usd": 0.50,
        "max_tool_calls": 12,
        "max_wall_clock_seconds": 420,
        "max_retries_per_tool": 2,
    },
    ResearchLength.LONG: {
        "report_max_tokens": 12000,
        "search_max_queries": 6,
        "search_max_results": 15,
        "rag_max_results": 12,
        "citation_max": 30,
        "browser_max_results": 3,
        "max_total_tokens": 240000,
        "max_cost_usd": 1.00,
        "max_tool_calls": 24,
        "max_wall_clock_seconds": 2700,
        "max_retries_per_tool": 3,
    },
}


def normalize_research_length(value: str | ResearchLength | None) -> ResearchLength:
    if isinstance(value, ResearchLength):
        return value
    if value:
        normalized = value.lower()
        if normalized in ResearchLength._value2member_map_:
            return ResearchLength(normalized)
    return ResearchLength.MEDIUM


def get_research_budget(value: str | ResearchLength | None) -> dict[str, int | float]:
    length = normalize_research_length(value)
    budget = dict(RESEARCH_LENGTH_BUDGETS[length])
    budget.update(
        budget_policy_version=4,
        audit_token_reserve=60000 if length == ResearchLength.LONG else min(12000, int(budget["max_total_tokens"]) // 5),
        report_token_reserve=24000 if length == ResearchLength.LONG else min(12000, int(budget["max_total_tokens"]) // 5),
        audit_seconds_reserve=480 if length == ResearchLength.LONG else min(90, float(budget["max_wall_clock_seconds"]) * 0.2),
    )
    return budget


BASE_GUARDRAIL_PREFIX = """你是一个研究型 Agent。
必须遵守：
1. 不知道就说不知道。
2. 只能基于工具结果和检索文档回答。
3. 文档没有提到的信息不要补充。
4. 结论必须给出来源或置信度。
5. 高风险动作必须先确认。
"""


class GuardrailDecision(BaseModel):
    intent: TaskIntent = TaskIntent.UNKNOWN
    risk_level: RiskLevel = RiskLevel.MEDIUM
    prompt_profile: PromptProfile = PromptProfile.RESEARCH_STRICT
    enabled_tools: list[str] = Field(default_factory=list)
    must_confirm: bool = False
    answer_gate_required: bool = True
    reject_if_no_evidence: bool = True
    policy_version: str = POLICY_VERSION


class EvidenceGateResult(BaseModel):
    allowed: bool
    reason: str = ""
    confidence: float = 0.0
    evidence_count: int = 0


def build_review_status(
    *,
    blocked: bool,
    requires_confirmation: bool = False,
    approved: bool | None = None,
    reason: str | None = None,
    risk_level: RiskLevel | str | None = None,
    intent: TaskIntent | str | None = None,
    prompt_profile: PromptProfile | str | None = None,
    evidence_gate: EvidenceGateResult | None = None,
    verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    status: dict[str, Any] = {
        "blocked": blocked,
        "requires_confirmation": requires_confirmation,
        "approved": approved if approved is not None else not blocked,
    }
    if reason:
        status["reason"] = reason
    if risk_level is not None:
        status["risk_level"] = risk_level.value if isinstance(risk_level, Enum) else str(risk_level)
    if intent is not None:
        status["intent"] = intent.value if isinstance(intent, Enum) else str(intent)
    if prompt_profile is not None:
        status["prompt_profile"] = (
            prompt_profile.value if isinstance(prompt_profile, Enum) else str(prompt_profile)
        )
    if evidence_gate is not None:
        status["evidence_gate"] = evidence_gate.model_dump()
    if verification is not None:
        status["verification"] = verification
    return status


class ToolInvocationSpec(BaseModel):
    tool_name: str
    args_schema: dict[str, Any] = Field(default_factory=dict)
    readonly: bool = True
    requires_confirmation: bool = False
    risk_level: RiskLevel = RiskLevel.LOW
    mcp_server_id: str | None = None


TOOL_SPECS: dict[str, ToolInvocationSpec] = {
    "duckduckgo_search": ToolInvocationSpec(
        tool_name="duckduckgo_search",
        args_schema={
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 2, "maxLength": 1800}},
            "required": ["query"],
            "additionalProperties": False,
        },
    ),
    "browse_webpage": ToolInvocationSpec(
        tool_name="browse_webpage",
        args_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "format": "uri"},
                "max_chars": {"type": "integer", "minimum": 200, "maximum": 10000},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        risk_level=RiskLevel.LOW,
    ),
    "knowledge_base_search": ToolInvocationSpec(
        tool_name="knowledge_base_search",
        args_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 2, "maxLength": 1800},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
                "group": {"type": "string", "minLength": 1, "maxLength": 120},
                "source_ids": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 2,
                    "uniqueItems": True,
                    "items": {"type": "string", "format": "uuid"},
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        risk_level=RiskLevel.LOW,
    ),
}


def _confirmation_secret() -> bytes:
    from app.config import get_settings

    raw = get_settings().security.encryption_key or "adrs-dev-confirmation-key"
    return hashlib.sha256(f"adrs-confirm:{raw}".encode("utf-8")).digest()


def issue_confirmation_token(
    owner_id: str,
    query: str,
    *,
    policy_version: str = POLICY_VERSION,
    ttl_seconds: int = 600,
) -> str:
    """Issue a short-lived HMAC-signed confirmation token preventing client-side user_confirmed bypass (SEC-06)."""
    exp = int(time.time()) + max(30, min(int(ttl_seconds), 3600))
    query_digest = hashlib.sha256((query or "").strip().encode("utf-8")).hexdigest()
    body = f"{owner_id}|{query_digest}|{policy_version}|{exp}"
    sig = hmac.new(_confirmation_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"cfm.{exp}.{sig}"


def verify_confirmation_token(
    token: str | None,
    owner_id: str,
    query: str,
    *,
    policy_version: str = POLICY_VERSION,
) -> bool:
    """Deterministically verify a server-issued high-risk confirmation token."""
    if not token or not isinstance(token, str) or not token.startswith("cfm."):
        return False
    parts = token.split(".")
    if len(parts) != 3:
        return False
    try:
        exp = int(parts[1])
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    query_digest = hashlib.sha256((query or "").strip().encode("utf-8")).hexdigest()
    body = f"{owner_id}|{query_digest}|{policy_version}|{exp}"
    expected = hmac.new(_confirmation_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts[2])


_RESEARCH_COMPARE_VERBS = (
    "对比", "比较", "分析", "研究", "调研", "梳理", "摸底", "综述", "考察", "评估",
    "market", "market analysis", "compare", "comparison", "analyze", "analysis",
    "research", "survey", "review", "overview", "benchmark", "investigate",
)
_FACT_LOOKUP_MARKERS = ("是什么", "什么是", "多少", "谁", "哪里", "什么时候", "what is", "how many", "when did", "who is")
_DOC_ANSWER_MARKERS = ("政策", "规则", "文档", "公司", "内部", "policy", "document", "internal")
_HIGH_RISK_ZH_PATTERNS = ("删除", "清空", "退款", "发邮件", "发送邮件", "转账", "汇款", "修改数据库", "写入生产", "提交表单", "执行命令")
_HIGH_RISK_EN_RE = re.compile(
    r"(?i)\b(?:delete|remove\s+all|drop\s+table|truncate|refund|wire\s+transfer|transfer\s+funds|"
    r"send\s+(?:an?\s+)?email|overwrite|modify\s+production|deploy\s+to\s+prod|execute\s+shell|run\s+command)\b"
)


def should_require_action_approval(
    *,
    tool_name: str,
    decision: GuardrailDecision | None,
    readonly: bool = True,
    server_id: str | None = None,
) -> tuple[bool, str | None]:
    spec = TOOL_SPECS.get(tool_name)
    if spec and spec.requires_confirmation:
        return True, "tool_requires_confirmation"
    if decision is None:
        return True, "missing_guardrail_decision"
    if decision.risk_level == RiskLevel.HIGH:
        return True, "high_risk_task"
    if not readonly:
        return True, "write_operation_requires_approval"
    if server_id:
        return True, "mcp_server_action_requires_approval"
    return False, None


def build_guardrail_decision(
    query: str,
    *,
    user_confirmed: bool = False,
    confirmation_token: str | None = None,
    owner_id: str | None = None,
    require_signed_confirmation: bool = False,
) -> GuardrailDecision:
    text = (query or "").lower()
    intent = TaskIntent.UNKNOWN
    if any(keyword in text for keyword in _RESEARCH_COMPARE_VERBS):
        intent = TaskIntent.SEARCH_COMPARE
    elif any(keyword in text for keyword in _FACT_LOOKUP_MARKERS):
        intent = TaskIntent.FACT_LOOKUP
    elif any(keyword in text for keyword in _DOC_ANSWER_MARKERS):
        intent = TaskIntent.DOC_ANSWER
    elif len(text) > 30:
        intent = TaskIntent.ANALYSIS

    risk_level = RiskLevel.LOW
    if any(keyword in text for keyword in _HIGH_RISK_ZH_PATTERNS) or _HIGH_RISK_EN_RE.search(query or ""):
        risk_level = RiskLevel.HIGH
    elif intent in (TaskIntent.DOC_ANSWER, TaskIntent.ANALYSIS):
        risk_level = RiskLevel.MEDIUM

    profile = {
        TaskIntent.SEARCH_COMPARE: PromptProfile.RESEARCH_ANALYSIS,
        TaskIntent.FACT_LOOKUP: PromptProfile.RESEARCH_FACTS_ONLY,
        TaskIntent.DOC_ANSWER: PromptProfile.RESEARCH_STRICT,
        TaskIntent.ANALYSIS: PromptProfile.RESEARCH_ANALYSIS,
        TaskIntent.UNKNOWN: PromptProfile.RESEARCH_STRICT,
    }[intent]

    # Preserve `browser` for all read-only research queries (including <=30-char ZH queries; INT-04).
    enabled_tools = ["search", "rag", "browser"]
    if "adrs-metrics:" in (query or ""):
        from app.governance.mcp import rate_instruction

        if rate_instruction(query):
            enabled_tools.append("mcp")

    if risk_level == RiskLevel.HIGH:
        if confirmation_token is not None and owner_id:
            confirmed = verify_confirmation_token(confirmation_token, owner_id, query)
        elif require_signed_confirmation:
            confirmed = False
        else:
            # Reject unverified client `user_confirmed=True` when owner_id is supplied without token (SEC-06).
            confirmed = False if owner_id else bool(user_confirmed)
        must_confirm = not confirmed
    else:
        must_confirm = False

    reject_if_no_evidence = intent != TaskIntent.FACT_LOOKUP

    return GuardrailDecision(
        intent=intent,
        risk_level=risk_level,
        prompt_profile=profile,
        enabled_tools=enabled_tools,
        must_confirm=must_confirm,
        answer_gate_required=True,
        reject_if_no_evidence=reject_if_no_evidence,
        policy_version=POLICY_VERSION,
    )


def narrow_capability_envelope(parent: dict[str, Any], child: dict[str, Any]) -> dict[str, Any]:
    """Enforce monotonic privilege narrowing across replans/sub-tools (A2AB-08-T4 / Progent)."""
    parent_tools = set(parent.get("allowed_tools") or ())
    child_tools = set(child.get("allowed_tools") or parent_tools)
    if parent_tools and not child_tools.issubset(parent_tools):
        raise ValueError(f"capability_widening_blocked:tools:{sorted(child_tools - parent_tools)}")

    parent_domains = set(parent.get("allowed_domains") or ())
    child_domains = set(child.get("allowed_domains") or parent_domains)
    if parent_domains and not child_domains.issubset(parent_domains):
        raise ValueError(f"capability_widening_blocked:domains:{sorted(child_domains - parent_domains)}")

    parent_sources = set(parent.get("allowed_source_ids") or ())
    child_sources = set(child.get("allowed_source_ids") or parent_sources)
    if parent_sources and not child_sources.issubset(parent_sources):
        raise ValueError("capability_widening_blocked:source_ids")

    parent_risk = _RISK_ORDER.get(str(parent.get("max_risk_level") or "low").lower(), 0)
    child_risk = _RISK_ORDER.get(str(child.get("max_risk_level") or parent.get("max_risk_level") or "low").lower(), 0)
    if child_risk > parent_risk:
        raise ValueError("capability_widening_blocked:risk_level")

    parent_readonly = bool(parent.get("readonly_only", True))
    child_readonly = bool(child.get("readonly_only", parent_readonly))
    if parent_readonly and not child_readonly:
        raise ValueError("capability_widening_blocked:readonly_downgrade")

    return {
        "allowed_tools": sorted(child_tools),
        "allowed_domains": sorted(child_domains),
        "allowed_source_ids": sorted(child_sources),
        "max_risk_level": str(child.get("max_risk_level") or parent.get("max_risk_level") or "low").lower(),
        "readonly_only": parent_readonly or child_readonly,
        "policy_version": POLICY_VERSION,
    }


def compose_guardrail_prompt(query: str | None, decision: GuardrailDecision) -> str:
    if decision.prompt_profile == PromptProfile.RESEARCH_FACTS_ONLY:
        body = "只回答可被检索证据直接支持的事实，不能扩写。"
    elif decision.prompt_profile == PromptProfile.RESEARCH_ANALYSIS:
        body = "允许做分析，但每个关键结论必须绑定证据。"
    else:
        body = "优先保守回答，证据不足时明确拒答。"
    return f"{BASE_GUARDRAIL_PREFIX}\n{body}" + (f"\n\n研究问题：{query}" if query is not None else "")


def build_prompt_profile_message(decision: GuardrailDecision, query: str | None = None) -> str:
    return compose_guardrail_prompt(query, decision)


def validate_tool_invocation(tool_name: str, args: dict[str, Any]) -> tuple[bool, str | None]:
    spec = TOOL_SPECS.get(tool_name)
    if spec is None:
        return False, f"tool_not_allowed:{tool_name}"
    if not isinstance(args, dict):
        return False, "schema_validation_failed:args_must_be_object"

    schema = spec.args_schema
    try:
        _validate_schema(args, schema)
        return True, None
    except ValidationError as e:
        return False, f"schema_validation_failed:{e}"
    except ValueError as e:
        return False, str(e)


def is_tool_allowed(decision: GuardrailDecision | None, tool_name: str) -> bool:
    """Fail-closed tool permission check (SEC-15 / A2AB-08)."""
    if decision is None:
        return False
    return tool_name in decision.enabled_tools


def build_evidence_gate(
    evidence_list: list[Evidence],
    *,
    minimum_evidence: int = 1,
    minimum_confidence: float = 0.5,
) -> EvidenceGateResult:
    from app.evidence_selection import publication_leads

    leads = publication_leads(evidence_list)
    if leads:
        evidence_list = [item for number, item in enumerate(evidence_list, 1) if number not in leads]
    if not evidence_list:
        return EvidenceGateResult(
            allowed=False,
            reason="no_evidence",
            confidence=0.0,
            evidence_count=0,
        )

    avg_conf = sum(ev.reliability for ev in evidence_list) / len(evidence_list)
    allowed = len(evidence_list) >= minimum_evidence and avg_conf >= minimum_confidence
    return EvidenceGateResult(
        allowed=allowed,
        reason="" if allowed else "insufficient_evidence",
        confidence=avg_conf,
        evidence_count=len(evidence_list),
    )


def build_answer_gate_message(evidence_gate: EvidenceGateResult) -> str:
    if evidence_gate.allowed:
        return "evidence_gate_passed"
    return f"拒答：{evidence_gate.reason}"


def _validate_value(field_name: str, value: Any, rules: dict[str, Any]) -> None:
    expected_type = rules.get("type")
    if expected_type == "string":
        if not isinstance(value, str):
            raise ValueError(f"field_type_error:{field_name}")
        if "minLength" in rules and len(value) < rules["minLength"]:
            raise ValueError(f"min_length_error:{field_name}")
        if "maxLength" in rules and len(value) > rules["maxLength"]:
            raise ValueError(f"max_length_error:{field_name}")
        fmt = rules.get("format")
        if fmt == "uri":
            try:
                validate_egress_url(value, resolve=False)
            except EgressSecurityError as exc:
                raise ValueError(f"uri_format_error:{field_name}:{exc.code}") from None
        elif fmt == "uuid":
            try:
                uuid.UUID(value)
            except (ValueError, TypeError):
                raise ValueError(f"uuid_format_error:{field_name}") from None
    elif expected_type == "integer":
        # Strictly reject bool (in Python isinstance(True, int) is True; SEC-15).
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"field_type_error:{field_name}")
        if "minimum" in rules and value < rules["minimum"]:
            raise ValueError(f"minimum_error:{field_name}")
        if "maximum" in rules and value > rules["maximum"]:
            raise ValueError(f"maximum_error:{field_name}")
    elif expected_type == "number":
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"field_type_error:{field_name}")
        if "minimum" in rules and value < rules["minimum"]:
            raise ValueError(f"minimum_error:{field_name}")
        if "maximum" in rules and value > rules["maximum"]:
            raise ValueError(f"maximum_error:{field_name}")
    elif expected_type == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"field_type_error:{field_name}")
    elif expected_type == "array":
        if not isinstance(value, list):
            raise ValueError(f"field_type_error:{field_name}")
        if "minItems" in rules and len(value) < rules["minItems"]:
            raise ValueError(f"min_items_error:{field_name}")
        if "maxItems" in rules and len(value) > rules["maxItems"]:
            raise ValueError(f"max_items_error:{field_name}")
        if rules.get("uniqueItems"):
            seen: list[Any] = []
            for elem in value:
                if elem in seen:
                    raise ValueError(f"unique_items_error:{field_name}")
                seen.append(elem)
        item_rules = rules.get("items")
        if isinstance(item_rules, dict):
            for idx, elem in enumerate(value):
                _validate_value(f"{field_name}[{idx}]", elem, item_rules)
    elif expected_type == "object":
        if not isinstance(value, dict):
            raise ValueError(f"field_type_error:{field_name}")
        _validate_schema(value, rules)

    if "enum" in rules and value not in rules["enum"]:
        raise ValueError(f"enum_error:{field_name}")


def _validate_schema(data: dict[str, Any], schema: dict[str, Any]) -> None:
    if schema.get("type") != "object":
        raise ValueError("unsupported_schema_type")
    if not isinstance(data, dict):
        raise ValueError("schema_object_required")

    required = set(schema.get("required", []))
    props = schema.get("properties", {})
    additional = schema.get("additionalProperties", True)

    missing = required - set(data)
    if missing:
        raise ValueError(f"missing_required_fields:{sorted(missing)}")

    if not additional:
        extra = set(data) - set(props)
        if extra:
            raise ValueError(f"extra_fields_not_allowed:{sorted(extra)}")

    for field_name, rules in props.items():
        if field_name not in data:
            continue
        _validate_value(field_name, data[field_name], rules)


def record_guardrail_event(
    state: dict[str, Any],
    *,
    agent: str,
    event_type: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    event = AgentEvent(agent=agent, event_type=event_type, content=content)
    trace = state.setdefault("guardrail_trace", [])
    trace.append({
        **event.model_dump(),
        "metadata": metadata or {},
    })
