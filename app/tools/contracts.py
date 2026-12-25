"""Canonical ACI tool contracts, Pydantic schemas, approval payload & digest builders.

Single source of truth shared across graph tool nodes, approval verification,
and LangChain-compatible wrappers in `app/tools/`.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


CANONICAL_TOOL_ALIASES: dict[str, str] = {
    "web_search": "duckduckgo_search",
    "duckduckgo_search": "duckduckgo_search",
    "execute_search": "duckduckgo_search",
    "browse_webpage": "browse_webpage",
    "execute_browse": "browse_webpage",
    "knowledge_base_search": "knowledge_base_search",
    "scoped_knowledge_base_search": "knowledge_base_search",
    "execute_retrieval": "knowledge_base_search",
}


class WebSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=2048)
    limit: int = Field(default=10, ge=1, le=100)
    channels: list[str] | None = Field(default=None, max_length=8)

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2 or any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("invalid_search_query")
        return cleaned


class BrowseWebpageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    max_chars: int = Field(default=8000, ge=200, le=160000)
    extraction_level: Literal["snippet", "skim", "deep"] = "deep"


class KnowledgeBaseSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=2, max_length=2048)
    top_k: int = Field(default=10, ge=1, le=20)
    group: str | None = Field(default=None, min_length=1, max_length=200)
    context_mode: Literal["source_preference", "matched", "parent"] = "source_preference"
    source_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=2)

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2 or any(ord(ch) < 32 for ch in cleaned):
            raise ValueError("invalid_rag_query")
        return cleaned

    @field_validator("source_ids")
    @classmethod
    def _unique_source_ids(cls, value: list[UUID] | None) -> list[UUID] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("duplicate_source_ids")
        return value


class ToolResultEnvelope(BaseModel):
    """Structured ACI result distinguishing ok, explicit empty, and typed errors."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "adrs-aci-result-v1"
    tool_name: str
    status: Literal[
        "success",
        "empty",
        "retryable_error",
        "terminal_error",
        "awaiting_approval",
        "skipped",
    ]
    items: list[dict[str, Any]] = Field(default_factory=list)
    result_count: int = Field(default=0, ge=0)
    empty_reason: str | None = None
    error_category: str | None = None
    error_message: str | None = None
    retryable: bool = False
    recovery_hint: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    cost: dict[str, Any] = Field(default_factory=dict)

    def to_json(self) -> str:
        return self.model_dump_json(exclude_none=True)


def validate_aci_input(tool_name: str, args: dict[str, Any]) -> tuple[bool, str | None]:
    """Validate tool invocation arguments via strict Pydantic v2 contracts."""
    canonical = CANONICAL_TOOL_ALIASES.get(tool_name, tool_name)
    model_map = {
        "duckduckgo_search": WebSearchInput,
        "browse_webpage": BrowseWebpageInput,
        "knowledge_base_search": KnowledgeBaseSearchInput,
    }
    model = model_map.get(canonical)
    if model is None:
        return False, f"tool_not_allowed:{tool_name}"
    try:
        model.model_validate(args)
        return True, None
    except Exception as exc:
        return False, f"schema_validation_failed:{exc}"


def build_approval_payload(node: Any, tool_name: str, *, max_chars: int | None = None) -> dict[str, Any] | None:
    """Build the canonical, deterministic approval request payload for a DAG node.

    Shared by BOTH graph tool nodes (issuing approvals) and `app/graph/approval.py`
    (verifying resolutions) so `source_ids` and browse limits can never drift.
    """
    canonical = CANONICAL_TOOL_ALIASES.get(tool_name, tool_name)
    query = getattr(node, "query", "")
    if canonical == "browse_webpage":
        effective_chars = int(max_chars) if max_chars is not None else 2000
        return {"url": query, "max_chars": effective_chars}
    if canonical == "knowledge_base_search":
        payload: dict[str, Any] = {"query": query, "top_k": 10}
        source_ids = list(getattr(node, "source_ids", None) or [])
        if source_ids:
            payload["source_ids"] = [str(item) for item in source_ids]
        return payload
    if canonical == "duckduckgo_search":
        return {"query": query}
    return None


def compute_action_digest(
    *,
    session_id: str,
    node_id: str,
    tool_name: str,
    request_payload: dict[str, Any],
    task_revision: int = 0,
    auth_version: int = 1,
    policy_version: str = "v1",
) -> str:
    """Compute a 3-tuple bound SHA-256 action digest (A2AB-06 / SEC-06)."""
    canonical = json.dumps(
        {
            "session_id": str(session_id),
            "node_id": str(node_id),
            "tool_name": str(tool_name),
            "request_payload": request_payload,
            "task_revision": int(task_revision),
            "auth_version": int(auth_version),
            "policy_version": str(policy_version),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_approval_summary(
    *,
    node_id: str,
    tool_name: str,
    request_payload: dict[str, Any],
    reason: str,
    risk_level: str = "high",
) -> dict[str, Any]:
    """Server-rendered, redacted summary for human approval UI (A2AB-06 / A2AB-08)."""
    from app.disclosure import projection, redact_text

    safe_payload = projection(request_payload)
    target = safe_payload.get("url") or safe_payload.get("query") or safe_payload.get("server_id") or node_id
    summary_text = redact_text(f"{tool_name} ({node_id}): {str(target)[:240]}")
    return {
        "schema_version": "adrs-approval-summary-v1",
        "node_id": str(node_id),
        "tool_name": str(tool_name),
        "risk_level": str(risk_level),
        "reason": redact_text(str(reason or "action_requires_approval"))[:240],
        "summary": summary_text,
        "redacted_args": safe_payload,
    }


__all__ = [
    "BrowseWebpageInput",
    "CANONICAL_TOOL_ALIASES",
    "KnowledgeBaseSearchInput",
    "ToolResultEnvelope",
    "WebSearchInput",
    "build_approval_payload",
    "compute_action_digest",
    "render_approval_summary",
    "validate_aci_input",
]
