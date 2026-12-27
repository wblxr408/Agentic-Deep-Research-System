"""Measure the cold public research path in isolation from other test modules."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys


def _private_mib():
    if sys.platform != "win32":
        return None
    import ctypes as ct
    from ctypes import wintypes

    class MemoryCounters(ct.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
            ("counters", ct.c_size_t * 8), ("private", ct.c_size_t),
        ]

    counters = MemoryCounters()
    counters.cb = ct.sizeof(counters)
    if not ct.windll.kernel32.K32GetProcessMemoryInfo(
        wintypes.HANDLE(-1), ct.byref(counters), counters.cb
    ):
        raise ct.WinError()
    return counters.private / (1024 * 1024)


async def _preview():
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import httpx
    from app.main import app
    from app.api import research
    from app.security.auth import Principal, require_principal

    class Store:
        @asynccontextmanager
        async def acquire(self):
            yield self

    owner = Principal(str(uuid4()), "writer", "session")
    app.dependency_overrides[require_principal] = lambda: owner
    research.get_db_pool = AsyncMock(return_value=Store())
    research.load_user_preference = AsyncMock(return_value=None)
    research.get_skill_registry = lambda _: SimpleNamespace(resolve_for_session=AsyncMock(
        return_value=SimpleNamespace(as_dict=lambda: {"resolved_skills": []})))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://127.0.0.1") as client:
        response = await client.post("/api/v1/research/understanding", json={
            "query": "比较 RDMA 和 TCP 混部时的拥塞控制方案，核对公开实验原文。",
            "channels": ["web"], "use_internal_docs": False, "output_length": "long",
            "query_options": {"depth": "deep", "scope_tier": "deep_web", "target_source_cap": 120},
        })
        response.raise_for_status()
        preview = response.json()
    scope = preview["scope_contract"]
    return {"sources": preview["research_preview"]["source_kinds"], "cap": scope["max_sources"],
            "tier": scope["tier"], "private_mib": _private_mib(), "torch_loaded": "torch" in sys.modules}


def test_public_preview_plans_full_web_coverage_without_local_embedding_memory():
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(__file__).resolve())],
        cwd=root, env={**os.environ, "PYTHONPATH": str(root), "SECURITY_AUTH_ENABLED": "false",
                       "SECURITY_ENVIRONMENT": "development", "PYTHONNOUSERSITE": "1"},
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert result.returncode == 0, result.stderr[-1800:]
    preview = json.loads(result.stdout.splitlines()[-1])
    assert preview["tier"] == "deep_web" and preview["cap"] == 120
    assert "public_web" in preview["sources"] and "task_documents" not in preview["sources"]
    print(preview)
    if preview["private_mib"] is not None:
        # A cold preview used over 1 GiB per Windows process before any page was read.
        assert preview["private_mib"] < 512, preview
    assert not preview["torch_loaded"], preview


if __name__ == "__main__":
    print(json.dumps(asyncio.run(_preview())))
