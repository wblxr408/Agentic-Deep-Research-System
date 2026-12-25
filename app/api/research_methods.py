"""Owner actions on versioned research-method candidates and Co-STORM perspective guidance."""
from __future__ import annotations

import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.security.auth import Principal, require_principal

router = APIRouter()


class PerspectiveGuidanceRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    guidance: str = Field(min_length=1, max_length=600)
    perspective_id: str | None = Field(default=None, min_length=1, max_length=64)


@router.get('/{session_id}/knowledge-map')
async def get_knowledge_map(session_id: UUID, principal: Principal = Depends(require_principal)):
    from app.db.connection import get_db_pool
    from app.db.research_quality import load_quality_state
    from app.research_perspectives import knowledge_map
    from app.source_lifecycle import current_synthesis_state

    try:
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            state = await load_quality_state(conn, str(session_id), principal.id)
        return knowledge_map(await current_synthesis_state(state))
    except ValueError as error:
        raise HTTPException(404 if str(error) == 'quality_task_not_found' else 409, detail=str(error)) from error


@router.post('/{session_id}/perspectives/guidance')
async def submit_perspective_guidance(
    session_id: UUID,
    payload: PerspectiveGuidanceRequest,
    principal: Principal = Depends(require_principal),
):
    """Co-STORM bounded owner guidance injection persisted into the owned task's runtime state."""
    from app.db.connection import get_db_pool
    from app.db.json import dumps_json
    from app.research_perspectives import apply_user_guidance, knowledge_map
    from app.source_lifecycle import current_synthesis_state

    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            '''SELECT s.owner_id, r.state_snapshot_json
               FROM research_sessions s
               JOIN session_runtime_state r ON r.session_id = s.id
               WHERE s.id = $1::uuid AND s.owner_id = $2::uuid
               FOR UPDATE OF r''',
            str(session_id),
            principal.id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail='Session not found')
        raw_state = row['state_snapshot_json']
        state = json.loads(raw_state) if isinstance(raw_state, str) else (dict(raw_state) if isinstance(raw_state, dict) else {})
        state.setdefault('task_id', str(session_id))
        state.setdefault('session', {})['owner_id'] = str(row['owner_id'])
        try:
            patch = apply_user_guidance(state, payload.guidance, perspective_id=payload.perspective_id)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        updated_state = {**state, **patch}
        await conn.execute(
            '''UPDATE session_runtime_state
               SET state_snapshot_json = $2::jsonb, checkpoint_seq = checkpoint_seq + 1
               WHERE session_id = $1::uuid''',
            str(session_id),
            dumps_json(updated_state),
        )
    view = knowledge_map(await current_synthesis_state(updated_state))
    return {'ok': True, 'session_id': str(session_id), 'knowledge_map': view}


@router.post('/{session_id}/workflow-candidates/{candidate_id}/save')
async def save_candidate(session_id: UUID, candidate_id: str, principal: Principal = Depends(require_principal)):
    from app.db.connection import get_db_pool
    from app.db.research_quality import load_quality_state
    from app.research_learning import save_workflow_candidate
    from app.source_lifecycle import current_synthesis_state

    try:
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            state = await load_quality_state(conn, str(session_id), principal.id)
        state = await current_synthesis_state(state)
        return await save_workflow_candidate(state, principal.id, candidate_id)
    except ValueError as error:
        reason = str(error)
        raise HTTPException(
            status_code=404 if reason in {'quality_task_not_found', 'workflow_candidate_not_found'} else 409,
            detail=reason,
        ) from error
