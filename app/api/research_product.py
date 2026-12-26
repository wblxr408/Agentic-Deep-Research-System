"""Product-layer research API routes: follow-up Q&A, inline edit, CRUD, docx, sharing, diff & schedules."""

from __future__ import annotations

import asyncio
import json
import uuid

import asyncpg
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.db.connection import get_db_pool
from app.research_delivery import audited_revision, report_digest, build_delivery_view, report_for_reading
from app.disclosure import projection, research_result_projection, report_history_projection
from app.research_product import (
    answer_report_followup,
    compute_next_run,
    schedule_utc,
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


class ReportRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_report_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ManualEditRequest(ReportRevision):
    report_markdown: str = Field(min_length=10, max_length=400_000)
    edit_note: str | None = Field(default=None, max_length=240)


class ShareLinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expires_in_hours: int | None = Field(default=168, ge=1, le=8760)
    passcode: str | None = Field(default=None, min_length=4, max_length=64)


def _nonblank_schedule_query(value: str) -> str:
    if len(value.strip()) < 5:
        raise ValueError("query needs at least five non-padding characters")
    return value.strip()


ScheduleQuery = Annotated[str, Field(min_length=5, max_length=2000), AfterValidator(_nonblank_schedule_query)]


def _schedule_iso(value: datetime | None) -> str | None:
    return schedule_utc(value).isoformat() if value is not None else None


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=240)
    query: ScheduleQuery
    scope_tier: Literal["pilot", "standard", "comprehensive", "deep_web"] = "standard"
    cadence: Literal["daily", "weekly", "monthly"] = "weekly"
    webhook_url: str | None = Field(default=None, max_length=1000)
    setup_json: dict[str, Any] = Field(default_factory=dict)


class SchedulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=2, max_length=240)
    query: ScheduleQuery | None = None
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
    return await asyncio.to_thread(compute_report_diff,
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
                   next_run_at, last_run_at, last_session_id::text, webhook_url, created_at, updated_at, last_error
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
                "next_run_at": _schedule_iso(r["next_run_at"]),
                "last_run_at": _schedule_iso(r["last_run_at"]),
                "last_session_id": r["last_session_id"],
                "has_webhook": bool(r["webhook_url"]),
                "last_error": r["last_error"],
                "created_at": _schedule_iso(r["created_at"]),
            }
            for r in rows
        ]
    }


async def _validate_webhook(url):
    if url:
        from app.security.egress import validate_egress_url
        try:
            await asyncio.to_thread(validate_egress_url, url.strip(), resolve=True, require_https=True)
        except (ValueError, OSError):
            raise HTTPException(400, "invalid_webhook_url") from None


