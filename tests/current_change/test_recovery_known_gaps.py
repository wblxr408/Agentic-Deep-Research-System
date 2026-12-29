"""Previously rejected public leads must remain excluded on automatic recovery."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app import research_recovery as recovery
from app.graph.state import Evidence
from app.research_context import CONTEXT_PACKING_VERSION, QUESTION_SEED_VERSION, analysis_binding


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["unchanged", "new_gap", "content", "checkpoint"])
async def test_recheck_user_control_only_after_matching_permitted_material(monkeypatch, change):
    from app.graph import compiler
    from app.db import connection
    from app import execution_control
    from copy import deepcopy

    good = Evidence(evidence_id="ok", source_url="https://example.org/paper", source_title="paper",
                    content="Documented result", collected_by="browser", acquisition={"coverage": "full_text"})
    lead = Evidence(evidence_id="gap", source_url="http://localhost/blocked", source_title="excluded",
                    content="Never admitted", collected_by="browser", acquisition={"coverage": "discovery_only"})
    state = {"collected_evidence": [lead.model_dump(), good.model_dump()],
             "evidence_access_gaps": [{"evidence_id": "gap", "reason": "current_public_source_scope_not_established"}],
             "analysis_workflow": {"question_seed_version": QUESTION_SEED_VERSION,
                 "context_packing_version": CONTEXT_PACKING_VERSION, "status": "paused",
                 "binding": analysis_binding("question", None, None, [], [good])}}
    if change == "new_gap":
        state["evidence_access_gaps"] = []
    if change == "content":
        state["collected_evidence"][1]["content"] = "Different result"
    saved = deepcopy(state)
    if change == "checkpoint":
        saved["evidence_access_gaps"] = []
    monkeypatch.setattr(compiler, "_synthesis_question", lambda *_: "question")
    monkeypatch.setattr(compiler, "_skill_prompt", lambda *_: None)
    monkeypatch.setattr(compiler, "_agent_skill_hints", lambda *_: [])
    monkeypatch.setattr(recovery, "recovery_eligible", lambda *_: True)
    monkeypatch.setattr(recovery, "recovery_plan", lambda *_: {})
    monkeypatch.setattr(recovery, "diagnose_stop", lambda *_: {})
    monkeypatch.setattr(execution_control, "current_control", lambda: SimpleNamespace(
        binding={"session_id": "session", "owner_id": "owner", "execution_id": "run"}, check=lambda: None))

    @asynccontextmanager
    async def transaction():
        yield pool

    async def fetchrow(*args):
        return {"execution_id": "run", "status": "paused", "state_snapshot_json": saved,
                "review_status": {"user_control": {"state": "requested"}}}

    pool = SimpleNamespace(acquire=transaction, transaction=transaction, fetchrow=fetchrow)
    async def get_pool():
        return pool
    monkeypatch.setattr(connection, "get_db_pool", get_pool)
    result = await recovery.automatic_recovery_node(state)
    reason = result["review_status"]["automatic_recovery_blocked"]
    if change == "unchanged":
        assert "暂停请求" in reason
    else:
        assert "已变化" in reason or "不匹配" in reason
    assert state["collected_evidence"][0]["evidence_id"] == "gap"
