"""Adaptive per-host/provider AIMD concurrency control, circuit breakers & tail-latency cutoff.

Provides three composable systems primitives for high-throughput, low-tail-latency
massive web crawling and LLM/API fan-out:
  1. `AIMDLimiter`: dynamic per-key concurrency window (`+1` Additive Increase on fast 2xx,
     `x0.5` Multiplicative Decrease on 429/503/timeout, bounded `[min_limit, max_limit]`).
  2. `CircuitBreaker`: `closed -> open -> half_open` state machine opening for 30s after
     3 consecutive failures so a dead/rate-limited engine incurs 0ms instead of 8s tail stalls.
  3. `gather_with_tail_budget`: sheds slow tail stragglers after `>=80%` completion (or
     target satisfaction) plus a short grace window (`1.5s`), cutting P99 wave latency cleanly.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
import logging
import math
import threading
import time
from weakref import WeakKeyDictionary
from typing import Any, Literal, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

CircuitState = Literal["closed", "open", "half_open"]


@dataclass
class _AIMDBucket:
    window: float
    min_limit: int
    max_limit: int
    additive_step: float
    decrease_factor: float
    fast_latency_ms: float
    slow_latency_ms: float
    inflight: int = 0
    ewma_latency_ms: float = 0.0
    success_count: int = 0
    throttle_count: int = 0
    users: int = 0
    cond: asyncio.Condition | None = None

    @property
    def limit(self) -> int:
        return max(self.min_limit, min(self.max_limit, int(self.window)))


def _trim_idle(entries, idle, capacity: int = 2048) -> None:
    if len(entries) > capacity:
        for key in list(entries):
            if idle(entries[key]):
                del entries[key]
                if len(entries) <= capacity:
                    break


class _LoopBuckets:
    """Never replace another loop's condition while it still has waiters."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loops = WeakKeyDictionary()
        self._sync = OrderedDict()

    def current(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return self._sync
        with self._lock:
            if loop not in self._loops:
                self._loops[loop] = OrderedDict()
            return self._loops[loop]


class AIMDLimiter:
    """Dynamic per-key Additive-Increase / Multiplicative-Decrease async concurrency limiter."""

    def __init__(
        self,
        *,
        initial_limit: int = 4,
        min_limit: int = 1,
        max_limit: int = 24,
        additive_step: float = 1.0,
        decrease_factor: float = 0.5,
        fast_latency_ms: float = 1500.0,
        slow_latency_ms: float = 4500.0,
    ) -> None:
        self.initial_limit = max(min_limit, min(max_limit, int(initial_limit)))
        self.min_limit = max(1, int(min_limit))
        self.max_limit = max(self.min_limit, int(max_limit))
        self.additive_step = float(additive_step)
        self.decrease_factor = max(0.1, min(0.95, float(decrease_factor)))
        self.fast_latency_ms = float(fast_latency_ms)
        self.slow_latency_ms = float(slow_latency_ms)
        self._by_loop = _LoopBuckets()

    @property
    def _buckets(self) -> OrderedDict[str, _AIMDBucket]:
        return self._by_loop.current()

    def _bucket(self, key: str) -> _AIMDBucket:
        buckets = self._buckets
        b = buckets.get(key)
        if b is None:
            hi = self.max_limit
            init = min(self.initial_limit, hi)
            b = _AIMDBucket(
                window=float(init),
                min_limit=self.min_limit,
                max_limit=max(self.min_limit, hi),
                additive_step=self.additive_step,
                decrease_factor=self.decrease_factor,
                fast_latency_ms=self.fast_latency_ms,
                slow_latency_ms=self.slow_latency_ms,
            )
            _trim_idle(buckets, lambda item: not item.users, 2047)
            buckets[key] = b
        else:
            buckets.move_to_end(key)
        return b

    def current_limit(self, key: str) -> int:
        return self._bucket(key).limit

    def record_success(self, key: str, latency_ms: float) -> int:
        b = self._bucket(key)
        b.success_count += 1
        b.ewma_latency_ms = (
            latency_ms if b.ewma_latency_ms <= 0.0 else (0.75 * b.ewma_latency_ms + 0.25 * latency_ms)
        )
        if latency_ms <= b.fast_latency_ms:
            b.window = min(float(b.max_limit), b.window + b.additive_step)
        elif latency_ms > b.slow_latency_ms:
            b.window = max(float(b.min_limit), b.window * 0.85)
        return b.limit

    def record_throttle(self, key: str) -> int:
        b = self._bucket(key)
        b.throttle_count += 1
        b.window = max(float(b.min_limit), b.window * b.decrease_factor)
        return b.limit

    @asynccontextmanager
    async def acquire(self, key: str, *, max_override: int | None = None):
        b = self._bucket(key)
        cap = max(1, max_override) if max_override is not None else self.max_limit
        if b.cond is None:
            b.cond = asyncio.Condition()
        cond = b.cond
        b.users += 1
        try:
            async with cond:
                await cond.wait_for(lambda: b.inflight < min(cap, b.limit))
                b.inflight += 1
            try:
                yield min(cap, b.limit)
            finally:
                async with cond:
                    b.inflight -= 1
                    cond.notify_all()
        finally:
            b.users -= 1
            if not b.users:
                # A contended Condition retains the loop even after wakeup.
                b.cond = None
                _trim_idle(self._buckets, lambda item: not item.users)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {
            key: {
                "limit": b.limit,
                "window": round(b.window, 2),
                "inflight": b.inflight,
                "ewma_ms": round(b.ewma_latency_ms, 1),
                "successes": b.success_count,
                "throttles": b.throttle_count,
            }
            for key, b in self._buckets.items()
        }


@dataclass
class _CircuitEntry:
    state: CircuitState = "closed"
    consecutive_failures: int = 0
    opened_until: float = 0.0
    half_open_inflight: int = 0
    total_trips: int = 0
    last_reason: str = ""


class CircuitBreaker:
    """Per-key circuit breaker (`closed -> open -> half_open`) eliminating dead-provider tail stalls."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        open_seconds: float = 30.0,
        half_open_max_probes: int = 1,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.open_seconds = max(1.0, float(open_seconds))
        self.half_open_max_probes = max(1, int(half_open_max_probes))
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _CircuitEntry] = OrderedDict()

    def _entry(self, key: str) -> _CircuitEntry:
        entry = self._entries.get(key)
        if entry is None:
            entry = _CircuitEntry()
            _trim_idle(self._entries, lambda item: not item.half_open_inflight, 2047)
            self._entries[key] = entry
        else:
            self._entries.move_to_end(key)
        return entry

    def state(self, key: str) -> CircuitState:
        now = time.monotonic()
        with self._lock:
            entry = self._entry(key)
            if entry.state == "open" and now >= entry.opened_until:
                entry.state = "half_open"
                entry.half_open_inflight = 0
            return entry.state

    def allow_request(self, key: str) -> bool:
        """Return True if a request may proceed; False immediately (0ms) when circuit is open."""
        now = time.monotonic()
        with self._lock:
            entry = self._entry(key)
            if entry.state == "closed":
                return True
            if entry.state == "open":
                if now < entry.opened_until:
                    return False
                entry.state = "half_open"
                entry.half_open_inflight = 0
            # half_open: admit bounded probe
            if entry.half_open_inflight < self.half_open_max_probes:
                entry.half_open_inflight += 1
                return True
            return False

    @contextmanager
    def probe(self, key: str):
        """Only release a reservation from the same half-open interval."""
        with self._lock:
            admitted = self.allow_request(key)
            entry = self._entries[key]
            reserved = admitted and entry.state == "half_open"
            epoch = entry.total_trips
        try:
            yield admitted
        finally:
            if reserved:
                with self._lock:
                    if entry.state == "half_open" and entry.total_trips == epoch:
                        entry.half_open_inflight = max(0, entry.half_open_inflight - 1)

    def record_success(self, key: str) -> None:
        with self._lock:
            entry = self._entry(key)
            entry.state = "closed"
            entry.consecutive_failures = 0
            entry.half_open_inflight = 0
            entry.opened_until = 0.0
            entry.last_reason = ""

    def record_failure(self, key: str, *, reason: str = "") -> CircuitState:
        now = time.monotonic()
        with self._lock:
            entry = self._entry(key)
            entry.consecutive_failures += 1
            entry.last_reason = reason[:80]
            if entry.state == "half_open":
                entry.half_open_inflight = max(0, entry.half_open_inflight - 1)
                entry.state = "open"
                entry.opened_until = now + self.open_seconds
                entry.total_trips += 1
            elif entry.consecutive_failures >= self.failure_threshold:
                entry.state = "open"
                entry.opened_until = now + self.open_seconds
                entry.total_trips += 1
            return entry.state

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._entries.clear()
            else:
                self._entries.pop(key, None)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            return {
                key: {
                    "state": "half_open" if (e.state == "open" and now >= e.opened_until) else e.state,
                    "consecutive_failures": e.consecutive_failures,
                    "total_trips": e.total_trips,
                    "half_open_inflight": e.half_open_inflight,
                    "open_remaining_s": round(max(0.0, e.opened_until - now), 2) if e.state == "open" else 0.0,
                    "last_reason": e.last_reason,
                }
                for key, e in self._entries.items()
            }


class AdaptiveConcurrencyRegistry:
    """Combines per-engine & per-host AIMD limiters with circuit breakers."""

    def __init__(
        self,
        *,
        engine_initial: int = 8,
        engine_max: int = 16,
        host_initial: int = 2,
        host_max: int = 6,
        failure_threshold: int = 3,
        open_seconds: float = 30.0,
    ) -> None:
        self.engine_limiter = AIMDLimiter(
            initial_limit=engine_initial,
            min_limit=1,
            max_limit=engine_max,
            additive_step=1.0,
            decrease_factor=0.5,
            fast_latency_ms=1500.0,
            slow_latency_ms=4500.0,
        )
        self.host_limiter = AIMDLimiter(
            initial_limit=host_initial,
            min_limit=1,
            max_limit=host_max,
            additive_step=1.0,
            decrease_factor=0.5,
            fast_latency_ms=1200.0,
            slow_latency_ms=4000.0,
        )
        self.engine_breaker = CircuitBreaker(
            failure_threshold=failure_threshold,
            open_seconds=open_seconds,
        )
        self.host_breaker = CircuitBreaker(
            failure_threshold=failure_threshold,
            open_seconds=open_seconds,
        )

    def allow_engine(self, engine: str) -> bool:
        return self.engine_breaker.allow_request(engine)

    def allow_host(self, host: str) -> bool:
        return self.host_breaker.allow_request(host)

    def record_engine_success(self, engine: str, latency_ms: float) -> None:
        self.engine_breaker.record_success(engine)
        self.engine_limiter.record_success(engine, latency_ms)

    def record_engine_failure(self, engine: str, *, reason: str = "") -> CircuitState:
        self.engine_limiter.record_throttle(engine)
        return self.engine_breaker.record_failure(engine, reason=reason)

    def record_host_success(self, host: str, latency_ms: float) -> None:
        self.host_breaker.record_success(host)
        self.host_limiter.record_success(host, latency_ms)

    def record_host_failure(self, host: str, *, reason: str = "") -> CircuitState:
        self.host_limiter.record_throttle(host)
        return self.host_breaker.record_failure(host, reason=reason)

    def metrics(self) -> dict[str, Any]:
        return {
            "engines": self.engine_limiter.snapshot(),
            "engine_breakers": self.engine_breaker.snapshot(),
            "hosts": self.host_limiter.snapshot(),
            "host_breakers": self.host_breaker.snapshot(),
        }


async def gather_with_tail_budget(
    tasks: list[asyncio.Task[T]],
    *,
    completion_ratio: float = 0.80,
    tail_grace_seconds: float = 1.5,
    early_stop_predicate: Callable[[], bool] | None = None,
    on_result: Callable[[T], Awaitable[None] | None] | None = None,
    cancel_check: Callable[[], None] | None = None,
) -> tuple[list[T], int]:
    """Wait for tasks concurrently, cutting off tail stragglers after >=80% completion + grace window.

    Returns `(collected_results, cancelled_straggler_count)`.
    """
    if not tasks:
        return [], 0

    pending: set[asyncio.Task[T]] = set(tasks)
    results: list[T] = []
    threshold = max(1, math.ceil(len(tasks) * max(0.1, min(1.0, float(completion_ratio)))))
    grace_deadline: float | None = None
    completed = 0

    try:
        while pending:
            if cancel_check is not None:
                cancel_check()

            if grace_deadline is None:
                reached_ratio = completed >= threshold
                reached_target = early_stop_predicate is not None and early_stop_predicate()
                if reached_ratio or reached_target:
                    grace_deadline = time.monotonic() + max(0.05, float(tail_grace_seconds))

            timeout: float | None = None
            if grace_deadline is not None:
                remaining = grace_deadline - time.monotonic()
                if remaining <= 0:
                    break
                timeout = remaining

            done, pending = await asyncio.wait(
                pending,
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                # Grace window expired — shed remaining tail stragglers.
                break

            for finished in done:
                completed += 1
                if finished.cancelled():
                    continue
                exc = finished.exception()
                if exc is not None:
                    raise exc
                val = finished.result()
                results.append(val)
                if on_result is not None:
                    maybe = on_result(val)
                    if asyncio.iscoroutine(maybe):
                        await maybe
    finally:
        cancelled_count = 0
        if pending:
            for straggler in pending:
                if not straggler.done():
                    straggler.cancel()
                    cancelled_count += 1
        await asyncio.gather(*tasks, return_exceptions=True)

    return results, cancelled_count


_REGISTRY_LOCK = threading.Lock()
_DEFAULT_REGISTRY: AdaptiveConcurrencyRegistry | None = None


def get_concurrency_registry() -> AdaptiveConcurrencyRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is not None:
        return _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = AdaptiveConcurrencyRegistry()
        return _DEFAULT_REGISTRY
