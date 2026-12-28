"""Two-tier L1 LRU + L2 SQLite WAL persistent crawl cache with async Singleflight coalescing.

Caches three high-leverage artifacts across wide-web research runs without blocking
the FastAPI/LangGraph event loop:
  1. Search engine query responses (default TTL: 30m)
  2. Fetched & extracted URL bodies + ETag/Last-Modified + 64-bit SimHash (default TTL: 6h)
  3. Content-hashed embedding / SimHash fingerprints (default TTL: 24h)

Concurrent requests for the same canonical URL or `(engine, query)` coalesce onto a
single in-flight coroutine via `SingleflightGroup`, eliminating duplicate network/LLM I/O.
"""

from __future__ import annotations

import asyncio
import atexit
from collections import Counter, OrderedDict
from contextlib import AbstractAsyncContextManager, nullcontext, suppress
from dataclasses import dataclass
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from app import web_page_index

if TYPE_CHECKING:
    from app.wide_web_crawler import FetchedWebPage

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_CACHE_PATH = Path("data/cache/adrs_crawl_cache.sqlite3")
DEFAULT_SEARCH_TTL_SECONDS = 1800.0      # 30 minutes
DEFAULT_URL_TTL_SECONDS = 21_600.0       # 6 hours
DEFAULT_FINGERPRINT_TTL_SECONDS = 86_400.0  # 24 hours
DEFAULT_MAX_L1_ENTRIES = 256
DEFAULT_MAX_SQLITE_ROWS = 10_000


@dataclass
class _Flight:
    task: asyncio.Task
    waiters: int = 0


class SingleflightGroup:
    """Async singleflight group coalescing concurrent identical operations onto one coroutine."""

    def __init__(self) -> None:
        self._inflight: dict[tuple[asyncio.AbstractEventLoop, str], _Flight] = {}
        self._calls = 0
        self._coalesced = 0

    async def do(
        self, key: str, fn: Callable[[], Awaitable[T]], *,
        lease: AbstractAsyncContextManager | None = None,
    ) -> tuple[T, bool]:
        """Run `fn()` once per active `key`; concurrent waiters share the exact result.

        Returns `(result, was_coalesced)`.
        """
        identity = (asyncio.get_running_loop(), key)
        self._calls += 1
        flight = self._inflight.get(identity)
        shared = flight is not None and not flight.task.done()
        if shared:
            self._coalesced += 1
        else:
            async def run() -> T:
                # The loader, not the initiating waiter, owns any borrowed I/O.
                async with lease if lease is not None else nullcontext():
                    return await fn()

            flight = _Flight(asyncio.create_task(run()))
            self._inflight[identity] = flight
        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task), shared
        finally:
            flight.waiters -= 1
            if not flight.waiters:
                if self._inflight.get(identity) is flight:
                    self._inflight.pop(identity)
                if not flight.task.done():
                    flight.task.cancel()
                    await asyncio.gather(flight.task, return_exceptions=True)
                elif not flight.task.cancelled():
                    flight.task.exception()

    async def call(self, key: str, fn: Callable[[], Awaitable[T]]) -> T:
        value, _ = await self.do(key, fn)
        return value

    def stats(self) -> dict[str, int]:
        return {
            "calls": self._calls,
            "coalesced_hits": self._coalesced,
            "inflight": len(self._inflight),
        }


class L1LRUCache(Generic[T]):
    """Bounded thread-safe in-memory LRU cache with monotonic TTL expiration."""

    def __init__(self, max_entries: int = DEFAULT_MAX_L1_ENTRIES) -> None:
        self._max_entries = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._store: OrderedDict[str, tuple[float, T]] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> T | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, value = entry
            if now >= expires_at:
                self._store.pop(key, None)
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return value

    def set(self, key: str, value: T, ttl_seconds: float) -> None:
        if ttl_seconds <= 0:
            return
        expires_at = time.monotonic() + float(ttl_seconds)
        with self._lock:
            self._store[key] = (expires_at, value)
            self._store.move_to_end(key)
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._store),
                "max_entries": self._max_entries,
                "hits": self.hits,
                "misses": self.misses,
            }


def _digest_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()


