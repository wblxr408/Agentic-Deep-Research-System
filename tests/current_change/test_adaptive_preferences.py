"""New preference behaviour, exercised over HTTP and temporary PostgreSQL tables."""

from contextlib import asynccontextmanager
from uuid import uuid4

import asyncpg
import httpx
import pytest
from fastapi import FastAPI

from app.api import research
from app.config import get_settings
from app.db.presets import PRESET_SCHEMA_SQL
from app.research_learning import apply_preference_to_research_request
from app.security.auth import Principal, require_principal


@pytest.mark.asyncio
async def test_owner_can_learn_from_separate_reports_and_undo(monkeypatch):
    owner, other = str(uuid4()), str(uuid4())
    ids = [str(uuid4()) for _ in range(5)]
    db = await asyncpg.connect(get_settings().database.url, timeout=6)
    try:
        async with db.transaction():
            await db.execute("""
                CREATE TEMP TABLE auth_principals(id uuid PRIMARY KEY);
                CREATE TEMP TABLE research_sessions(id uuid PRIMARY KEY, owner_id uuid, status text, final_report text);
                SET LOCAL search_path TO pg_temp;
            """)
            await db.execute(PRESET_SCHEMA_SQL)
            await db.execute("INSERT INTO auth_principals VALUES ($1), ($2)", owner, other)
            await db.executemany(
                "INSERT INTO research_sessions VALUES ($1,$2,$3,'研究结果')",
                [
                    (task, other if n == 3 else owner, "paused" if n == 4 else "completed")
                    for n, task in enumerate(ids)
                ],
            )

            class Pool:
                @asynccontextmanager
                async def acquire(self):
                    yield db

            async def pool():
                return Pool()

            monkeypatch.setattr(research, "get_db_pool", pool)
            app = FastAPI()
            app.include_router(research.router)
            app.dependency_overrides[require_principal] = lambda: Principal(owner, "writer", "session")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                url = "/api/v1/research/preferences/me"

                async def download(index):
                    return await client.post(
                        url + "/feedback",
                        json={"action": "download", "session_id": ids[index], "format": "tex_pdf"},
                    )

                start = await client.put(
                    url, json={"learn_from_exports": True, "expected_version": 0, "preferred_depth": "long"}
                )
                assert start.status_code == 200, start.text
                assert (await download(3)).status_code == 404
                assert (await download(4)).status_code == 404
                one = (await download(0)).json()
                assert (await download(0)).json()["version"] == one["version"]
                assert (await download(1)).json()["suggestion"] is None
                third = (await download(2)).json()
                assert third["suggestion"] == {"format": "tex_pdf", "count": 3}
                assert (await client.put(url, json={"expected_version": one["version"]})).status_code == 409
                adopted = (
                    await client.post(
                        url + "/feedback",
                        json={"action": "accept", "format": "tex_pdf", "expected_version": third["version"]},
                    )
                ).json()
                assert adopted["suggestion"] is None
                default, _ = apply_preference_to_research_request(
                    research.ResearchRequest(query="整理行业发展报告"), adopted
                )
                assert default.delivery.formats == ("markdown", "tex_pdf") and default.output_length == "long"
                explicit, _ = apply_preference_to_research_request(
                    research.ResearchRequest(query="整理行业发展报告", delivery={"formats": ["html"]}),
                    adopted,
                )
                assert explicit.delivery.formats == ("html",)
                reset = await client.put(url, json={"expected_version": adopted["version"]})
                assert reset.status_code == 200
                assert (await download(1)).json()["version"] == reset.json()["version"]
                restarted = (
                    await client.put(
                        url, json={"learn_from_exports": True, "expected_version": reset.json()["version"]}
                    )
                ).json()
                assert restarted["suggestion"] is None
                for index in range(3):
                    result = (await download(index)).json()
                dismissed = await client.post(
                    url + "/feedback",
                    json={"action": "dismiss", "format": "tex_pdf", "expected_version": result["version"]},
                )
                assert dismissed.status_code == 200
                assert (await download(2)).json()["suggestion"] is None
                assert not (await client.get(url)).json()["preferences"].get("preferred_report_format")
    finally:
        await db.close()


def test_corrupted_local_history_cannot_enable_suggestions_or_erase_manual_choices():
    from app.db.presets import _preference_record
    from datetime import datetime, timezone

    row = {
        "version": 3,
        "updated_at": datetime.now(timezone.utc),
        "preferences": {
            "preferred_depth": "long",
            "learn_from_exports": True,
            "_recent_exports": [["one", "pptx"], ["one", "pptx"], ["one", "pptx"], ["lost"], None],
        },
    }
    response, _ = _preference_record(row, "reader")
    assert response["suggestion"] is None and response["preferences"] == {
        "preferred_depth": "long",
        "learn_from_exports": True,
    }
