"""Product-layer research API routes: follow-up Q&A, inline edit, CRUD, docx, sharing, diff & schedules."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.db.connection import get_db_pool
from app.research_product import (
    answer_report_followup,
    compute_next_run,
    compute_report_diff,
    generate_share_token,
    hash_passcode,
    hash_share_token,
    verify_passcode,
)
from app.security.auth import Principal, get_principal

router = APIRouter(prefix="/api/v1/research", tags=["research-product"])
principal_dependency = Depends(get_principal)


def _owner_uuid(principal: Principal) -> uuid.UUID:
    return uuid.UUID(str(principal.id))


class SessionMetaPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=240)
    pinned: bool | None = None
    folder: str | None = Field(default=None, max_length=80)
    tags: list[str] | None = Field(default=None, max_length=12)


class FollowUpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=2, max_length=3000)
    selected_text: str | None = Field(default=None, max_length=4000)
    action: Literal["ask", "expand", "concise", "verify", "rewrite"] = "ask"


class ManualEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_markdown: str = Field(min_length=10, max_length=400_000)
    edit_note: str | None = Field(default=None, max_length=240)


class ShareLinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_in_hours: int | None = Field(default=168, ge=1, le=8760)
    passcode: str | None = Field(default=None, min_length=4, max_length=64)


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=240)
    query: str = Field(min_length=5, max_length=4000)
    scope_tier: Literal["pilot", "standard", "comprehensive", "deep_web"] = "standard"
    cadence: Literal["daily", "weekly", "monthly"] = "weekly"
    webhook_url: str | None = Field(default=None, max_length=1000)
    setup_json: dict[str, Any] = Field(default_factory=dict)


class SchedulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=2, max_length=240)
    query: str | None = Field(default=None, min_length=5, max_length=4000)
    scope_tier: Literal["pilot", "standard", "comprehensive", "deep_web"] | None = None
    cadence: Literal["daily", "weekly", "monthly"] | None = None
    enabled: bool | None = None
    webhook_url: str | None = Field(default=None, max_length=1000)


def _normalize_citations(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []


def _parse_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


# ----------------------------------------------------------------------------
# 1. Cross-Report Structural & Citation Diff (registered BEFORE /{session_id})
# ----------------------------------------------------------------------------
@router.get("/diff")
async def diff_research_reports(
    left: uuid.UUID = Query(...),
    right: uuid.UUID = Query(...),
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, user_query, final_report, citations, review_status, created_at, completed_at
            FROM research_sessions
            WHERE id = ANY($1::uuid[]) AND owner_id = $2::uuid
            """,
            [left, right],
            owner_id,
        )
    by_id = {row["id"]: row for row in rows}
    if left not in by_id or right not in by_id:
        raise HTTPException(status_code=404, detail="research_session_not_found")
    l_row, r_row = by_id[left], by_id[right]
    l_meta_obj = _parse_json_obj(l_row["review_status"]).get("user_meta") or {}
    r_meta_obj = _parse_json_obj(r_row["review_status"]).get("user_meta") or {}
    return compute_report_diff(
        str(l_row["final_report"] or ""),
        str(r_row["final_report"] or ""),
        left_citations=_normalize_citations(l_row["citations"]),
        right_citations=_normalize_citations(r_row["citations"]),
        left_meta={
            "session_id": str(left),
            "title": l_meta_obj.get("title") or l_row["user_query"],
            "completed_at": l_row["completed_at"].isoformat() if l_row["completed_at"] else None,
        },
        right_meta={
            "session_id": str(right),
            "title": r_meta_obj.get("title") or r_row["user_query"],
            "completed_at": r_row["completed_at"].isoformat() if r_row["completed_at"] else None,
        },
    )


