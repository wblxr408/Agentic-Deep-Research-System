"""
Agent Tracer: instruments the research workflow with observability events.

Provides structured logging, ordered SSE publication (no GC-dropped tasks),
and WORM SHA-256 hash-chain audit integrity (A2AB-18 / SEC-18).
"""

from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import json
import logging
import time
from enum import Enum
from typing import Any
from uuid import uuid4

from app.core.time import utc_now_naive
from app.observability.sse_manager import get_sse_manager

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64
_HASH_CANONICAL_EXCLUDE = frozenset({"event_hash"})
_MAX_PENDING_TRACE_QUEUE = 512


def compute_event_hash(prev_hash: str, fields: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hash chaining prev_hash to canonical event fields (A2AB-18)."""
    canonical_fields = {k: v for k, v in fields.items() if k not in _HASH_CANONICAL_EXCLUDE}
    serialized = json.dumps(
        canonical_fields,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    digest_input = f"{prev_hash}|{serialized}".encode("utf-8")
    return hashlib.sha256(digest_input).hexdigest()


def verify_audit_chain(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministically verify a WORM hash-chained sequence of trace/audit events (A2AB-18)."""
    expected_prev = GENESIS_HASH
    for idx, item in enumerate(events):
        if not isinstance(item, dict):
            return {"valid": False, "checked": idx + 1, "broken_at": idx, "reason": "non_mapping_event"}
        expected_seq = idx + 1
        seq = item.get("seq")
        if seq is not None and seq != expected_seq:
            return {"valid": False, "checked": idx + 1, "broken_at": idx, "reason": "sequence_gap_or_reorder"}
        prev_hash = item.get("prev_hash")
        event_hash = item.get("event_hash")
        if prev_hash != expected_prev:
            return {"valid": False, "checked": idx + 1, "broken_at": idx, "reason": "prev_hash_mismatch"}
        recomputed = compute_event_hash(expected_prev, item)
        if not isinstance(event_hash, str) or event_hash != recomputed:
            return {"valid": False, "checked": idx + 1, "broken_at": idx, "reason": "event_hash_tampered"}
        expected_prev = event_hash
    return {"valid": True, "checked": len(events), "broken_at": None, "head_hash": expected_prev}


def publish_live_event(state: dict, event: dict) -> None:
    """Publish from graph worker threads on the owning execution's event loop."""
    from app.execution_control import current_control
    control = current_control()
    if not control or str(state.get("task_id")) != control.binding["session_id"]:
        return
    control.publish_trace(event)


class EventType(str, Enum):
    """Standard event types for agent tracing."""
    AGENT_START = "agent_start"
    AGENT_COMPLETE = "agent_complete"
    AGENT_END = "agent_end"  # backward compat
    THOUGHT = "thought"
    TOOL_CALL = "tool_call"
    TOOL_START = "tool_start"
    TOOL_COMPLETE = "tool_complete"
    TOOL_ERROR = "tool_error"
    TOOL_RESULT = "tool_result"
    STATE_UPDATE = "state_update"
    REFLECTION = "reflection"
    REPLAN_DIFF = "replan_diff"
    REPORT_CHUNK = "report_chunk"
    REPORT_DRAFT_CHUNK = "report_draft_chunk"
    REPORT_CITATION = "report_citation"
    WORKFLOW_ERROR = "workflow_error"
    DONE = "done"


def emit_event(
    state: dict,
    event_type: EventType,
    agent: str,
    content: str,
    *,
    parent_span_id: str | None = None,
) -> None:
    """
    Emit an event to the agent_trace in state with WORM hash-chain integrity fields (A2AB-18).

    This is a convenience function that creates an AgentEvent and appends it
    to state["agent_trace"]. Used by compiler.py nodes.
    """
    from app.graph.state import AgentEvent

    event = AgentEvent(
        agent=agent,
        event_type=event_type.value,
        content=content,
    )
    value = event.model_dump()
    trace = state.setdefault("agent_trace", [])
    prev_entry = trace[-1] if trace and isinstance(trace[-1], dict) else None
    prev_hash = str(prev_entry.get("event_hash") or GENESIS_HASH) if prev_entry else GENESIS_HASH
    seq = len(trace) + 1
    chain_id = str(state.get("task_id") or "default")
    span_id = uuid4().hex[:16]
    resolved_parent = parent_span_id or (prev_entry.get("span_id") if prev_entry else None)
    value.update(
        seq=seq,
        chain_id=chain_id,
        span_id=span_id,
        parent_span_id=resolved_parent,
        prev_hash=prev_hash,
    )
    value["event_hash"] = compute_event_hash(prev_hash, value)
    trace.append(value)
    publish_live_event(state, value)


class AgentTracer:
    """
    Traces agent execution and emits events to SSE and structured logs.

    Events are chained with WORM SHA-256 hashes (A2AB-18) and drained sequentially
    through strong-referenced tasks so SSE delivery preserves strict order without GC drops.
    """

    def __init__(
        self,
        session_id: str,
        agent: str,
        enabled: bool = True,
        parent_span_id: str | None = None,
    ):
        self.session_id = session_id
        self.agent = agent
        self.enabled = enabled
        self.start_time: float | None = None
        self._sse = get_sse_manager() if enabled else None
        self._chain_seq = 0
        self._prev_hash = GENESIS_HASH
        self._last_span_id = parent_span_id
        self._pending_events: deque[tuple[str, dict[str, Any]]] = deque(maxlen=_MAX_PENDING_TRACE_QUEUE)
        self._drain_task: asyncio.Task[Any] | None = None
        self._tracked_tasks: set[asyncio.Task[Any]] = set()

    def start(self) -> None:
        """Mark the start of an agent's execution."""
        self.start_time = time.time()
        self._emit(EventType.AGENT_START, {"agent": self.agent})

    def thought(self, content: str) -> None:
        """Record an LLM thought/reasoning step."""
        self._emit(EventType.THOUGHT, {
            "agent": self.agent,
            "content": content,
            "timestamp": utc_now_naive().isoformat(),
        })

    def tool_call(self, tool_name: str, args: dict[str, Any]) -> str:
        """Record a tool call and return a call ID."""
        call_id = str(uuid4())[:12]
        self._emit(EventType.TOOL_CALL, {
            "call_id": call_id,
            "tool": tool_name,
            "args": args,
            "agent": self.agent,
        })
        return call_id

    def tool_result(
        self,
        call_id: str,
        status: str,
        result: Any,
        duration_ms: int | None = None,
    ) -> None:
        """Record the result of a tool call."""
        elapsed = int((time.time() - self.start_time) * 1000) if self.start_time else 0
        self._emit(EventType.TOOL_RESULT, {
            "call_id": call_id,
            "status": status,
            "agent": self.agent,
            "duration_ms": duration_ms or elapsed,
            "result_summary": str(result)[:200] if result else "",
        })

    def tool_error(
        self,
        call_id: str,
        error: str,
        retry_count: int = 0,
    ) -> None:
        """Record a tool call error."""
        self._emit(EventType.TOOL_ERROR, {
            "call_id": call_id,
            "error": error,
            "retry_count": retry_count,
            "agent": self.agent,
        })

    def state_update(self, step_index: int, status: str, details: str = "") -> None:
        """Record a workflow state update."""
        self._emit(EventType.STATE_UPDATE, {
            "step_index": step_index,
            "status": status,
            "details": details,
        })

    def reflection_result(
        self,
        confidence: float,
        hallucination_count: int,
        needs_revision: bool,
    ) -> None:
        """Record a reflection result."""
        self._emit(EventType.REFLECTION, {
            "confidence": confidence,
            "hallucination_count": hallucination_count,
            "needs_revision": needs_revision,
        })

    def report_chunk(self, chunk: str, is_partial: bool = True) -> None:
        """Record a report content chunk."""
        self._emit(EventType.REPORT_CHUNK, {
            "chunk": chunk,
            "is_partial": is_partial,
        })

    def report_citation(self, citation_id: str, source: str) -> None:
        """Record a citation added to the report."""
        self._emit(EventType.REPORT_CITATION, {
            "citation_id": citation_id,
            "source": source,
        })

    def error(self, error_type: str, message: str, recoverable: bool = True) -> None:
        """Record an error."""
        self._emit(EventType.WORKFLOW_ERROR, {
            "error_type": error_type,
            "message": message,
            "recoverable": recoverable,
            "agent": self.agent,
        })

    def end(self, summary: str = "") -> None:
        """Mark the end of an agent's execution."""
        duration_ms = int((time.time() - self.start_time) * 1000) if self.start_time else 0
        self._emit(EventType.AGENT_END, {
            "agent": self.agent,
            "duration_ms": duration_ms,
            "summary": summary,
        })

    async def _drain_sse_queue(self) -> None:
        assert self._sse is not None
        while self._pending_events:
            event_type_val, payload = self._pending_events.popleft()
            persist = event_type_val != EventType.REPORT_DRAFT_CHUNK.value
            try:
                await self._sse.publish(self.session_id, event_type_val, payload, persist=persist)
            except Exception:
                logger.debug("AgentTracer SSE publish failed for session %s", self.session_id, exc_info=True)

    def _on_drain_done(self, task: asyncio.Task[Any]) -> None:
        self._tracked_tasks.discard(task)
        if self._drain_task is task:
            self._drain_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.debug("AgentTracer drain task exited with error: %s", type(exc).__name__)
        # If more events arrived right as the drain finished, kick off another drain pass.
        if self._pending_events and self._sse is not None:
            try:
                loop = asyncio.get_running_loop()
                self._schedule_drain(loop)
            except RuntimeError:
                pass

    def _schedule_drain(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._drain_task is not None and not self._drain_task.done():
            return
        task = loop.create_task(self._drain_sse_queue(), name=f"adrs-trace-drain-{self.session_id[:8]}")
        self._drain_task = task
        self._tracked_tasks.add(task)
        task.add_done_callback(self._on_drain_done)

    def _emit(self, event_type: EventType, data: dict[str, Any]) -> None:
        """Emit a hash-chained event to logs and ordered SSE publication."""
        if not self.enabled:
            return
        from app.disclosure import projection
        data = projection(data)
        if not isinstance(data, dict):
            data = {"value": data}

        self._chain_seq += 1
        span_id = uuid4().hex[:16]
        prev_hash = self._prev_hash
        chained_payload = {
            **data,
            "seq": self._chain_seq,
            "chain_id": str(self.session_id),
            "span_id": span_id,
            "parent_span_id": self._last_span_id,
            "prev_hash": prev_hash,
        }
        event_hash = compute_event_hash(prev_hash, {**chained_payload, "event_type": event_type.value, "agent": self.agent})
        chained_payload["event_hash"] = event_hash
        self._prev_hash = event_hash
        self._last_span_id = span_id

        # Structured log
        logger.info(
            f"[{self.agent}] {event_type.value}",
            extra={
                "session_id": self.session_id,
                "agent": self.agent,
                "event_type": event_type.value,
                **chained_payload,
            },
        )

        # Ordered SSE publish with strong task reference (prevents GC drops & out-of-order delivery)
        if self._sse:
            self._pending_events.append((event_type.value, chained_payload))
            try:
                loop = asyncio.get_running_loop()
                self._schedule_drain(loop)
            except RuntimeError:
                # No event loop running - drop queued SSE emission cleanly
                self._pending_events.clear()