@router.post("/schedules", status_code=status.HTTP_201_CREATED)
async def create_schedule(payload: ScheduleCreate, principal: Principal = principal_dependency):
    owner_id = _owner_uuid(principal)
    await _validate_webhook(payload.webhook_url)

    next_run = compute_next_run(payload.cadence)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO research_schedules (owner_id, title, query, scope_tier, cadence, next_run_at, webhook_url, setup_json)
            VALUES ($1::uuid, $2, $3, $4, $5, $6::timestamptz AT TIME ZONE 'UTC', $7, $8::jsonb)
            RETURNING id::text, title, query, scope_tier, cadence, enabled, next_run_at, created_at
            """,
            owner_id,
            payload.title.strip(),
            payload.query,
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
        "next_run_at": _schedule_iso(row["next_run_at"]),
        "created_at": _schedule_iso(row["created_at"]),
    }


@router.patch("/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: uuid.UUID,
    payload: SchedulePatch,
    principal: Principal = principal_dependency,
):
    owner_id = _owner_uuid(principal)
    await _validate_webhook(payload.webhook_url)

    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        existing = await conn.fetchrow(
            "SELECT * FROM research_schedules WHERE id = $1::uuid AND owner_id = $2::uuid FOR UPDATE",
            schedule_id,
            owner_id,
        )
        if not existing:
            raise HTTPException(status_code=404, detail="schedule_not_found")
        next_cadence = payload.cadence or existing["cadence"]
        next_run = compute_next_run(next_cadence) if payload.cadence else schedule_utc(existing["next_run_at"])
        row = await conn.fetchrow(
            """
            UPDATE research_schedules
            SET title = $3,
                query = $4,
                scope_tier = $5,
                cadence = $6,
                enabled = $7,
                webhook_url = $8,
                next_run_at = $9::timestamptz AT TIME ZONE 'UTC', lease_id = NULL, lease_until = NULL,
                updated_at = NOW()
            WHERE id = $1::uuid AND owner_id = $2::uuid
            RETURNING id::text, title, query, scope_tier, cadence, enabled, next_run_at, last_run_at, last_session_id::text
            """,
            schedule_id,
            owner_id,
            payload.title.strip() if payload.title is not None else existing["title"],
            payload.query if payload.query is not None else existing["query"],
            payload.scope_tier or existing["scope_tier"],
            next_cadence,
            payload.enabled if payload.enabled is not None else existing["enabled"],
            (payload.webhook_url or "").strip() or None if "webhook_url" in payload.model_fields_set else existing["webhook_url"],
            next_run,
        )
        if "webhook_url" in payload.model_fields_set:
            await conn.execute("DELETE FROM research_schedule_notifications WHERE schedule_id=$1", schedule_id)
    return {
        "id": row["id"],
        "title": row["title"],
        "query": row["query"],
        "scope_tier": row["scope_tier"],
        "cadence": row["cadence"],
        "enabled": bool(row["enabled"]),
        "next_run_at": _schedule_iso(row["next_run_at"]),
        "last_run_at": _schedule_iso(row["last_run_at"]),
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
def _report_data_class(row, review):
    """Combine frozen input and retained classifications. A public route cannot lower them."""
    from app.data_governance import RANK, maximum

    levels = []
    for source in (row, review, review.get("query_understanding"), review.get("session"),
                   review.get("report"), review.get("organization_result"), review.get("delivery_view"),
                   review.get("final_report_audit")):
        if not hasattr(source, "get"):
            continue
        for record in (source, source.get("data_governance"), source.get("network_context")):
            if record is None:
                continue
            if not hasattr(record, "get"):
                return "internal"
            for key in ("initial_class", "effective_class", "data_class"):
                value = record.get(key)
                if value is not None:
                    levels.append(value if isinstance(value, str) and value in RANK else "internal")
    return maximum(*levels) if levels else "internal"


def _share_projection(row):
    review = _parse_json_obj(row["review_status"])
    report = row["final_report"]
    audit = review.get("final_report_audit")
    if (row["status"] != "completed" or review.get("audit_status") in {"manually_edited_unaudited", "unaudited"}
            or not audited_revision(report, audit)):
        raise HTTPException(409, "reviewed_report_required")
    organization = review.get("organization_result") or {}
    understanding = review.get("query_understanding") or {}
    if _report_data_class(row, review) != "public":
        raise HTTPException(409, "nonpublic_report")
    view = build_delivery_view(task_id=str(row["session_id"]), execution_id=str(row["execution_id"]),
        query="", report=report, citations=_normalize_citations(row["citations"]),
        understanding=understanding, organization_result=organization, audit=audit)
    safe = research_result_projection({"report": report, "delivery_view": view, "organization_result": organization})
    view = safe["delivery_view"]
    if not view.get("delivery_complete"):
        raise HTTPException(409, "reviewed_report_required")
    receipts = audit.get("tool_receipt_reconciliation") or audit.get("receipt_reconciliation") or {}
    verified = set(receipts.get("verified_ids") or [])
    citations = []
    for cite in view["citations"]:
        if cite["display_number"] not in verified:
            continue
        if cite.get("source_type") in {"knowledge_base", "internal", "mcp"}:
            raise HTTPException(409, "nonpublic_report")
        citations.append({k: cite.get(k) for k in ("citation_id", "source_title", "source_url", "source_type")})
    public_report = report_for_reading(safe["report"], citations)
    return projection({"title": view["title"], "report": public_report, "citations": citations})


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
            SELECT l.id, l.passcode_hash, l.expires_at, l.revoked_at, l.report_sha256,
                   s.id::text AS session_id, s.final_report, s.citations, s.status, s.execution_id,
                   s.review_status, s.completed_at, s.created_at
            FROM research_share_links l
            JOIN research_sessions s ON s.id=l.session_id AND s.owner_id=l.owner_id
            WHERE l.token_hash = $1
            """,
            t_hash,
        )
    if not row or row["revoked_at"] is not None:
        raise HTTPException(404, "share_link_not_found")
    if row["expires_at"] is not None and row["expires_at"] <= datetime.now(timezone.utc).replace(tzinfo=None):
        raise HTTPException(410, "share_link_expired")
    if row["passcode_hash"]:
        if not x_share_passcode:
            raise HTTPException(401, "share_passcode_required")
        if not await asyncio.to_thread(verify_passcode, x_share_passcode, row["passcode_hash"]):
            raise HTTPException(403, "share_passcode_invalid")
    if not row["report_sha256"] or row["report_sha256"] != report_digest(row["final_report"]):
        raise HTTPException(410, "shared_revision_unavailable")
    shared = await asyncio.to_thread(_share_projection, row)
    async with pool.acquire() as conn:
        count = await conn.fetchval("""
            UPDATE research_share_links l SET view_count=l.view_count+1 FROM research_sessions s
            WHERE l.id=$1 AND l.revoked_at IS NULL AND (l.expires_at IS NULL OR l.expires_at>NOW())
              AND s.id=l.session_id AND s.owner_id=l.owner_id AND s.status='completed'
              AND s.final_report=$2 AND s.execution_id IS NOT DISTINCT FROM $3
              AND s.review_status#>>'{final_report_audit,report_sha256}'=l.report_sha256
            RETURNING l.view_count""", row["id"], row["final_report"], row["execution_id"])
    if count is None:
        raise HTTPException(410, "shared_revision_unavailable")
    return {
        **shared, "session_id": row["session_id"], "query": shared["title"],
        "completed_at": row["completed_at"].isoformat() if row["completed_at"] else None,
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
        "view_count": count,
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
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT review_status, user_query FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid FOR UPDATE",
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
            "SELECT 1 FROM research_sessions WHERE id = $1::uuid AND owner_id = $2::uuid FOR UPDATE",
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
                async with conn.transaction():
                    await conn.execute(stmt, session_id)
            except (asyncpg.UndefinedTableError, asyncpg.UndefinedColumnError):
                continue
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
async def download_report_docx(session_id: uuid.UUID, principal: Principal = principal_dependency, allow_draft: bool = False):
    from app.report_docx import export_report_docx

    from app.api.research import _source_download_state, _publication_view
    from app.source_media import owned_delivery_snapshot
    retained, _ = await _source_download_state(session_id, principal, allow_draft=allow_draft)
    try:
        payload = await asyncio.to_thread(export_report_docx, _publication_view(session_id, retained))
        await owned_delivery_snapshot(session_id, str(principal.id), execution_id=retained.get("execution_id"),
                                      report=retained["report"])
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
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


async def _save_revision(session_id, principal, expected, edit=None):
    owner = _owner_uuid(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow("""SELECT final_report, review_status, citations, execution_id, status
            FROM research_sessions WHERE id=$1 AND owner_id=$2 FOR UPDATE""", session_id, owner)
        if not row:
            raise HTTPException(404, "research_session_not_found")
        current = row["final_report"]
        if not current or row["status"] != "completed":
            raise HTTPException(409, "completed_report_required")
        if expected is not None and report_digest(current) != expected:
            raise HTTPException(409, "report_revision_conflict")
        review = _parse_json_obj(row["review_status"])
        old_audit = review.get("final_report_audit")
        if edit is not None:
            report = edit.report_markdown
            if not report.strip():
                raise HTTPException(422, "empty_report")
            if not review.get("original_report"):
                review["original_report"] = current
                if audited_revision(current, old_audit):
                    review["original_report_audit"] = old_audit
        else:
            report = review.get("original_report")
            if not report:
                return {"session_id": str(session_id), "restored": False, "report_markdown": current,
                        "report_sha256": report_digest(current), "audit_status": review.get("audit_status", "unaudited")}
        digest = report_digest(report)
        audit = review.get("original_report_audit") if edit is None else None
        if not audited_revision(report, audit):
            audit = None
        for key in ("final_report_audit", "numeric_audit", "verification", "tool_receipt_reconciliation",
                    "surgical_repairs", "verified_claims", "report_editorial", "delivery_view"):
            review.pop(key, None)
        if audit:
            review["final_report_audit"] = audit
        audit_status = "reviewed" if audit else "manually_edited_unaudited"
        review.update(audit_status=audit_status, report_sha256=digest, delivery_complete=bool(audit))
        edits = list(review.get("manual_edits") or [])
        edits.append({"edited_at": datetime.now(timezone.utc).isoformat(),
                      "note": (edit.edit_note or "Manual edit") if edit else "Restore original",
                      "char_count": len(report), "report_sha256": digest})
        review["manual_edits"] = edits[-20:]
        sequence = await conn.fetchval("""SELECT COALESCE(MAX(sequence),0)+1 FROM research_report_versions
            WHERE session_id=$1""", session_id)
        if sequence > 64:
            raise HTTPException(409, "report_history_version_limit")
        version = "report:" + uuid.uuid4().hex
        review["report_version_id"] = version
        history = report_history_projection({
            "schema_version": "adrs-report-history-v1", "kind": "report", "report": report,
            "session_id": str(session_id), "owner_id": str(owner), "execution_id": str(row["execution_id"] or ""),
            "report_sha256": digest, "audit_status": audit_status, "audit": audit or {},
            "status": "supported_report" if audit else "saved_draft",
            "citations": _normalize_citations(row["citations"]), "automatic_fact_ingestion": False})
        await conn.execute("""INSERT INTO research_report_versions(session_id,owner_id,report_id,sequence,execution_id,payload)
            VALUES ($1,$2,$3,$4,$5,$6::jsonb)""", session_id, owner, version, sequence, row["execution_id"],
            json.dumps(history, ensure_ascii=False, default=str))
        await conn.execute("""UPDATE research_sessions SET final_report=$3, review_status=$4::jsonb,
            updated_at=NOW() WHERE id=$1 AND owner_id=$2""", session_id, owner, report, json.dumps(review))
    return {"session_id": str(session_id), "saved": True, "char_count": len(report), "edit_count": len(edits),
            "has_original": True, "report_sha256": digest, "audit_status": audit_status,
            "report_version_id": version, **({"restored": True, "report_markdown": report} if not edit else {})}


@router.patch("/{session_id}/report/manual-edit")
async def save_manual_report_edit(session_id: uuid.UUID, payload: ManualEditRequest,
                                  principal: Principal = principal_dependency):
    return await _save_revision(session_id, principal, payload.expected_report_sha256, payload)


@router.post("/{session_id}/report/reset-original")
async def reset_report_to_original(session_id: uuid.UUID, principal: Principal = principal_dependency,
                                   payload: ReportRevision | None = None):
    return await _save_revision(session_id, principal, payload.expected_report_sha256 if payload else None)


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
    p_hash = await asyncio.to_thread(hash_passcode, payload.passcode) if payload.passcode else None
    async with pool.acquire() as conn, conn.transaction():
        source = await conn.fetchrow("""SELECT id::text AS session_id, execution_id, status, final_report,
                    citations, review_status FROM research_sessions WHERE id=$1 AND owner_id=$2 FOR SHARE""",
                    session_id, owner_id)
        if not source:
            raise HTTPException(404, "research_session_not_found")
        await asyncio.to_thread(_share_projection, source)
        raw_token, t_hash, preview = generate_share_token()
        expires_at = (
            (datetime.now(timezone.utc) + timedelta(hours=payload.expires_in_hours)).replace(tzinfo=None)
            if payload.expires_in_hours
            else None
        )
        row = await conn.fetchrow(
            """
            INSERT INTO research_share_links (session_id, owner_id, token_hash, token_preview, passcode_hash, expires_at, report_sha256)
            VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7)
            RETURNING id::text, created_at
            """,
            session_id,
            owner_id,
            t_hash,
            preview,
            p_hash,
            expires_at,
            report_digest(source["final_report"]),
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
