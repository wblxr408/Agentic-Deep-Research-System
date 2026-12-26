"""Bounded per-subscriber event delivery, PG LISTEN/NOTIFY push, and fail-closed A2AB-04 streaming."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import json
import logging
import time
from typing import Any, AsyncGenerator
from uuid import uuid4

logger = logging.getLogger(__name__)
_UNBOUND = object()

MAX_STREAM_LEASE_SECONDS = 900.0
HEARTBEAT_INTERVAL_SECONDS = 15.0
AUTH_CACHE_TTL_SECONDS = 2.0
MAX_RETAINED_SESSIONS = 1000
TERMINAL_SESSION_TTL_SECONDS = 300.0
IDLE_SESSION_TTL_SECONDS = 1800.0
MAX_CONSECUTIVE_DROPS = 500
_TERMINAL_EVENTS = frozenset({"done", "workflow_error"})


@dataclass(frozen=True)
class StreamAccessGrant:
    """Structured authorization decision for SSE streaming with optional field-trimming."""

    allowed: bool
    role: str = "user"
    allow_raw_evidence: bool = True
    allow_debug_trace: bool = True
    principal_id: str | None = None
    token_id: str | None = None


@dataclass(eq=False)
class _SubscriberSlot:
    queue: asyncio.Queue[dict[str, Any]]
    consecutive_drops: int = 0
    gap_pending: bool = False
    dead: bool = False


@dataclass(eq=False)
class _ActiveStreamHandle:
    session_id: str
    principal_id: str | None
    token_id: str | None
    revoke_event: asyncio.Event = field(default_factory=asyncio.Event)
    auth_dirty_event: asyncio.Event = field(default_factory=asyncio.Event)
    revoke_reason: str = ""


def _coerce_grant(result: Any) -> StreamAccessGrant:
    if isinstance(result, StreamAccessGrant):
        return result
    if isinstance(result, dict):
        return StreamAccessGrant(
            allowed=bool(result.get("allowed", False)),
            role=str(result.get("role", "user")),
            allow_raw_evidence=bool(result.get("allow_raw_evidence", False)),
            allow_debug_trace=bool(result.get("allow_debug_trace", False)),
            principal_id=result.get("principal_id"),
            token_id=result.get("token_id"),
        )
    return StreamAccessGrant(allowed=result is True, allow_debug_trace=False, allow_raw_evidence=False)


def _sanitize_event_payload(event_type: str, data: Any, grant: StreamAccessGrant) -> dict[str, Any]:
    payload = data if isinstance(data, dict) else {"value": data}
    if not grant.allowed:
        return {}
    restricted = set()
    if not grant.allow_debug_trace:
        if event_type in {"thought", "agent_thought", "debug", "raw_trace"}:
            return {"redacted": True, "reason": "debug_trace_restricted"}
        restricted.update({"thought", "reasoning", "rawprompt", "systemprompt", "stderr",
                           "traceback", "stack", "debug", "rawtrace", "agenttrace", "rawresponse",
                           "debugtrace", "chainofthought", "reasoningcontent", "debugpayload"})
    if not grant.allow_raw_evidence:
        restricted.update({"rawevidence", "rawtext", "sourcecontent", "originaltext", "rawcontent",
                           "extractedevidence", "snippet", "excerpt", "excerpts", "quote", "sourceexcerpt",
                           "collectedevidence", "tooloutput", "sourcetext", "evidence", "evidencetext",
                           "evidencecontent", "rawexcerpt", "rawexcerpts", "extractedcontent"})
        if event_type in {"evidence", "raw_evidence", "source_content"}:
            return {"redacted": True, "reason": "evidence_restricted"}

    def trim(value, depth=0):
        if depth > 48:
            return None
        if isinstance(value, dict):
            return {key: trim(item, depth+1) for key, item in value.items()
                    if "".join(c for c in str(key).casefold() if c.isalnum()) not in restricted}
        if isinstance(value, (tuple, list)):
            return [trim(item, depth+1) for item in value]
        return value

    try:
        from app.security.dlp import redact_event
        projected = redact_event({"type": event_type, "data": trim(payload)},
                                 allow_debug_trace=grant.allow_debug_trace,
                                 allow_raw_evidence=grant.allow_raw_evidence)
        if isinstance(projected.get("data"), dict):
            return projected["data"]
    except Exception:
        logger.warning("SSE payload projection failed")
    return {"redacted": True}


async def _internal_wait_authorize() -> StreamAccessGrant:
    """Explicit internal non-HTTP grant used solely by in-process wait_for_completion()."""
    return StreamAccessGrant(allowed=True, role="internal")


class SSEManager:
    def __init__(self) -> None:
        self._sessions: dict[str, set[_SubscriberSlot]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._events_per_session: dict[str, deque[dict[str, Any]]] = {}
        self._sequence: dict[str, int] = {}
        self._max_history = 500
        self._epochs: dict[str, str] = {}
        self._last_activity: dict[str, float] = {}
        self._terminal_at: dict[str, float] = {}
        self._last_eviction: float = 0.0
        self._active_streams: set[_ActiveStreamHandle] = set()
        self._creation_lock_pair: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None
        self._bus_wired = False

    def _get_creation_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._creation_lock_pair is None or self._creation_lock_pair[0] is not loop:
            self._creation_lock_pair = (loop, asyncio.Lock())
        return self._creation_lock_pair[1]

    def _ensure_revocation_listener(self) -> None:
        if self._bus_wired:
            return
        try:
            from app.db.connection import get_wakeup_bus
            bus = get_wakeup_bus()
            bus.subscribe("adrs_auth_revoked", self._on_db_revocation)
            self._bus_wired = True
        except Exception:
            pass

    def _on_db_revocation(self, _channel: str, payload: str) -> None:
        principal_id = None
        session_id = None
        token_id = None
        reason = "authorization_revoked"
        text = (payload or "").strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    principal_id = parsed.get("principal_id")
                    session_id = parsed.get("session_id")
                    token_id = parsed.get("token_id") or parsed.get("token_hash_prefix") or parsed.get("token_prefix")
                    reason = str(parsed.get("reason") or reason)
            except ValueError:
                pass
        elif text:
            principal_id = text
        self.notify_revocation(
            principal_id=principal_id,
            session_id=session_id,
            token_id=token_id,
            reason=reason,
        )

    def notify_revocation(
        self,
        *,
        principal_id: str | None = None,
        session_id: str | None = None,
        token_id: str | None = None,
        reason: str = "authorization_revoked",
    ) -> int:
        """Immediately wake and close matching active SSE streams on credential revocation (A2AB-04)."""
        signaled = 0
        for handle in list(self._active_streams):
            matches = True
            if principal_id is not None and handle.principal_id is not None and handle.principal_id != str(principal_id):
                matches = False
            if session_id is not None and handle.session_id != str(session_id):
                matches = False
            if token_id is not None and handle.token_id != str(token_id):
                matches = False
            if matches:
                handle.revoke_reason = reason
                handle.auth_dirty_event.set()
                handle.revoke_event.set()
                signaled += 1
        if signaled:
            logger.warning(
                "SSE active revocation signaled %d stream(s) (principal=%s session=%s reason=%s)",
                signaled,
                principal_id,
                session_id,
                reason,
            )
        return signaled

    def _maybe_evict_sessions(self, *, force: bool = False) -> int:
        now = time.monotonic()
        if not force and now - self._last_eviction < 30.0 and len(self._sessions) <= MAX_RETAINED_SESSIONS:
            return 0
        self._last_eviction = now
        evicted = 0
        for sid in list(self._sessions):
            if self._sessions.get(sid):
                continue
            term_ts = self._terminal_at.get(sid)
            last_ts = self._last_activity.get(sid, 0.0)
            if (term_ts is not None and now - term_ts >= TERMINAL_SESSION_TTL_SECONDS) or (
                now - last_ts >= IDLE_SESSION_TTL_SECONDS
            ):
                self.close_session(sid)
                evicted += 1
        if len(self._sessions) > MAX_RETAINED_SESSIONS:
            idle_candidates = [
                (self._last_activity.get(sid, 0.0), sid)
                for sid, subs in self._sessions.items()
                if not subs
            ]
            idle_candidates.sort()
            excess = len(self._sessions) - MAX_RETAINED_SESSIONS
            for _, sid in idle_candidates[:excess]:
                self.close_session(sid)
                evicted += 1
        return evicted

    async def _ensure_session(self, session_id: str) -> None:
        self._maybe_evict_sessions()
        if session_id in self._sessions:
            self._last_activity[session_id] = time.monotonic()
            return
        async with self._get_creation_lock():
            if session_id not in self._sessions:
                self._sessions[session_id] = set()
                self._locks[session_id] = asyncio.Lock()
                self._events_per_session[session_id] = deque(maxlen=self._max_history)
                self._sequence[session_id] = 0
                self._epochs[session_id] = uuid4().hex
                self._last_activity[session_id] = time.monotonic()

    async def publish(
        self,
        session_id: str,
        event_type: str,
        data: dict[str, Any],
        *,
        persist: bool = True,
    ) -> None:
        from app.execution_control import current_control
        control = current_control()
        if control and control.binding["session_id"] == str(session_id):
            async with control.publication_gate(terminal=event_type in _TERMINAL_EVENTS) as allowed:
                if allowed:
                    await self._publish(
                        session_id,
                        event_type,
                        {**data, "execution_id": control.binding["execution_id"]},
                        persist=persist,
                    )
        else:
            await self._publish(session_id, event_type, data, persist=persist)

    async def _publish(
        self,
        session_id: str,
        event_type: str,
        data: dict[str, Any],
        *,
        persist: bool = True,
    ) -> None:
        from app.disclosure import projection
        data = projection(data)
        if persist and data.get("execution_id"):
            from app.research_jobs import retain_event
            retained = await retain_event(str(session_id), str(data["execution_id"]), event_type, data)
            if retained is None:
                return
            try:
                from app.db.connection import notify_db_channel
                from app.execution_control import current_publication_connection
                await notify_db_channel(current_publication_connection(), "adrs_sse_events", str(session_id))
            except Exception:
                pass
        await self._ensure_session(session_id)
        now = time.monotonic()
        self._last_activity[session_id] = now
        if event_type in _TERMINAL_EVENTS:
            self._terminal_at[session_id] = now
        async with self._locks[session_id]:
            sequence = self._sequence[session_id] + 1
            self._sequence[session_id] = sequence
            event = {
                "type": event_type,
                "data": data,
                "sequence": sequence,
                "id": f"{self._epochs[session_id]}:{sequence}",
            }
            self._events_per_session[session_id].append(event)
            dead_slots: list[_SubscriberSlot] = []
            for slot in self._sessions[session_id]:
                queue = slot.queue
                delivery = event
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                    slot.consecutive_drops += 1
                    slot.gap_pending = True
                    if slot.consecutive_drops > MAX_CONSECUTIVE_DROPS:
                        slot.dead = True
                        dead_slots.append(slot)
                        continue
                else:
                    slot.consecutive_drops = 0
                if slot.gap_pending:
                    delivery = {
                        **event,
                        "data": {**data, "delivery_gap": True, "recovery": "reload_saved_research"},
                    }
                    slot.gap_pending = False
                try:
                    queue.put_nowait(delivery)
                except asyncio.QueueFull:
                    slot.consecutive_drops += 1
            for slot in dead_slots:
                self._sessions[session_id].discard(slot)

    async def stream(
        self,
        session_id: str,
        *,
        authorize: Any = None,
        execution_id: Any = _UNBOUND,
        last_event_id: str | None = None,
        principal_id: str | None = None,
        token_id: str | None = None,
        lease_seconds: float = MAX_STREAM_LEASE_SECONDS,
    ) -> AsyncGenerator[dict[str, Any], None]:
        # A2AB-04 fail-closed default: callers MUST supply an explicit authorization callback.
        if authorize is None:
            raise ValueError("sse_authorization_required")
        self._ensure_revocation_listener()

        effective_lease = max(1.0, float(lease_seconds))
        lease_deadline = time.monotonic() + effective_lease
        handle = _ActiveStreamHandle(
            session_id=str(session_id),
            principal_id=str(principal_id) if principal_id is not None else None,
            token_id=str(token_id) if token_id is not None else None,
        )
        self._active_streams.add(handle)

        cached_grant: StreamAccessGrant | None = None
        cached_at = 0.0

        async def check_grant(*, force: bool = False) -> StreamAccessGrant | None:
            nonlocal cached_grant, cached_at
            if handle.revoke_event.is_set():
                return None
            now = time.monotonic()
            if (
                not force
                and cached_grant is not None
                and cached_grant.allowed
                and not handle.auth_dirty_event.is_set()
                and (now - cached_at) < AUTH_CACHE_TTL_SECONDS
            ):
                return cached_grant
            handle.auth_dirty_event.clear()
            try:
                raw = authorize()
                resolved = await raw if asyncio.iscoroutine(raw) else raw
                grant = _coerce_grant(resolved)
            except Exception:
                logger.warning("SSE authorization unavailable; closing connection for session %s", session_id)
                return None
            if grant.principal_id and handle.principal_id is None:
                handle.principal_id = str(grant.principal_id)
            if grant.token_id and handle.token_id is None:
                handle.token_id = str(grant.token_id)
            cached_grant = grant
            cached_at = now
            return grant if grant.allowed else None

        def revocation_event() -> dict[str, Any]:
            reason = handle.revoke_reason or "authorization_revoked"
            return {
                "event": "workflow_error",
                "data": json.dumps(
                    {"reason": reason, "code": "stream_authorization_revoked", "terminal": True},
                    ensure_ascii=False,
                ),
            }

        def lease_expired_event(current_last_id: str | None) -> dict[str, Any]:
            return {
                "event": "lease_expired",
                "data": json.dumps(
                    {"reason": "lease_expired", "last_event_id": current_last_id},
                    ensure_ascii=False,
                ),
            }

        try:
            grant = await check_grant(force=True)
            if grant is None:
                return

            # ---- Mode 1: Durable DB-backed cross-worker SSE stream ----
            if execution_id is not _UNBOUND and execution_id is not None:
                from app.research_jobs import event_rows
                from app.db.execution_control import decoded
                from app.db.connection import get_wakeup_bus

                cursor = 0
                current_last_id: str | None = last_event_id
                if isinstance(last_event_id, str) and last_event_id.startswith("db:"):
                    value = last_event_id[3:]
                    if value.isdecimal() and len(value) < 20 and int(value) <= 9223372036854775807:
                        cursor = int(value)

                bus = get_wakeup_bus()
                wakeup_event = asyncio.Event()

                def _on_sse_notify(_ch: str, payload: str) -> None:
                    if not payload or payload == str(session_id):
                        wakeup_event.set()

                bus.subscribe("adrs_sse_events", _on_sse_notify)
                bus_connected = False
                try:
                    bus_connected = await bus.ensure_started()
                except Exception:
                    bus_connected = False

                try:
                    yield {
                        "event": "connected",
                        "data": json.dumps({"session_id": session_id, "execution_id": execution_id}),
                    }
                    last_heartbeat = time.monotonic()
                    while True:
                        if handle.revoke_event.is_set():
                            yield revocation_event()
                            return
                        now = time.monotonic()
                        if now >= lease_deadline:
                            yield lease_expired_event(current_last_id)
                            return
                        grant = await check_grant()
                        if grant is None:
                            if handle.revoke_event.is_set():
                                yield revocation_event()
                            return

                        wakeup_event.clear()
                        rows = await event_rows(str(session_id), str(execution_id), cursor)
                        if rows:
                            for row in rows:
                                if handle.revoke_event.is_set():
                                    yield revocation_event()
                                    return
                                grant = await check_grant()
                                if grant is None:
                                    return
                                cursor = row["id"]
                                current_last_id = f"db:{cursor}"
                                ev_type = row["event_type"]
                                payload = _sanitize_event_payload(ev_type, decoded(row["payload"]), grant)
                                yield {
                                    "id": current_last_id,
                                    "event": ev_type,
                                    "data": json.dumps(payload, ensure_ascii=False),
                                }
                            last_heartbeat = time.monotonic()
                            if len(rows) >= 100:
                                await asyncio.sleep(0.02)
                                continue

                        remaining_lease = max(0.05, lease_deadline - time.monotonic())
                        wait_slice = min(
                            HEARTBEAT_INTERVAL_SECONDS if bus_connected else 0.75,
                            remaining_lease,
                        )
                        wake_task = asyncio.create_task(wakeup_event.wait())
                        revoke_task = asyncio.create_task(handle.revoke_event.wait())
                        done, pending = await asyncio.wait(
                            {wake_task, revoke_task},
                            timeout=wait_slice,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for p in pending:
                            p.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)

                        if handle.revoke_event.is_set():
                            yield revocation_event()
                            return
                        if not done and (time.monotonic() - last_heartbeat) >= HEARTBEAT_INTERVAL_SECONDS:
                            yield {"comment": "keep-alive"}
                            last_heartbeat = time.monotonic()
                finally:
                    bus.unsubscribe("adrs_sse_events", _on_sse_notify)
                return

            # ---- Mode 2: In-process bounded queue stream ----
            def matches(event: dict[str, Any]) -> bool:
                return execution_id is _UNBOUND or event["data"].get("execution_id") == execution_id

            def encoded(event: dict[str, Any], active_grant: StreamAccessGrant) -> dict[str, Any]:
                payload = _sanitize_event_payload(event["type"], event["data"], active_grant)
                return {"id": event["id"], "event": event["type"], "data": json.dumps(payload, ensure_ascii=False)}

            await self._ensure_session(session_id)
            cursor: int | None = None
            current_last_id = last_event_id
            if isinstance(last_event_id, str):
                epoch, separator, value = last_event_id.partition(":")
                if separator and epoch == self._epochs[session_id] and value.isdecimal() and len(value) < 20:
                    cursor = int(value)

            slot = _SubscriberSlot(queue=asyncio.Queue(maxsize=100))
            async with self._locks[session_id]:
                # Register and capture replay atomically: no burst duplication/gap.
                history = list(self._events_per_session[session_id])
                self._sessions[session_id].add(slot)

            try:
                yield {
                    "event": "connected",
                    "data": json.dumps({
                        "session_id": session_id,
                        **({"execution_id": execution_id} if execution_id is not _UNBOUND else {}),
                    }),
                }
                if cursor is not None and history and cursor < history[0]["sequence"] - 1:
                    yield {
                        "event": "state_update",
                        "data": json.dumps({"delivery_gap": True, "recovery": "reload_saved_research"}),
                    }
                for event in history:
                    if handle.revoke_event.is_set():
                        yield revocation_event()
                        return
                    grant = await check_grant()
                    if grant is None:
                        return
                    if matches(event) and (cursor is None or event["sequence"] > cursor):
                        current_last_id = event["id"]
                        yield encoded(event, grant)

                last_heartbeat = time.monotonic()
                while session_id in self._sessions and not slot.dead:
                    if handle.revoke_event.is_set():
                        yield revocation_event()
                        return
                    now = time.monotonic()
                    if now >= lease_deadline:
                        yield lease_expired_event(current_last_id)
                        return
                    grant = await check_grant()
                    if grant is None:
                        if handle.revoke_event.is_set():
                            yield revocation_event()
                        return

                    remaining_lease = max(0.05, lease_deadline - time.monotonic())
                    wait_slice = min(HEARTBEAT_INTERVAL_SECONDS, remaining_lease)
                    get_task = asyncio.create_task(slot.queue.get())
                    revoke_task = asyncio.create_task(handle.revoke_event.wait())
                    done, pending = await asyncio.wait(
                        {get_task, revoke_task},
                        timeout=wait_slice,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for p in pending:
                        p.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)

                    if handle.revoke_event.is_set():
                        yield revocation_event()
                        return
                    if get_task in done and not get_task.cancelled():
                        event = get_task.result()
                        grant = await check_grant()
                        if grant is None:
                            if handle.revoke_event.is_set():
                                yield revocation_event()
                            return
                        if matches(event):
                            current_last_id = event["id"]
                            yield encoded(event, grant)
                            last_heartbeat = time.monotonic()
                    elif (time.monotonic() - last_heartbeat) >= HEARTBEAT_INTERVAL_SECONDS:
                        yield {"comment": "keep-alive"}
                        last_heartbeat = time.monotonic()
            except asyncio.CancelledError:
                logger.info("SSE stream cancelled for session %s", session_id)
                raise
            finally:
                subscribers = self._sessions.get(session_id)
                if subscribers is not None:
                    subscribers.discard(slot)
                self._maybe_evict_sessions()
        finally:
            self._active_streams.discard(handle)

    async def begin_run(self, session_id: str) -> None:
        await self._ensure_session(session_id)
        self._terminal_at.pop(session_id, None)
        async with self._locks[session_id]:
            self._events_per_session[session_id] = deque(maxlen=self._max_history)
            for slot in self._sessions[session_id]:
                while not slot.queue.empty():
                    try:
                        slot.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                slot.consecutive_drops = 0
                slot.gap_pending = False

    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        return list(self._events_per_session.get(session_id, ()))

    def close_session(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
        self._locks.pop(session_id, None)
        self._events_per_session.pop(session_id, None)
        self._sequence.pop(session_id, None)
        self._epochs.pop(session_id, None)
        self._last_activity.pop(session_id, None)
        self._terminal_at.pop(session_id, None)

    async def event_generator(
        self,
        session_id: str,
        *,
        authorize: Any = None,
        execution_id: Any = _UNBOUND,
        last_event_id: str | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        async for event in self.stream(
            session_id,
            authorize=authorize,
            execution_id=execution_id,
            last_event_id=last_event_id,
        ):
            yield event

    async def wait_for_completion(
        self,
        session_id: str,
        timeout: float = 300.0,
        *,
        authorize: Any = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        auth_cb = authorize if authorize is not None else _internal_wait_authorize
        try:
            async with asyncio.timeout(timeout):
                async for event in self.stream(session_id, authorize=auth_cb):
                    if "comment" in event:
                        continue
                    events.append(event)
                    if event.get("event") in _TERMINAL_EVENTS:
                        break
        except TimeoutError:
            logger.warning("Timeout waiting for session %s", session_id)
        return events


_sse_manager: SSEManager | None = None


def get_sse_manager() -> SSEManager:
    global _sse_manager
    if _sse_manager is None:
        _sse_manager = SSEManager()
    return _sse_manager
