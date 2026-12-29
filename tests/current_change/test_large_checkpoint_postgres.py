"""Opt-in full checkpoint write/read under the 768 MiB public-research DB limit."""
import json
import os
import re
import secrets
import subprocess
from uuid import uuid4

import pytest


def _page(index):
    paragraphs = [f"Page {index} paragraph {n} 正文测量条件 and test data" for n in range(180)]
    blocks = []
    offset = 0
    for n, text in enumerate(paragraphs):
        blocks.append({
            "block_id": f"block:{n}", "kind": "paragraph", "raw_text": text,
            "start": offset, "end": offset + len(text),
            "source_locator": {"page": n // 12 + 1, "bbox": [63.0, 59.995, 532.35, 68.23]},
            "normalization_map": [{"start": 0, "end": len(text), "raw_start": 0, "raw_end": len(text)}],
            "extraction_method": "pdfplumber_bbox_layout", "reading_order": "column_and_coordinate_ordered",
        })
        offset += len(text) + 1
    return {"content": "\n".join(paragraphs), "source_url": f"https://example.org/{index}",
            "source_type": "web", "evidence_id": f"page{index}",
            "acquisition": {"coverage": "full_text", "format": "pdf", "blocks": blocks}}


@pytest.mark.skipif(os.getenv("ADRS_TEST_BOUNDED_PG") != "1", reason="requires isolated local pgvector image")
@pytest.mark.asyncio
async def test_large_reading_retains_verbatim_text_and_layout_after_two_checkpoints(monkeypatch):
    from types import SimpleNamespace
    from app.db import connection
    from app.db.connection import close_db, init_db
    from app.governance.runtime import RuntimePersistence

    def docker(*args, **kwargs):
        return subprocess.check_output(["docker", *args], text=True, timeout=90, **kwargs).strip()

    assert connection._db_pool is None
    password = secrets.token_hex(24)
    cid = docker("run", "--pull=never", "--rm", "-d", "--memory=768m", "--memory-swap=768m", "--shm-size=128m",
                 "-p", "127.0.0.1::5432", "--env", "POSTGRES_PASSWORD", "pgvector/pgvector:pg16",
                 env={**os.environ, "POSTGRES_PASSWORD": password})
    assert re.fullmatch("[0-9a-f]{64}", cid)
    try:
        host = docker("port", cid, "5432/tcp")
        assert re.fullmatch(r"127\.0\.0\.1:\d+", host)
        settings = SimpleNamespace(database=SimpleNamespace(url=f"postgresql://postgres:{password}@{host}/postgres"),
                                   rag=SimpleNamespace(embed_dimension=384))
        monkeypatch.setattr(connection, "get_settings", lambda: settings)
        docker("exec", cid, "sh", "-ec", "until pg_isready -h 127.0.0.1 -U postgres -q; do sleep 0.2; done")
        pool = await init_db(min_size=1, max_size=2)
        session, owner, execution = (str(uuid4()) for _ in range(3))
        await pool.execute("INSERT INTO research_sessions(id, owner_id, execution_id, user_query) "
                           "VALUES ($1, $2, $3, 'layout')", session, owner, execution)
        state = {"session": {"owner_id": owner, "execution_id": execution, "checkpoint_seq": 10},
                 "task_id": session, "status": "running", "collected_evidence": [_page(n) for n in range(240)]}
        runtime = RuntimePersistence()
        assert await runtime.persist_runtime_snapshot(session_id=session, state=state)
        state["session"]["checkpoint_seq"] = 9
        state["analysis"] = "latest result"
        assert await runtime.persist_runtime_snapshot(session_id=session, state=state)
        saved = json.loads(await pool.fetchval(
            "SELECT state_snapshot_json FROM session_runtime_state WHERE session_id=$1", session))
        assert saved["session"]["checkpoint_seq"] == 10
        assert saved["analysis"] == "latest result"
        assert saved["collected_evidence"] == state["collected_evidence"]
        ledger = saved["evidence_ledger"]
        for page in saved["collected_evidence"]:
            event = ledger["events"][page["evidence_id"]]
            version = ledger["sources"][event["source_id"]]["versions"][event["version_id"]]
            assert version["content"] == page["content"]
            assert version["acquisition"] == page["acquisition"]
        print("DB peak MiB", int(docker("exec", cid, "cat", "/sys/fs/cgroup/memory.peak")) // 2**20)
    finally:
        try:
            await close_db()
        finally:
            docker("stop", "--timeout", "5", cid)
