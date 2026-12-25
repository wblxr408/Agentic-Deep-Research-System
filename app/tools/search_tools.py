"""Search tools for LangChain/LangGraph ACI integration."""
from __future__ import annotations

import logging

from langchain_core.tools import tool

from app.tools.contracts import ToolResultEnvelope, WebSearchInput
from app.workflow_errors import ExecutionControlSignal, classify_error_category, is_retryable_error_category

logger = logging.getLogger(__name__)


def _run_web_search(query: str, limit: int = 10) -> str:
    try:
        validated = WebSearchInput.model_validate({"query": query, "limit": limit})
    except Exception as exc:
        return ToolResultEnvelope(
            tool_name="web_search",
            status="terminal_error",
            error_category="schema_validation",
            error_message=str(exc),
            retryable=False,
            recovery_hint="Provide a non-empty search query (2-2048 chars) without control characters.",
        ).to_json()

    try:
        from app.agents.search import SearchAgent

        agent = SearchAgent()
        results = [
            result.model_dump()
            for result in agent.execute_search(validated.query, limit=validated.limit)
        ]
        if not results:
            return ToolResultEnvelope(
                tool_name="web_search",
                status="empty",
                items=[],
                result_count=0,
                empty_reason="no_search_results",
                recovery_hint="Broaden or rephrase search keywords, or switch to an academic/platform channel.",
                provenance={"channel_attempts": getattr(agent, "last_channel_attempts", [])},
            ).to_json()
        return ToolResultEnvelope(
            tool_name="web_search",
            status="success",
            items=results,
            result_count=len(results),
            provenance={"channel_attempts": getattr(agent, "last_channel_attempts", [])},
        ).to_json()
    except ExecutionControlSignal:
        raise
    except Exception as exc:
        category = classify_error_category(exc)
        retryable = is_retryable_error_category(category)
        logger.error("Web search error (%s): %s", category, exc)
        return ToolResultEnvelope(
            tool_name="web_search",
            status="retryable_error" if retryable else "terminal_error",
            error_category=category,
            error_message=str(exc),
            retryable=retryable,
            recovery_hint="Retry with backoff on transient upstream failures, or adjust query/channel.",
        ).to_json()


@tool
def web_search(query: str, limit: int = 10) -> str:
    """Search public web sources and return a structured ACI ToolResultEnvelope JSON.

    Args:
        query: Search keywords (2-2048 characters).
        limit: Maximum number of results to return (1-100, default 10).

    Returns:
        Structured JSON ToolResultEnvelope distinguishing success, explicit empty, and typed errors.
    """
    return _run_web_search(query, limit=limit)


@tool
def duckduckgo_search(query: str) -> str:
    """Backward-compatible alias for `web_search` returning structured ACI ToolResultEnvelope JSON.

    Args:
        query: The search query (2-2048 characters; use Chinese for Chinese sources).

    Returns:
        Structured JSON ToolResultEnvelope with search leads, empty reason, or typed error.
    """
    return _run_web_search(query, limit=10)


def get_search_tools():
    """Return all search tools for LangGraph."""
    return [web_search, duckduckgo_search]
