"""Persistent LangGraph checkpointers backed by Redis or PostgreSQL.

Avoids silent fallback to in-memory checkpoints when Redis or PostgreSQL is
configured, using the existing `redis` / `psycopg` packages already shipped.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    WRITES_IDX_MAP,
)

logger = logging.getLogger(__name__)

CHECKPOINT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS langgraph_checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    checkpoint_type TEXT NOT NULL,
    checkpoint_blob BYTEA NOT NULL,
    metadata_type TEXT NOT NULL,
    metadata_blob BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);
CREATE INDEX IF NOT EXISTS idx_lg_checkpoints_thread_created
    ON langgraph_checkpoints(thread_id, checkpoint_ns, created_at DESC);
CREATE TABLE IF NOT EXISTS langgraph_checkpoint_writes (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    value_type TEXT NOT NULL,
    value_blob BYTEA NOT NULL,
    task_path TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);
"""


def _thread_ns(config: dict[str, Any]) -> tuple[str, str, str | None]:
    cfg = config.get("configurable") or {}
    return str(cfg["thread_id"]), str(cfg.get("checkpoint_ns", "")), cfg.get("checkpoint_id")


class RedisCheckpointSaver(BaseCheckpointSaver):
    """Minimal Redis-backed LangGraph checkpointer using sync `redis` client."""

    def __init__(self, client: Any, *, key_prefix: str = "adrs:lgckpt", ttl_seconds: int | None = 86400 * 7):
        super().__init__()
        self._redis = client
        self._prefix = key_prefix
        self._ttl = ttl_seconds

    def _ckpt_key(self, thread_id: str, ns: str, ckpt_id: str) -> str:
        return f"{self._prefix}:c:{thread_id}:{ns}:{ckpt_id}"

    def _index_key(self, thread_id: str, ns: str) -> str:
        return f"{self._prefix}:idx:{thread_id}:{ns}"

    def _writes_key(self, thread_id: str, ns: str, ckpt_id: str) -> str:
        return f"{self._prefix}:w:{thread_id}:{ns}:{ckpt_id}"

    def _decode_bytes(self, value: Any) -> bytes:
        return value if isinstance(value, bytes) else str(value).encode("utf-8")

    def _load_writes(self, thread_id: str, ns: str, ckpt_id: str) -> list[tuple[str, str, Any]]:
        raw_items = self._redis.hgetall(self._writes_key(thread_id, ns, ckpt_id)) or {}
        entries: list[tuple[int, str, str, Any]] = []
        for field_b, val_b in raw_items.items():
            field = self._decode_bytes(field_b).decode("utf-8")
            task_id, idx_str = field.rsplit(":", 1)
            meta = json.loads(self._decode_bytes(val_b).decode("utf-8"))
            val = self.serde.loads_typed((meta["t"], bytes.fromhex(meta["b"])))
            entries.append((int(idx_str), task_id, meta["ch"], val))
        entries.sort(key=lambda item: item[0])
        return [(task_id, ch, val) for _, task_id, ch, val in entries]

    def get_tuple(self, config: dict[str, Any]) -> CheckpointTuple | None:
        thread_id, ns, ckpt_id = _thread_ns(config)
        if not ckpt_id:
            latest = self._redis.lindex(self._index_key(thread_id, ns), 0)
            if not latest:
                return None
            ckpt_id = self._decode_bytes(latest).decode("utf-8")
        raw = self._redis.get(self._ckpt_key(thread_id, ns, ckpt_id))
        if not raw:
            return None
        record = json.loads(self._decode_bytes(raw).decode("utf-8"))
        checkpoint = self.serde.loads_typed((record["ct"], bytes.fromhex(record["cb"])))
        metadata = self.serde.loads_typed((record["mt"], bytes.fromhex(record["mb"])))
        parent_id = record.get("parent_id")
        parent_cfg = (
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": parent_id}}
            if parent_id
            else None
        )
        return CheckpointTuple(
            config={"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": ckpt_id}},
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=self._load_writes(thread_id, ns, ckpt_id),
        )

    def put(
        self,
        config: dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> dict[str, Any]:
        thread_id, ns, parent_id = _thread_ns(config)
        ckpt_id = checkpoint["id"]
        ct, cb = self.serde.dumps_typed(checkpoint)
        mt, mb = self.serde.dumps_typed(metadata)
        payload = json.dumps(
            {"ct": ct, "cb": cb.hex(), "mt": mt, "mb": mb.hex(), "parent_id": parent_id}
        ).encode("utf-8")
        key = self._ckpt_key(thread_id, ns, ckpt_id)
        idx_key = self._index_key(thread_id, ns)
        pipe = self._redis.pipeline()
        if self._ttl:
            pipe.set(key, payload, ex=self._ttl)
            pipe.lrem(idx_key, 0, ckpt_id)
            pipe.lpush(idx_key, ckpt_id)
            pipe.ltrim(idx_key, 0, 63)
            pipe.expire(idx_key, self._ttl)
        else:
            pipe.set(key, payload)
            pipe.lrem(idx_key, 0, ckpt_id)
            pipe.lpush(idx_key, ckpt_id)
            pipe.ltrim(idx_key, 0, 63)
        pipe.execute()
        return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": ckpt_id}}

    def put_writes(
        self,
        config: dict[str, Any],
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id, ns, ckpt_id = _thread_ns(config)
        if not ckpt_id:
            return
        wkey = self._writes_key(thread_id, ns, ckpt_id)
        pipe = self._redis.pipeline()
        for idx, (channel, value) in enumerate(writes):
            mapped = WRITES_IDX_MAP.get(channel, idx)
            vt, vb = self.serde.dumps_typed(value)
            encoded = json.dumps({"ch": channel, "t": vt, "b": vb.hex(), "tp": task_path}).encode("utf-8")
            pipe.hset(wkey, f"{task_id}:{mapped}", encoded)
        if self._ttl:
            pipe.expire(wkey, self._ttl)
        pipe.execute()

    def list(
        self,
        config: dict[str, Any] | None,
        *,
        filter: dict[str, Any] | None = None,
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if not config:
            return
        thread_id, ns, _ = _thread_ns(config)
        before_id = (before.get("configurable") or {}).get("checkpoint_id") if before else None
        ids = [self._decode_bytes(x).decode("utf-8") for x in (self._redis.lrange(self._index_key(thread_id, ns), 0, -1) or [])]
        count = 0
        for cid in ids:
            if before_id and cid >= before_id:
                continue
            item = self.get_tuple({"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": cid}})
            if not item:
                continue
            if filter and not all(item.metadata.get(k) == v for k, v in filter.items()):
                continue
            yield item
            count += 1
            if limit is not None and count >= limit:
                break

    async def aget_tuple(self, config: dict[str, Any]) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(
        self,
        config: dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: dict[str, Any],
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def alist(
        self,
        config: dict[str, Any] | None,
        *,
        filter: dict[str, Any] | None = None,
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        for item in await asyncio.to_thread(lambda: list(self.list(config, filter=filter, before=before, limit=limit))):
            yield item

    def delete_thread(self, thread_id: str) -> None:
        idx_key = self._index_key(str(thread_id), "")
        ids = [self._decode_bytes(x).decode("utf-8") for x in (self._redis.lrange(idx_key, 0, -1) or [])]
        pipe = self._redis.pipeline()
        for cid in ids:
            pipe.delete(self._ckpt_key(str(thread_id), "", cid))
            pipe.delete(self._writes_key(str(thread_id), "", cid))
        pipe.delete(idx_key)
        pipe.execute()

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)


class PostgresCheckpointSaver(BaseCheckpointSaver):
    """PostgreSQL-backed LangGraph checkpointer with connection reuse."""

    def __init__(self, dsn: str):
        super().__init__()
        self._dsn = dsn
        self._schema_ready = False
        import threading
        self._lock = threading.Lock()
        self._conn: Any | None = None
        self._pool: Any | None = None

    def _borrow(self):
        from contextlib import contextmanager
        import psycopg

        @contextmanager
        def _ctx():
            if self._pool is None:
                try:
                    from psycopg_pool import ConnectionPool  # type: ignore
                    self._pool = ConnectionPool(self._dsn, min_size=1, max_size=4, kwargs={"autocommit": True})
                except ImportError:
                    self._pool = False
            if self._pool:
                with self._pool.connection() as conn:
                    if not self._schema_ready:
                        with self._lock:
                            if not self._schema_ready:
                                with conn.cursor() as cur:
                                    cur.execute(CHECKPOINT_SCHEMA_SQL)
                                self._schema_ready = True
                    yield conn
                return
            with self._lock:
                if self._conn is None or getattr(self._conn, "closed", True):
                    self._conn = psycopg.connect(self._dsn, autocommit=True)
                if not self._schema_ready:
                    with self._conn.cursor() as cur:
                        cur.execute(CHECKPOINT_SCHEMA_SQL)
                    self._schema_ready = True
                try:
                    yield self._conn
                except Exception:
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    self._conn = None
                    raise

        return _ctx()

    def _connect(self):
        return self._borrow()

    def close(self) -> None:
        with self._lock:
            if self._pool and self._pool is not False:
                try:
                    self._pool.close()
                except Exception:
                    pass
                self._pool = None
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def _load_writes(self, conn: Any, thread_id: str, ns: str, ckpt_id: str) -> list[tuple[str, str, Any]]:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT task_id, channel, value_type, value_blob
                   FROM langgraph_checkpoint_writes
                   WHERE thread_id=%s AND checkpoint_ns=%s AND checkpoint_id=%s
                   ORDER BY idx ASC""",
                (thread_id, ns, ckpt_id),
            )
            rows = cur.fetchall()
        return [(task_id, ch, self.serde.loads_typed((vt, bytes(vb)))) for task_id, ch, vt, vb in rows]

    def get_tuple(self, config: dict[str, Any]) -> CheckpointTuple | None:
        thread_id, ns, ckpt_id = _thread_ns(config)
        with self._connect() as conn:
            with conn.cursor() as cur:
                if ckpt_id:
                    cur.execute(
                        """SELECT checkpoint_id, parent_checkpoint_id, checkpoint_type, checkpoint_blob,
                                  metadata_type, metadata_blob
                           FROM langgraph_checkpoints
                           WHERE thread_id=%s AND checkpoint_ns=%s AND checkpoint_id=%s""",
                        (thread_id, ns, ckpt_id),
                    )
                else:
                    cur.execute(
                        """SELECT checkpoint_id, parent_checkpoint_id, checkpoint_type, checkpoint_blob,
                                  metadata_type, metadata_blob
                           FROM langgraph_checkpoints
                           WHERE thread_id=%s AND checkpoint_ns=%s
                           ORDER BY created_at DESC, checkpoint_id DESC LIMIT 1""",
                        (thread_id, ns),
                    )
                row = cur.fetchone()
            if not row:
                return None
            cid, parent_id, ct, cb, mt, mb = row
            writes = self._load_writes(conn, thread_id, ns, cid)
        return CheckpointTuple(
            config={"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": cid}},
            checkpoint=self.serde.loads_typed((ct, bytes(cb))),
            metadata=self.serde.loads_typed((mt, bytes(mb))),
            parent_config=(
                {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": parent_id}}
                if parent_id
                else None
            ),
            pending_writes=writes,
        )

    def put(
        self,
        config: dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> dict[str, Any]:
        thread_id, ns, parent_id = _thread_ns(config)
        ckpt_id = checkpoint["id"]
        ct, cb = self.serde.dumps_typed(checkpoint)
        mt, mb = self.serde.dumps_typed(metadata)
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO langgraph_checkpoints
                   (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                    checkpoint_type, checkpoint_blob, metadata_type, metadata_blob)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id) DO UPDATE
                   SET checkpoint_type=EXCLUDED.checkpoint_type, checkpoint_blob=EXCLUDED.checkpoint_blob,
                       metadata_type=EXCLUDED.metadata_type, metadata_blob=EXCLUDED.metadata_blob""",
                (thread_id, ns, ckpt_id, parent_id, ct, cb, mt, mb),
            )
        return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": ckpt_id}}

    def put_writes(
        self,
        config: dict[str, Any],
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id, ns, ckpt_id = _thread_ns(config)
        if not ckpt_id or not writes:
            return
        with self._connect() as conn, conn.cursor() as cur:
            for idx, (channel, value) in enumerate(writes):
                mapped = WRITES_IDX_MAP.get(channel, idx)
                vt, vb = self.serde.dumps_typed(value)
                cur.execute(
                    """INSERT INTO langgraph_checkpoint_writes
                       (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, value_type, value_blob, task_path)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id, task_id, idx) DO UPDATE
                       SET channel=EXCLUDED.channel, value_type=EXCLUDED.value_type, value_blob=EXCLUDED.value_blob""",
                    (thread_id, ns, ckpt_id, task_id, mapped, channel, vt, vb, task_path),
                )

    def list(
        self,
        config: dict[str, Any] | None,
        *,
        filter: dict[str, Any] | None = None,
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if not config:
            return
        thread_id, ns, _ = _thread_ns(config)
        before_id = (before.get("configurable") or {}).get("checkpoint_id") if before else None
        results: list[CheckpointTuple] = []
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT checkpoint_id, parent_checkpoint_id, checkpoint_type, checkpoint_blob,
                              metadata_type, metadata_blob
                       FROM langgraph_checkpoints
                       WHERE thread_id=%s AND checkpoint_ns=%s
                       ORDER BY created_at DESC, checkpoint_id DESC""",
                    (thread_id, ns),
                )
                rows = cur.fetchall()
            for cid, parent_id, ct, cb, mt, mb in rows:
                if before_id and cid >= before_id:
                    continue
                metadata = self.serde.loads_typed((mt, bytes(mb)))
                if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                    continue
                writes = self._load_writes(conn, thread_id, ns, cid)
                results.append(
                    CheckpointTuple(
                        config={"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": cid}},
                        checkpoint=self.serde.loads_typed((ct, bytes(cb))),
                        metadata=metadata,
                        parent_config=(
                            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": parent_id}}
                            if parent_id
                            else None
                        ),
                        pending_writes=writes,
                    )
                )
                if limit is not None and len(results) >= limit:
                    break
        yield from results

    def delete_thread(self, thread_id: str) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM langgraph_checkpoint_writes WHERE thread_id=%s", (str(thread_id),))
            cur.execute("DELETE FROM langgraph_checkpoints WHERE thread_id=%s", (str(thread_id),))

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)

    async def aget_tuple(self, config: dict[str, Any]) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(
        self,
        config: dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: dict[str, Any],
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def alist(
        self,
        config: dict[str, Any] | None,
        *,
        filter: dict[str, Any] | None = None,
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        for item in await asyncio.to_thread(lambda: list(self.list(config, filter=filter, before=before, limit=limit))):
            yield item


def build_checkpointer(settings: Any) -> BaseCheckpointSaver:
    """Use lightweight in-run MemorySaver by default because PostgreSQL
    `session_runtime_state` is ADRS's single authoritative durable checkpoint store.

    Set `LANGGRAPH_EXTERNAL_CHECKPOINTER=true` to opt into durable Postgres/Redis
    LangGraph checkpoints (preferring durable PostgreSQL over volatile Redis).
    """
    import os
    from langgraph.checkpoint.memory import MemorySaver

    if os.environ.get("LANGGRAPH_EXTERNAL_CHECKPOINTER", "false").strip().lower() not in {"1", "true", "yes"}:
        return MemorySaver()

    db_cfg = getattr(settings, "database", None) or getattr(settings, "db", None)
    db_url = getattr(db_cfg, "url", None)
    if db_url:
        try:
            saver = PostgresCheckpointSaver(db_url)
            with saver._connect():
                pass
            return saver
        except Exception as exc:
            logger.warning("PostgreSQL checkpointer unavailable (%s); trying Redis", type(exc).__name__)

    redis_url = getattr(getattr(settings, "redis", None), "url", None)
    if redis_url:
        try:
            import redis as sync_redis

            client = sync_redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=3)
            client.ping()
            return RedisCheckpointSaver(client)
        except Exception as exc:
            logger.warning("Redis checkpointer unavailable (%s); using MemorySaver", type(exc).__name__)

    return MemorySaver()