# ----------------------------------------------------------------------------
# 2. Scheduled Recurring Research Monitors (registered BEFORE /{session_id})
# ----------------------------------------------------------------------------
@router.get("/schedules")
async def list_schedules(principal: Principal = principal_dependency):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id::text, title, query, scope_tier, cadence, enabled,
                   next_run_at, last_run_at, last_session_id::text, webhook_url, created_at, updated_at
            FROM research_schedules
            WHERE owner_id = $1::uuid
            ORDER BY enabled DESC, next_run_at ASC
            """,
            owner_id,
        )
    return {
        "items": [
            {
                "id": r["id"],
                "title": r["title"],
                "query": r["query"],
                "scope_tier": r["scope_tier"],
                "cadence": r["cadence"],
                "enabled": bool(r["enabled"]),
                "next_run_at": r["next_run_at"].isoformat() if r["next_run_at"] else None,
                "last_run_at": r["last_run_at"].isoformat() if r["last_run_at"] else None,
                "last_session_id": r["last_session_id"],
                "has_webhook": bool(r["webhook_url"]),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    }


@router.post("/schedules", status_code=status.HTTP_201_CREATED)
async def create_schedule(payload: ScheduleCreate, principal: Principal = principal_dependency):
    owner_id = _owner_uuid(principal)
    if payload.webhook_url:
        from app.security.egress import validate_outbound_url
        try:
            validate_outbound_url(payload.webhook_url.strip())
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"invalid_webhook_url:{exc}") from None

    next_run = compute_next_run(payload.cadence)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO research_schedules (owner_id, title, query, scope_tier, cadence, next_run_at, webhook_url, setup_json)
            VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8::jsonb)
            RETURNING id::text, title, query, scope_tier, cadence, enabled, next_run_at, created_at
            """,
            owner_id,
            payload.title.strip(),
            payload.query.strip(),
            payload.scope_tier,
            payload.cadence,
            next_run,
            payload.webhook_url.strip() if payload.webhook_url else None,
            json.dumps(payload.setup_json or {}),
        )
    return {
        "id": row["id"],
        "title": row["title"],
        "query": row["query"],
        "scope_tier": row["scope_tier"],
        "cadence": row["cadence"],
        "enabled": bool(row["enabled"]),
        "next_run_at": row["next_run_at"].isoformat() if row["next_run_at"] else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


@router.patch("/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: uuid.UUID,
    payload: SchedulePatch,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    if payload.webhook_url:
        from app.security.egress import validate_outbound_url
        try:
            validate_outbound_url(payload.webhook_url.strip())
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"invalid_webhook_url:{exc}") from None

    pool = await get_db_pool()
    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT * FROM research_schedules WHERE id = $1::uuid AND owner_id = $2::uuid",
            schedule_id,
            owner_id,
        )
        if not existing:
            raise HTTPException(status_code=404, detail="schedule_not_found")
        next_cadence = payload.cadence or existing["cadence"]
        next_run = compute_next_run(next_cadence) if payload.cadence else existing["next_run_at"]
        row = await conn.fetchrow(
            """
            UPDATE research_schedules
            SET title = $3,
                query = $4,
                scope_tier = $5,
                cadence = $6,
                enabled = $7,
                webhook_url = $8,
                next_run_at = $9,
                updated_at = NOW()
            WHERE id = $1::uuid AND owner_id = $2::uuid
            RETURNING id::text, title, query, scope_tier, cadence, enabled, next_run_at, last_run_at, last_session_id::text
            """,
            schedule_id,
            owner_id,
            payload.title.strip() if payload.title is not None else existing["title"],
            payload.query.strip() if payload.query is not None else existing["query"],
            payload.scope_tier or existing["scope_tier"],
            next_cadence,
            payload.enabled if payload.enabled is not None else existing["enabled"],
            payload.webhook_url.strip() if payload.webhook_url is not None else existing["webhook_url"],
            next_run,
        )
    return {
        "id": row["id"],
        "title": row["title"],
        "query": row["query"],
        "scope_tier": row["scope_tier"],
        "cadence": row["cadence"],
        "enabled": bool(row["enabled"]),
        "next_run_at": row["next_run_at"].isoformat() if row["next_run_at"] else None,
        "last_run_at": row["last_run_at"].isoformat() if row["last_run_at"] else None,
        "last_session_id": row["last_session_id"],
    }


