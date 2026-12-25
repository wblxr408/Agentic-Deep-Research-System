"""Browser tools for LangChain/LangGraph ACI integration.

Delegates to `BrowserAgent.open_and_browse()` over `PublicBrowserGateway`
without mutating global event loops via `nest_asyncio`.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging

from langchain_core.tools import tool

from app.tools.contracts import BrowseWebpageInput, ToolResultEnvelope
from app.workflow_errors import ExecutionControlSignal, classify_error_category, is_retryable_error_category

logger = logging.getLogger(__name__)


async def _browse_async(url: str, max_chars: int, extraction_level: str = "deep") -> ToolResultEnvelope:
    from app.agents.browser import BrowserAgent

    agent = BrowserAgent()
    try:
        result = await agent.open_and_browse(
            query_or_url=url,
            user_query=url,
            extraction_level=extraction_level,
            max_chars=max_chars,
        )
        if result.error_message:
            category = classify_error_category(result.error_message)
            retryable = is_retryable_error_category(category)
            return ToolResultEnvelope(
                tool_name="browse_webpage",
                status="retryable_error" if retryable else "terminal_error",
                error_category=category,
                error_message=result.error_message,
                retryable=retryable,
                recovery_hint="Retry on transient timeout/5xx, or pick another public HTTPS source.",
                provenance={"requested_url": url, "channel_attempts": getattr(agent, "last_channel_attempts", [])},
            )
        content = (result.extracted_content or "").strip()
        if not content:
            return ToolResultEnvelope(
                tool_name="browse_webpage",
                status="empty",
                items=[],
                result_count=0,
                empty_reason="empty_content",
                recovery_hint="Target page yielded no extractable text; try an alternate URL or PDF link.",
                provenance={"requested_url": url, "final_url": result.url},
            )
        return ToolResultEnvelope(
            tool_name="browse_webpage",
            status="success",
            items=[result.model_dump()],
            result_count=1,
            provenance={"requested_url": url, "final_url": result.url, "acquisition": result.acquisition},
        )
    except ExecutionControlSignal:
        raise
    except Exception as exc:
        category = classify_error_category(exc)
        retryable = is_retryable_error_category(category)
        logger.error("Async browse error for %s (%s): %s", url, category, exc)
        return ToolResultEnvelope(
            tool_name="browse_webpage",
            status="retryable_error" if retryable else "terminal_error",
            error_category=category,
            error_message=str(exc),
            retryable=retryable,
            recovery_hint="Retry on transient network/timeout error; verify public HTTPS URL on domain_blocked.",
            provenance={"requested_url": url},
        )
    finally:
        await agent._cleanup_browser()


def _run_coro_safely(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


@tool
def browse_webpage(url: str, max_chars: int = 8000) -> str:
    """Browse a public HTTPS webpage via PublicBrowserGateway and extract structured text.

    Args:
        url: Public HTTPS URL to browse (read-only GET/HEAD, SSRF-protected).
        max_chars: Maximum characters to extract (200-160000, default 8000).

    Returns:
        Structured JSON ToolResultEnvelope distinguishing extracted content, empty page, and typed errors.
    """
    try:
        validated = BrowseWebpageInput.model_validate({"url": url, "max_chars": max_chars})
    except Exception as exc:
        return ToolResultEnvelope(
            tool_name="browse_webpage",
            status="terminal_error",
            error_category="schema_validation",
            error_message=str(exc),
            retryable=False,
            recovery_hint="Provide a valid public HTTPS URL and max_chars in [200, 160000].",
        ).to_json()

    envelope = _run_coro_safely(
        _browse_async(str(validated.url), validated.max_chars, validated.extraction_level)
    )
    return envelope.to_json()


def get_browser_tools():
    """Return all browser tools for LangGraph."""
    return [browse_webpage]
