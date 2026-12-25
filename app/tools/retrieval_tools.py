"""Retrieval tools for LangChain/LangGraph ACI integration."""
from __future__ import annotations

from contextvars import ContextVar
import logging
from typing import Literal

from langchain_core.tools import tool

from app.tools.contracts import KnowledgeBaseSearchInput, ToolResultEnvelope
from app.workflow_errors import ExecutionControlSignal, classify_error_category, is_retryable_error_category

logger = logging.getLogger(__name__)
_retrieval_owner_id: ContextVar[str | None] = ContextVar("retrieval_owner_id", default=None)
_retrieval_session_id: ContextVar[str | None] = ContextVar("retrieval_session_id", default=None)
_retrieval_corpus: ContextVar[dict | None] = ContextVar("retrieval_corpus", default=None)


@tool
def knowledge_base_search(
    query: str,
    top_k: int = 5,
    group: str | None = None,
    context_mode: Literal["source_preference", "matched", "parent"] = "source_preference",
    source_ids: list[str] | None = None,
) -> str:
    """Search the owner's internal knowledge base for relevant document chunks.

    Args:
        query: The search query (2-2048 characters).
        top_k: Number of top results to return (1-10, default 5).
        group: Optional source group name.
        context_mode: Saved preference, matched span, or bounded parent context.
        source_ids: At most two explicitly frozen task source UUIDs.

    Returns:
        Structured JSON ToolResultEnvelope distinguishing matched chunks, empty result, and errors.
    """
    owner_id = _retrieval_owner_id.get()
    if not owner_id:
        return ToolResultEnvelope(
            tool_name="knowledge_base_search",
            status="terminal_error",
            error_category="permission_denied",
            error_message="owner_scope_required",
            retryable=False,
            recovery_hint="Bind an authenticated owner scope via get_retrieval_tools(owner_id).",
        ).to_json()

    if not 1 <= top_k <= 10:
        return ToolResultEnvelope(
            tool_name="knowledge_base_search",
            status="terminal_error",
            error_category="schema_validation",
            error_message="top_k_must_be_between_1_and_10",
            retryable=False,
            recovery_hint="Pass top_k between 1 and 10.",
        ).to_json()

    try:
        validated = KnowledgeBaseSearchInput.model_validate({
            "query": query,
            "top_k": top_k,
            "group": group,
            "context_mode": context_mode,
            "source_ids": source_ids,
        })
    except Exception as exc:
        return ToolResultEnvelope(
            tool_name="knowledge_base_search",
            status="terminal_error",
            error_category="schema_validation",
            error_message=str(exc),
            retryable=False,
            recovery_hint="Ensure query is 2-2048 chars and source_ids has at most 2 unique UUIDs.",
        ).to_json()

    normalized_source_ids = [str(item) for item in validated.source_ids] if validated.source_ids else None
    if normalized_source_ids and validated.top_k < len(normalized_source_ids):
        return ToolResultEnvelope(
            tool_name="knowledge_base_search",
            status="terminal_error",
            error_category="schema_validation",
            error_message="source_read_result_limit_smaller_than_explicit_batch",
            retryable=False,
            recovery_hint="Increase top_k to at least len(source_ids).",
        ).to_json()

    try:
        from app.agents.rag import RAGAgent
        from app.graph.state import PlanStep

        step = PlanStep(
            description=f"Knowledge base search: {validated.query}",
            assigned_agent="rag",
            target_query=validated.query,
        )
        agent = RAGAgent()
        results = agent.execute(
            [step],
            validated.query,
            group=validated.group,
            owner_id=owner_id,
            context_mode=validated.context_mode,
            session_id=_retrieval_session_id.get(),
            source_ids=normalized_source_ids,
            corpus_membership=_retrieval_corpus.get(),
        )

        output = []
        for r in results[: validated.top_k]:
            metadata = dict(r.metadata)
            if normalized_source_ids and len(r.content) > 4000:
                metadata["retained_source"] = {
                    **metadata.get("retained_source", {}),
                    "coverage": "retained_source_excerpt",
                    "truncated": True,
                    "complete_retained_artifact": False,
                }
            output.append({
                "chunk_id": r.chunk_id,
                "content": r.content[:4000],
                "metadata": metadata,
                "rerank_score": r.rerank_score,
                "source": (r.metadata.get("title") or r.metadata.get("source_name") or "Unknown") if r.metadata else "Unknown",
                "content_truncated": len(r.content) > 4000,
            })

        if not output:
            return ToolResultEnvelope(
                tool_name="knowledge_base_search",
                status="empty",
                items=[],
                result_count=0,
                empty_reason="no_matching_chunks",
                recovery_hint="Try broader query terms, verify group filter, or supplement with public web search.",
                provenance={"group": validated.group, "source_ids": normalized_source_ids},
            ).to_json()

        return ToolResultEnvelope(
            tool_name="knowledge_base_search",
            status="success",
            items=output,
            result_count=len(output),
            provenance={"group": validated.group, "source_ids": normalized_source_ids},
        ).to_json()
    except ExecutionControlSignal:
        raise
    except Exception as exc:
        category = classify_error_category(exc)
        retryable = is_retryable_error_category(category)
        logger.error("Knowledge base search error (%s): %s", category, exc)
        return ToolResultEnvelope(
            tool_name="knowledge_base_search",
            status="retryable_error" if retryable else "terminal_error",
            error_category=category,
            error_message=str(exc),
            retryable=retryable,
            recovery_hint="Retry on transient DB/embedding failures; verify owner scope on permission errors.",
        ).to_json()


def get_retrieval_tools(owner_id: str, session_id: str | None = None, corpus_membership: dict | None = None):
    """Return tools bound to a server-derived owner, never an LLM argument."""

    @tool
    def scoped_knowledge_base_search(
        query: str,
        top_k: int = 5,
        group: str | None = None,
        context_mode: Literal["source_preference", "matched", "parent"] = "source_preference",
        source_ids: list[str] | None = None,
    ) -> str:
        """Search the authenticated owner's internal knowledge base within the frozen task scope.

        Args:
            query: Search keywords (2-2048 characters).
            top_k: Number of chunks to return (1-10, default 5).
            group: Optional source group filter.
            context_mode: Saved preference, matched span, or bounded parent context.
            source_ids: At most two explicitly frozen task source UUIDs.

        Returns:
            Structured JSON ToolResultEnvelope with retrieved chunks, empty reason, or typed error.
        """
        token = _retrieval_owner_id.set(owner_id)
        session_token = _retrieval_session_id.set(session_id)
        corpus_token = _retrieval_corpus.set(corpus_membership)
        try:
            return knowledge_base_search.invoke({
                "query": query,
                "top_k": top_k,
                "group": group,
                "context_mode": context_mode,
                "source_ids": source_ids,
            })
        finally:
            _retrieval_owner_id.reset(token)
            _retrieval_session_id.reset(session_token)
            _retrieval_corpus.reset(corpus_token)

    return [scoped_knowledge_base_search]
