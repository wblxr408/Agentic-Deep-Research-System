"""The large report detail must expose the same owner and export views."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder

from app import disclosure
from app.api import research
from app.security import dlp


def test_disclosure_keeps_per_field_rules_and_changes_between_requests(monkeypatch):
    sample = " ".join(f"word{i}" for i in range(25))
    url = "https://example.org/article?access_token=test"
    repeated = {"abstract": sample, "access_token": sample, "source_url": url, "caption": url}
    data = {"report": sample, "organization_result": {"drafts": [repeated] * 25}}
    monkeypatch.setattr(dlp, "_PROMPT_NGRAMS", set())
    first = disclosure.research_result_projection(data)
    assert first["report"] == sample and not first["disclosure"]["requires_reaudit"]
    drafts = first["organization_result"]["drafts"]
    assert drafts[0]["abstract"] == sample and drafts[0]["access_token"] == disclosure.REDACTED
    assert drafts[0]["source_url"] == "" and "access_token=test" not in drafts[0]["caption"]
    drafts[0]["abstract"] = "changed"
    assert drafts[1]["abstract"] == repeated["abstract"] == sample
    dlp.register_system_prompt(sample)
    second = disclosure.research_result_projection(data)
    assert second["report"] == "[internal_prompt_disclosure_blocked]"
    assert second["disclosure"]["requires_reaudit"]
    assert second["report_audit"]["needs_review"]


@pytest.mark.asyncio
async def test_detail_http_preserves_result_and_export_with_owner_boundary(monkeypatch):
    task, owner, other = uuid4(), str(uuid4()), str(uuid4())
    principal = research.Principal(owner, "reader", "session")
    date = datetime(2026, 1, 1, tzinfo=timezone.utc)
    excerpt = {"body": "原始公开段落 " * 60, "password": "hidden-example", "_sa_private": "not exposed"}
    row = {
        "id": task, "created_at": date, "completed_at": date, "execution_id": None,
        "status": "completed", "final_report": "# Study\n\nScientific text.", "user_query": "Study",
        "agent_trace": [], "citations": [], "request_payload": {"channels": ["web"]},
        "review_status": {"organization_result": {"report_section_drafts": {"draft": [excerpt] * 80}}},
    }
    citations = [{"citation_id": "s:1", "source_url": "https://example.org/study",
                  "source_type": "web", "source_title": "Title", "access_timestamp": date,
                  "relevance_score": Decimal("0.875"), "extracted_evidence": "Evidence"}]

    async def read(query, sid, oid):
        return row if (sid, oid) == (str(task), owner) else None

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(transaction=transaction, fetchrow=read,
                              fetch=AsyncMock(side_effect=[citations, [], []]))

    monkeypatch.setattr(research, "get_db_pool", AsyncMock(return_value=SimpleNamespace(acquire=acquire)))
    monkeypatch.setattr("app.research_jobs.reconcile", AsyncMock())
    app = FastAPI()
    app.include_router(research.router)
    app.dependency_overrides[research.require_principal] = lambda: principal
    expected = await research.get_research_result(str(task), principal)
    assert isinstance(expected, dict)
    path = f"/api/v1/research/{task}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.get(path)
        assert response.status_code == 200 and response.headers["content-type"] == "application/json"
        payload = response.json()
        assert payload == jsonable_encoder(expected)
        export = payload["export_view"]
        assert export["organization_result"] == payload["organization_result"]
        assert export["research_record"]["stored_report"] == payload["report"]
        assert "restart_parameters" not in export and payload["restart_parameters"]["channels"] == ["web"]
        assert payload["citations"][0]["access_timestamp"] == date.isoformat()
        assert b"hidden-example" not in response.content and b"not exposed" not in response.content
        app.dependency_overrides[research.require_principal] = lambda: research.Principal(other, "other", "session")
        assert (await client.get(path)).status_code == 404