@router.delete("/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(schedule_id: uuid.UUID, principal: Principal = principal_dependency):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM research_schedules WHERE id = $1::uuid AND owner_id = $2::uuid",
            schedule_id,
            owner_id,
        )
    if result.endswith(" 0"):
        raise HTTPException(status_code=404, detail="schedule_not_found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ----------------------------------------------------------------------------
# 3. Public Read-Only Shared Report View (registered BEFORE /{session_id})
# ----------------------------------------------------------------------------
@router.get("/shared/{token}")
async def read_shared_report(
    token: str,
    x_share_passcode: str | None = Header(default=None, alias="X-Share-Passcode"),
):
    if not token or len(token) < 16 or len(token) > 128:
        raise HTTPException(status_code=404, detail="share_link_not_found")
    t_hash = hash_share_token(token)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT l.id, l.passcode_hash, l.expires_at, l.revoked_at, l.view_count,
                   s.id::text AS session_id, s.user_query, s.final_report, s.citations,
                   s.review_status, s.completed_at, s.created_at
            FROM research_share_links l
            JOIN research_sessions s ON s.id = l.session_id
            WHERE l.token_hash = $1
            """,
            t_hash,
        )
        if not row or row["revoked_at"] is not None:
            raise HTTPException(status_code=404, detail="share_link_not_found")
        if row["expires_at"] is not None and row["expires_at"] < datetime.now(timezone.utc).replace(tzinfo=None):
            raise HTTPException(status_code=410, detail="share_link_expired")
        if row["passcode_hash"]:
            if not x_share_passcode:
                raise HTTPException(status_code=401, detail="share_passcode_required")
            if not verify_passcode(x_share_passcode, row["passcode_hash"]):
                raise HTTPException(status_code=403, detail="share_passcode_invalid")
        await conn.execute(
            "UPDATE research_share_links SET view_count = view_count + 1 WHERE id = $1::uuid",
            row["id"],
        )

    review_status = _parse_json_obj(row["review_status"])
    user_meta = review_status.get("user_meta") if isinstance(review_status.get("user_meta"), dict) else {}
    citations = _normalize_citations(row["citations"])
    safe_citations = [
        {
            "citation_id": str(c.get("citation_id") or f"citation:{i}"),
            "source_url": str(c.get("source_url") or ""),
            "source_title": str(c.get("source_title") or ""),
            "source_type": str(c.get("source_type") or "web"),
            "extracted_evidence": str(c.get("extracted_evidence") or "")[:600],
        }
        for i, c in enumerate(citations, start=1)
    ]
    return {
        "session_id": row["session_id"],
        "title": user_meta.get("title") or row["user_query"],
        "query": row["user_query"],
        "report": row["final_report"] or "",
        "citations": safe_citations,
        "completed_at": row["completed_at"].isoformat() if row["completed_at"] else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
        "view_count": int(row["view_count"] or 0) + 1,
        "read_only": True,
    }


# ----------------------------------------------------------------------------
# 4. Session Lifecycle CRUD (Rename, Pin/Star, Folder, Tags, Delete)
# ----------------------------------------------------------------------------
@router.patch("/{session_id}")
async def patch_research_session(
    session_id: uuid.UUID,
    payload: SessionMetaPatch,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT review_status, user_query FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid",
            session_id,
            owner_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="research_session_not_found")
        review_status = _parse_json_obj(row["review_status"])
        user_meta = dict(review_status.get("user_meta") or {})
        if payload.title is not None:
            user_meta["title"] = payload.title.strip()
        if payload.pinned is not None:
            user_meta["pinned"] = bool(payload.pinned)
        if payload.folder is not None:
            user_meta["folder"] = payload.folder.strip()
        if payload.tags is not None:
            user_meta["tags"] = [t.strip() for t in payload.tags if t and t.strip()][:12]
        review_status["user_meta"] = user_meta
        await conn.execute(
            """
            UPDATE research_sessions
            SET review_status = $3::jsonb, updated_at = NOW()
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
            json.dumps(review_status),
        )
    return {
        "session_id": str(session_id),
        "title": user_meta.get("title") or row["user_query"],
        "pinned": bool(user_meta.get("pinned")),
        "folder": user_meta.get("folder") or "",
        "tags": user_meta.get("tags") or [],
    }


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_research_session(session_id: uuid.UUID, principal: Principal = principal_dependency):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        exists = await conn.fetchval(
            "SELECT 1 FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid",
            session_id,
            owner_id,
        )
        if not exists:
            raise HTTPException(status_code=404, detail="research_session_not_found")
        for stmt in (
            "DELETE FROM research_share_links WHERE session_id = $1::uuid",
            "DELETE FROM citations WHERE session_id = $1::uuid",
            "DELETE FROM tool_call_audit WHERE session_id = $1::uuid",
            "DELETE FROM approval_requests WHERE session_id = $1::uuid",
            "DELETE FROM session_runtime_state WHERE session_id = $1::uuid",
            "DELETE FROM session_budget_state WHERE session_id = $1::uuid",
        ):
            try:
                await conn.execute(stmt, session_id)
            except Exception:
                pass
        await conn.execute(
            "DELETE FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid",
            session_id,
            owner_id,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ----------------------------------------------------------------------------
# 5. Word (.docx) Publication Export
# ----------------------------------------------------------------------------
@router.get("/{session_id}/report.docx")
async def download_report_docx(session_id: uuid.UUID, principal: Principal = principal_dependency):
    from app.report_docx import export_report_docx

    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT user_query, final_report, citations, review_status
            FROM research_sessions
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="research_session_not_found")
    report_md = str(row["final_report"] or "").strip()
    if not report_md:
        raise HTTPException(status_code=409, detail="report_not_ready")
    review_status = _parse_json_obj(row["review_status"])
    user_meta = review_status.get("user_meta") if isinstance(review_status.get("user_meta"), dict) else {}
    title = str(user_meta.get("title") or row["user_query"] or "Research Report")
    citations = _normalize_citations(row["citations"])
    payload = await asyncio.to_thread(export_report_docx, report_md, title=title, citations=citations)
    return Response(
        payload,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="research-{session_id}.docx"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ----------------------------------------------------------------------------
# 6. Grounded Report Follow-Up Q&A & Inline Manual Edit
# ----------------------------------------------------------------------------
@router.post("/{session_id}/report/ask")
async def ask_report_followup(
    session_id: uuid.UUID,
    payload: FollowUpRequest,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT final_report, citations
            FROM research_sessions
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
        )
    if not row:
        raise HTTPException(status_code=404, detail="research_session_not_found")
    report_md = str(row["final_report"] or "").strip()
    if not report_md:
        raise HTTPException(status_code=409, detail="report_not_ready")
    citations = _normalize_citations(row["citations"])
    return await answer_report_followup(
        question=payload.question.strip(),
        report=report_md,
        citations=citations,
        selected_text=payload.selected_text,
        action=payload.action,
        user_id=str(principal.id),
    )


@router.patch("/{session_id}/report/manual-edit")
async def save_manual_report_edit(
    session_id: uuid.UUID,
    payload: ManualEditRequest,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT final_report, review_status
            FROM research_sessions
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="research_session_not_found")
        review_status = _parse_json_obj(row["review_status"])
        if "original_report" not in review_status and row["final_report"]:
            # Preserve the first AI-generated draft so users can restore anytime.
            review_status["original_report"] = str(row["final_report"])
        edits = list(review_status.get("manual_edits") or [])
        edits.append({
            "edited_at": datetime.now(timezone.utc).isoformat(),
            "note": payload.edit_note or "Pre-export manual edit",
            "char_count": len(payload.report_markdown),
        })
        review_status["manual_edits"] = edits[-20:]
        await conn.execute(
            """
            UPDATE research_sessions
            SET final_report = $3, review_status = $4::jsonb, updated_at = NOW()
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
            payload.report_markdown,
            json.dumps(review_status),
        )
    return {
        "session_id": str(session_id),
        "saved": True,
        "char_count": len(payload.report_markdown),
        "edit_count": len(review_status["manual_edits"]),
        "has_original": bool(review_status.get("original_report")),
    }


@router.post("/{session_id}/report/reset-original")
async def reset_report_to_original(
    session_id: uuid.UUID,
    principal: Principal = principal_dependency,
):
    """Restore the preserved pre-edit original report markdown for this session."""
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT final_report, review_status
            FROM research_sessions
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="research_session_not_found")
        review_status = _parse_json_obj(row["review_status"])
        original = review_status.get("original_report")
        if not isinstance(original, str) or not original.strip():
            return {"session_id": str(session_id), "restored": False, "report_markdown": row["final_report"] or ""}
        await conn.execute(
            """
            UPDATE research_sessions
            SET final_report = $3, updated_at = NOW()
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
            original,
        )
    return {"session_id": str(session_id), "restored": True, "report_markdown": original}


# ----------------------------------------------------------------------------
# 7. Owner Read-Only Share Link Management
# ----------------------------------------------------------------------------
@router.get("/{session_id}/shares")
async def list_share_links(session_id: uuid.UUID, principal: Principal = principal_dependency):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id::text, token_preview, (passcode_hash IS NOT NULL) AS protected,
                   expires_at, revoked_at, view_count, created_at
            FROM research_share_links
            WHERE session_id = $1::uuid AND owner_id = $2::uuid AND revoked_at IS NULL
            ORDER BY created_at DESC
            """,
            session_id,
            owner_id,
        )
    return {
        "items": [
            {
                "id": r["id"],
                "token_preview": r["token_preview"],
                "protected": bool(r["protected"]),
                "expires_at": r["expires_at"].isoformat() if r["expires_at"] else None,
                "view_count": int(r["view_count"] or 0),
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            }
            for r in rows
        ]
    }


@router.post("/{session_id}/shares", status_code=status.HTTP_201_CREATED)
async def create_share_link(
    session_id: uuid.UUID,
    payload: ShareLinkCreate,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        has_report = await conn.fetchval(
            """
            SELECT (final_report IS NOT NULL AND length(btrim(final_report)) > 0)
            FROM research_sessions
            WHERE id = $1::uuid AND owner_id = $2::uuid
            """,
            session_id,
            owner_id,
        )
        if has_report is None:
            raise HTTPException(status_code=404, detail="research_session_not_found")
        if not has_report:
            raise HTTPException(status_code=409, detail="report_not_ready")

        raw_token, t_hash, preview = generate_share_token()
        p_hash = hash_passcode(payload.passcode) if payload.passcode else None
        expires_at = (
            (datetime.now(timezone.utc) + timedelta(hours=payload.expires_in_hours)).replace(tzinfo=None)
            if payload.expires_in_hours
            else None
        )
        row = await conn.fetchrow(
            """
            INSERT INTO research_share_links (session_id, owner_id, token_hash, token_preview, passcode_hash, expires_at)
            VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6)
            RETURNING id::text, created_at
            """,
            session_id,
            owner_id,
            t_hash,
            preview,
            p_hash,
            expires_at,
        )
    return {
        "id": row["id"],
        "token": raw_token,
        "token_preview": preview,
        "protected": bool(p_hash),
        "expires_at": expires_at.isoformat() if expires_at else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


@router.delete("/{session_id}/shares/{share_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_share_link(
    session_id: uuid.UUID,
    share_id: uuid.UUID,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            """
            UPDATE research_share_links
            SET revoked_at = NOW()
            WHERE id = $1::uuid AND session_id = $2::uuid AND owner_id = $3::uuid AND revoked_at IS NULL
            """,
            share_id,
            session_id,
            owner_id,
        )
    if result.endswith(" 0"):
        raise HTTPException(status_code=404, detail="share_link_not_found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