class CrawlCache:
    """Two-tier L1 LRU + L2 SQLite WAL cache with bounded eviction & async singleflight."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        max_l1_entries: int = DEFAULT_MAX_L1_ENTRIES,
        max_rows: int = DEFAULT_MAX_SQLITE_ROWS,
        enable_disk: bool = True,
        cache_hours: float | None = None,
        max_index_rows: int = 4096,
        max_index_bytes: int = 64 * 1024 * 1024,
    ) -> None:
        env_path = os.getenv("ADRS_CRAWL_CACHE_PATH", "").strip()
        resolved = Path(db_path) if db_path is not None else (Path(env_path) if env_path else DEFAULT_CACHE_PATH)
        self.db_path = resolved
        self.max_rows = max(100, int(max_rows))
        self.cache_seconds = None if cache_hours is None else max(0.0, float(cache_hours) * 3600)
        self.enable_disk = enable_disk and self.cache_seconds != 0
        self.max_index_rows = min(self.max_rows, max(0, int(max_index_rows)))
        self.max_index_bytes = max(0, int(max_index_bytes))
        self._l1: L1LRUCache[dict[str, Any]] = L1LRUCache(max_entries=max_l1_entries)
        self.singleflight = SingleflightGroup()
        self._generation_lock = threading.Lock()
        self._pending_reads: Counter[str] = Counter()
        self._generations: Counter[str] = Counter()

        self._db_lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._data_version = None
        self._writes_since_prune = 0
        self.l2_hits = 0
        self.l2_misses = 0

    def _ensure_conn_sync(self) -> sqlite3.Connection | None:
        if not self.enable_disk:
            return None
        with self._db_lock:
            if self._conn is not None:
                return self._conn
            conn = None
            try:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(
                    str(self.db_path),
                    timeout=3.0,
                    check_same_thread=False,
                )
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=3000")
                conn.execute("PRAGMA temp_store=MEMORY")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS crawl_cache_entries (
                        namespace TEXT NOT NULL,
                        cache_key TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        etag TEXT,
                        last_modified TEXT,
                        simhash TEXT,
                        created_at REAL NOT NULL,
                        expires_at REAL NOT NULL,
                        last_accessed REAL NOT NULL,
                        PRIMARY KEY (namespace, cache_key)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_crawl_cache_expires ON crawl_cache_entries (expires_at)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_crawl_cache_lru ON crawl_cache_entries (last_accessed ASC)"
                )
                web_page_index.install(conn)
                conn.commit()
                self._data_version = conn.execute("PRAGMA data_version").fetchone()[0]
                self._conn = conn
                return conn
            except Exception as exc:
                if conn is not None:
                    with suppress(sqlite3.Error):
                        conn.rollback()
                        conn.close()
                logger.warning("CrawlCache SQLite WAL init failed (%s); continuing L1-only", type(exc).__name__)
                self.enable_disk = False
                return None

    def _l2_get_sync(self, namespace: str, cache_key: str) -> tuple[dict[str, Any], float] | None:
        conn = self._ensure_conn_sync()
        if conn is None:
            return None
        now = time.time()
        with self._db_lock:
            try:
                row = conn.execute(
                    """
                    SELECT payload_json, etag, last_modified, simhash, expires_at, created_at
                    FROM crawl_cache_entries
                    WHERE namespace = ? AND cache_key = ?
                    """,
                    (namespace, cache_key),
                ).fetchone()
                if row is None:
                    self.l2_misses += 1
                    return None
                payload_json, etag, last_modified, simhash, expires_at, created_at = row
                if expires_at <= now:
                    conn.execute(
                        "DELETE FROM crawl_cache_entries WHERE namespace = ? AND cache_key = ?",
                        (namespace, cache_key),
                    )
                    conn.commit()
                    self.l2_misses += 1
                    return None
                if self.cache_seconds is not None:
                    expires_at = min(expires_at, created_at + self.cache_seconds)
                if created_at > now or expires_at <= now:
                    # This task can require fresher data than the writer did.
                    self.l2_misses += 1
                    return None
                conn.execute(
                    "UPDATE crawl_cache_entries SET last_accessed = ? WHERE namespace = ? AND cache_key = ?",
                    (now, namespace, cache_key),
                )
                conn.commit()
                payload = json.loads(payload_json)
                if isinstance(payload, dict):
                    if etag is not None and "etag" not in payload:
                        payload["etag"] = etag
                    if last_modified is not None and "last_modified" not in payload:
                        payload["last_modified"] = last_modified
                    if simhash is not None and "simhash" not in payload:
                        payload["simhash"] = simhash
                self.l2_hits += 1
                return payload, expires_at
            except Exception as exc:
                with suppress(sqlite3.Error):
                    conn.rollback()
                logger.debug("CrawlCache L2 read error: %s", type(exc).__name__)
                return None

    def _l2_set_sync(
        self,
        namespace: str,
        cache_key: str,
        payload: dict[str, Any],
        *,
        created_at: float,
        expires_at: float,
        etag: str | None = None,
        last_modified: str | None = None,
        simhash: str | None = None,
    ) -> None:
        conn = self._ensure_conn_sync()
        if conn is None:
            return
        now = time.time()
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        with self._db_lock:
            try:
                conn.execute(
                    """
                    INSERT INTO crawl_cache_entries (
                        namespace, cache_key, payload_json, etag, last_modified, simhash,
                        created_at, expires_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(namespace, cache_key) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        etag = excluded.etag,
                        last_modified = excluded.last_modified,
                        simhash = excluded.simhash,
                        created_at = excluded.created_at,
                        expires_at = excluded.expires_at,
                        last_accessed = excluded.last_accessed
                    """,
                    (
                        namespace,
                        cache_key,
                        serialized,
                        etag,
                        last_modified,
                        simhash,
                        created_at,
                        expires_at,
                        now,
                    ),
                )
                self._writes_since_prune += 1
                if self._writes_since_prune >= 64:
                    self._prune_locked(conn, now)
                    self._writes_since_prune = 0
                conn.commit()
            except Exception as exc:
                with suppress(sqlite3.Error):
                    conn.rollback()
                logger.debug("CrawlCache L2 write error: %s", type(exc).__name__)

    def _prune_locked(self, conn: sqlite3.Connection, now: float) -> None:
        conn.execute("DELETE FROM crawl_cache_entries WHERE expires_at <= ?", (now,))
        count_row = conn.execute("SELECT COUNT(*) FROM crawl_cache_entries").fetchone()
        total = int(count_row[0]) if count_row else 0
        excess = total - self.max_rows
        if excess > 0:
            conn.execute(
                """
                DELETE FROM crawl_cache_entries
                WHERE rowid IN (
                    SELECT rowid FROM crawl_cache_entries
                    ORDER BY last_accessed ASC
                    LIMIT ?
                )
                """,
                (excess,),
            )

    def _l1_key(self, namespace: str, cache_key: str) -> str:
        return f"{namespace}:{cache_key}"

    async def get(self, namespace: str, cache_key: str) -> dict[str, Any] | None:
        if self.cache_seconds == 0:
            return None
        l1_k = self._l1_key(namespace, cache_key)
        # Only outstanding promotions need a generation. Drop the counter
        # after the last reader exits so cold URLs cannot grow this map.
        with self._generation_lock:
            hit = self._l1.get(l1_k)
            if hit is not None or not self.enable_disk:
                return hit
            generation = self._generations[l1_k]
            self._pending_reads[l1_k] += 1
        try:
            l2 = await asyncio.to_thread(self._l2_get_sync, namespace, cache_key)
            with self._generation_lock:
                if self._generations[l1_k] != generation:
                    return self._l1.get(l1_k)
                if l2 is None:
                    return None
                payload, expires_at = l2
                remaining_ttl = expires_at - time.time()
                if remaining_ttl <= 0:
                    return None
                self._l1.set(l1_k, payload, remaining_ttl)
                return payload
        finally:
            with self._generation_lock:
                self._pending_reads[l1_k] -= 1
                if not self._pending_reads[l1_k]:
                    del self._pending_reads[l1_k]
                    self._generations.pop(l1_k, None)

    async def set(
        self,
        namespace: str,
        cache_key: str,
        payload: dict[str, Any],
        *,
        ttl_seconds: float,
        acquired_at: float | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        simhash: str | None = None,
    ) -> None:
        if self.cache_seconds is not None:
            ttl_seconds = min(ttl_seconds, self.cache_seconds)
        now = time.time()
        created_at = now if acquired_at is None else acquired_at
        expires_at = created_at + ttl_seconds
        if expires_at <= now or created_at > now:
            return
        l1_k = self._l1_key(namespace, cache_key)
        with self._generation_lock:
            if self._pending_reads[l1_k]:
                self._generations[l1_k] += 1
            self._l1.set(l1_k, payload, expires_at - now)
        if self.enable_disk:
            await asyncio.to_thread(
                self._l2_set_sync,
                namespace,
                cache_key,
                payload,
                created_at=created_at,
                expires_at=expires_at,
                etag=etag,
                last_modified=last_modified,
                simhash=simhash,
            )

    @staticmethod
    def _scoped_key(key: str, owner_scope: str | None, policy_version: str | None) -> str:
        # Do not promote legacy unpartitioned rows into the public partition.
        return _digest_key(json.dumps([owner_scope or "public", policy_version or "v1", key]))

    # --- Typed Search Cache (TTL 30m) ---

    @staticmethod
    def search_cache_key(engine: str, query: str, facet: str = "", *, owner_scope: str | None = None, policy_version: str | None = None) -> str:
        norm_q = " ".join((query or "").strip().lower().split())
        return CrawlCache._scoped_key(json.dumps([engine.lower(), facet.lower(), norm_q]), owner_scope, policy_version)

    async def get_search(self, engine: str, query: str, *, facet: str = "", owner_scope: str | None = None, policy_version: str | None = None) -> list[dict[str, Any]] | None:
        key = self.search_cache_key(engine, query, facet, owner_scope=owner_scope, policy_version=policy_version)
        entry = await self.get("search", key)
        if entry is None:
            return None
        items = entry.get("leads")
        return list(items) if isinstance(items, list) else None

    async def set_search(
        self,
        engine: str,
        query: str,
        leads: list[dict[str, Any]],
        *,
        facet: str = "",
        owner_scope: str | None = None, policy_version: str | None = None,
        ttl_seconds: float = DEFAULT_SEARCH_TTL_SECONDS,
    ) -> None:
        key = self.search_cache_key(engine, query, facet, owner_scope=owner_scope, policy_version=policy_version)
        await self.set(
            "search",
            key,
            {"engine": engine, "query": query, "facet": facet, "leads": leads},
            ttl_seconds=ttl_seconds,
        )

    async def get_or_fetch_search(
        self,
        engine: str,
        query: str,
        fetcher: Callable[[], Awaitable[list[dict[str, Any]]]],
        *,
        facet: str = "",
        lease: AbstractAsyncContextManager | None = None,
        owner_scope: str | None = None, policy_version: str | None = None,
        ttl_seconds: float = DEFAULT_SEARCH_TTL_SECONDS,
    ) -> tuple[list[dict[str, Any]], str]:
        """Return `(leads, source)` where source is `'cache' | 'singleflight' | 'live'`."""
        cached = await self.get_search(engine, query, facet=facet, owner_scope=owner_scope, policy_version=policy_version)
        if cached is not None:
            return cached, "cache"

        sf_key = f"search:{self.search_cache_key(engine, query, facet, owner_scope=owner_scope, policy_version=policy_version)}"

        async def _load() -> list[dict[str, Any]]:
            recheck = await self.get_search(engine, query, facet=facet, owner_scope=owner_scope, policy_version=policy_version)
            if recheck is not None:
                return recheck
            fresh = await fetcher()
            if fresh:
                await self.set_search(engine, query, fresh, facet=facet, ttl_seconds=ttl_seconds,
                                      owner_scope=owner_scope, policy_version=policy_version)
            return fresh

        items, coalesced = await self.singleflight.do(sf_key, _load, lease=lease)
        return items, ("singleflight" if coalesced else "live")

    # --- Typed URL Body Cache (TTL 6h, keyed by canonical_url) ---

    @staticmethod
    def url_cache_key(canonical_url: str, *, owner_scope: str | None = None, policy_version: str | None = None) -> str:
        return CrawlCache._scoped_key(canonical_url.strip(), owner_scope, policy_version)

    @staticmethod
    def _origin_lifetime(payload: dict[str, Any]) -> tuple[float, float | None] | None:
        """Respect origin directives on both fresh writes and reads of older cache formats."""
        if not (payload.get("source_cache_control") or payload.get("source_expires") or payload.get("source_fetched_at")):
            return float("inf"), None
        from app.external_evidence import freshness

        now = datetime.fromtimestamp(time.time(), UTC)
        age = freshness({"acquisition": payload, "collected_at": now.isoformat()},
                        None, now=now, for_cache=True)
        if not age["usable"] or "private" in str(payload.get("source_cache_control")).lower():
            return None
        acquired = now.timestamp() - age["age_seconds"] if payload.get("source_fetched_at") else None
        return age["maximum_age_seconds"], acquired

    async def get_url(self, canonical_url: str, *, owner_scope: str | None = None, policy_version: str | None = None) -> dict[str, Any] | None:
        key = self.url_cache_key(canonical_url, owner_scope=owner_scope, policy_version=policy_version)
        payload = await self.get("url", key)
        if (payload is not None and self._origin_lifetime(payload) is not None
                and await asyncio.to_thread(web_page_index.public_body, canonical_url, payload)):
            return payload
        return None

    async def _discard_url(self, key: str) -> None:
        """A newly observed no-store response also retires any prior reusable copy."""
        l1_key = self._l1_key("url", key)
        with self._generation_lock:
            if self._pending_reads[l1_key]:
                self._generations[l1_key] += 1
            self._l1.delete(l1_key)

        def discard() -> None:
            conn = self._ensure_conn_sync()
            if conn is not None:
                with self._db_lock, conn:
                    conn.execute("DELETE FROM crawl_cache_entries WHERE namespace='url' AND cache_key=?", (key,))

        if self.enable_disk:
            try:
                await asyncio.to_thread(discard)
            except sqlite3.Error as exc:
                logger.warning("Cannot retire web page from disk cache: %s", type(exc).__name__)
                self.enable_disk = False

    async def set_url(
        self,
        canonical_url: str,
        payload: dict[str, Any],
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        simhash: str | None = None,
        owner_scope: str | None = None, policy_version: str | None = None,
        ttl_seconds: float = DEFAULT_URL_TTL_SECONDS,
    ) -> None:
        if self.cache_seconds == 0 or payload.get("coverage", "full_text") != "full_text":
            return
        key = self.url_cache_key(canonical_url, owner_scope=owner_scope, policy_version=policy_version)
        origin = self._origin_lifetime(payload)
        if not origin or not await asyncio.to_thread(web_page_index.public_body, canonical_url, payload):
            await self._discard_url(key)
            return
        maximum, acquired_at = origin
        await self.set(
            "url",
            key,
            payload,
            acquired_at=acquired_at,
            ttl_seconds=min(ttl_seconds, maximum),
            etag=etag or payload.get("etag"),
            last_modified=last_modified or payload.get("last_modified"),
            simhash=simhash or payload.get("simhash"),
        )

    async def get_or_fetch_url(
        self,
        canonical_url: str,
        fetcher: Callable[[], Awaitable[dict[str, Any] | None]],
        *,
        lease: AbstractAsyncContextManager | None = None,
        owner_scope: str | None = None, policy_version: str | None = None,
        ttl_seconds: float = DEFAULT_URL_TTL_SECONDS,
    ) -> tuple[dict[str, Any] | None, str]:
        """Coalesced URL fetch returning `(payload_or_none, 'cache' | 'singleflight' | 'live')`."""
        cached = await self.get_url(canonical_url, owner_scope=owner_scope, policy_version=policy_version)
        if cached is not None:
            return cached, "cache"

        sf_key = f"url:{self.url_cache_key(canonical_url, owner_scope=owner_scope, policy_version=policy_version)}"

        async def _load() -> dict[str, Any] | None:
            recheck = await self.get_url(canonical_url, owner_scope=owner_scope, policy_version=policy_version)
            if recheck is not None:
                return recheck
            fresh = await fetcher()
            if fresh is not None and fresh.get("coverage", "full_text") == "full_text":
                await self.set_url(
                    canonical_url,
                    fresh,
                    owner_scope=owner_scope, policy_version=policy_version,
                    etag=fresh.get("etag"),
                    last_modified=fresh.get("last_modified"),
                    simhash=fresh.get("simhash"),
                    ttl_seconds=ttl_seconds,
                )
            return fresh

        data, coalesced = await self.singleflight.do(sf_key, _load, lease=lease)
        return data, ("singleflight" if coalesced else "live")

    # --- Discovery from confirmed public pages, never from raw search snippets ---

    def _index_scope(self, owner: str | None, policy: str | None) -> str | None:
        if (not self.enable_disk or not self.max_index_rows or not self.max_index_bytes
                or not (owner or "").strip() or not (policy or "").strip()):
            return None
        return self._scoped_key("web-page-index-v1", owner, policy)

    def _oldest(self, now: float) -> float:
        return now - self.cache_seconds if self.cache_seconds is not None else 0

    async def index_page(self, page: FetchedWebPage, *, owner_scope: str | None = None,
                         policy_version: str | None = None) -> bool:
        """Publish an admitted lead only while its exact body remains reusable."""
        scope = self._index_scope(owner_scope, policy_version)
        if not scope:
            return False
        key = self.url_cache_key(page.lead.canonical_url, owner_scope=owner_scope, policy_version=policy_version)

        def publish() -> bool:
            try:
                prepared = web_page_index.prepare(page, scope)
                if not prepared:
                    return False
                conn = self._ensure_conn_sync()
                if conn is None:
                    return False
                with self._db_lock, conn:
                    conn.execute("BEGIN IMMEDIATE")
                    now = time.time()
                    return web_page_index.store(
                        conn, key=key, scope=scope, page=page, prepared=prepared, now=now,
                        oldest=self._oldest(now), max_rows=self.max_index_rows, max_bytes=self.max_index_bytes,
                    )
            except Exception as exc:
                logger.debug("Skipping web page index write: %s", type(exc).__name__)
                return False

        return await asyncio.to_thread(publish)

    async def search_pages(self, query: str, *, owner_scope: str | None = None,
                           policy_version: str | None = None, limit: int = 64,
                           engines: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """Return only discovery candidates. The caller must authorize each read again."""
        scope = self._index_scope(owner_scope, policy_version)
        if not scope or not query.strip() or limit <= 0:
            return []

        def search() -> list[dict[str, Any]]:
            try:
                conn = self._ensure_conn_sync()
                if conn is None:
                    return []
                with self._db_lock:
                    # A different worker may have replaced/withdrawn a page
                    # since this process last cached it. Check once per search.
                    version = conn.execute("PRAGMA data_version").fetchone()[0]
                    if version != self._data_version:
                        with self._generation_lock:
                            self._l1.clear()
                            self._generations.update(self._pending_reads.keys())
                        self._data_version = version
                    now = time.time()
                    return web_page_index.search(
                        conn, query=query, scope=scope, now=now, oldest=self._oldest(now),
                        limit=limit, engines=engines,
                    )
            except Exception as exc:
                logger.debug("Skipping web page index lookup: %s", type(exc).__name__)
                return []

        return await asyncio.to_thread(search)

    # --- Content-Hashed Embedding / SimHash Fingerprint Cache (TTL 24h) ---

    async def get_fingerprint(self, content_hash: str, *, owner_scope: str | None = None, policy_version: str | None = None) -> dict[str, Any] | None:
        return await self.get("fingerprint", self._scoped_key(content_hash, owner_scope, policy_version))

    async def set_fingerprint(
        self,
        content_hash: str,
        payload: dict[str, Any],
        *,
        simhash: str | None = None,
        owner_scope: str | None = None, policy_version: str | None = None,
        ttl_seconds: float = DEFAULT_FINGERPRINT_TTL_SECONDS,
    ) -> None:
        await self.set(
            "fingerprint",
            self._scoped_key(content_hash, owner_scope, policy_version),
            payload,
            ttl_seconds=ttl_seconds,
            simhash=simhash,
        )

    def stats(self) -> dict[str, Any]:
        return {
            "l1": self._l1.stats(),
            "l2_hits": self.l2_hits,
            "l2_misses": self.l2_misses,
            "singleflight": self.singleflight.stats(),
            "disk_enabled": self.enable_disk,
            "db_path": str(self.db_path),
        }

    def close(self) -> None:
        with self._db_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
            self._l1.clear()


_CACHE_LOCK = threading.Lock()
_DEFAULT_CACHE: CrawlCache | None = None


def get_crawl_cache(*, cache_hours: float | None = None) -> CrawlCache:
    global _DEFAULT_CACHE
    if cache_hours is not None and cache_hours < DEFAULT_FINGERPRINT_TTL_SECONDS / 3600:
        # Short-lived readers share SQLite but cannot inherit a longer-lived
        # process L1. Zero hours also disables SQLite, retaining singleflight.
        return CrawlCache(cache_hours=cache_hours)
    if _DEFAULT_CACHE is not None:
        return _DEFAULT_CACHE
    with _CACHE_LOCK:
        if _DEFAULT_CACHE is None:
            _DEFAULT_CACHE = CrawlCache()
        return _DEFAULT_CACHE


def get_research_cache(understanding: dict | None) -> CrawlCache:
    """Apply the task's public-web lifetime independently of internal-document access."""
    from app.external_evidence import VERSION

    policy = (understanding or {}).get("external_evidence") or {}
    temporal = (understanding or {}).get("temporal") or {}
    if policy and policy.get("version") != VERSION:
        return get_crawl_cache(cache_hours=0)
    hours = policy.get("task_cache_hours", 24) or 0
    if temporal.get("mode") == "realtime":
        hours = min(hours, temporal.get("max_age_hours") or 0)
    return get_crawl_cache(cache_hours=hours)


def close_crawl_cache() -> None:
    global _DEFAULT_CACHE
    with _CACHE_LOCK:
        cache = _DEFAULT_CACHE
        _DEFAULT_CACHE = None
    if cache is not None:
        cache.close()


atexit.register(close_crawl_cache)
