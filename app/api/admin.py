"""Administrator-only operational metadata. Never projects private research content."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import UTC, date, datetime, timedelta
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.admin_analytics import ZONE, summarize, window_bounds
from app.db.connection import get_db_pool
from app.security.auth import Principal, invalidate_credentials, publish_auth_revocation, require_admin
from app.workflow_errors import (
    KILL_SWITCH_CHANNEL,
    change_kill_switch,
    install_kill_switches,
    kill_switch_decision,
    read_kill_switches,
)


@asynccontextmanager
async def _switch_lifespan(app):
    from app.db.connection import get_wakeup_bus

    pool = await get_db_pool()
    bus = get_wakeup_bus()
    wake = asyncio.Event()

    def on_change(channel, payload):
        if "kill_switch_version" in payload:
            wake.set()

    async def reconcile():
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=15)
            wake.clear()
            try:
                await read_kill_switches(pool)
            except Exception:
                logging.getLogger(__name__).exception("Kill switch refresh failed")

    bus.subscribe(KILL_SWITCH_CHANNEL, on_change)
    try:
        await bus.ensure_started()
        await read_kill_switches(pool)
        # Periodic reconciliation covers notifications missed during LISTEN reconnects.
        task = asyncio.create_task(reconcile())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    finally:
        bus.unsubscribe(KILL_SWITCH_CHANNEL, on_change)


router = APIRouter(prefix="/api/v1/admin", tags=["admin-analytics"], lifespan=_switch_lifespan)
Admin = Annotated[Principal, Depends(require_admin)]


class KillSwitchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_type: Literal["global", "owner", "session", "tool", "mcp_server"]
    scope_value: str = Field(default="*", min_length=1, max_length=200)
    reason: str = Field(min_length=3, max_length=500)


class IncidentContainmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    owner_id: UUID | None = None
    session_id: UUID | None = None
    mcp_server_id: str | None = Field(default=None, max_length=120)
    source_digest: str | None = Field(default=None, max_length=128)
    reason: str = Field(min_length=3, max_length=500)
    revoke_credentials: bool = True


def is_kill_switch_active(**targets) -> tuple[bool, str | None]:
    return kill_switch_decision(**targets)


# JSON is reduced inside PostgreSQL; reports, source content and credentials never
# leave the database through this projection, even for the administrator.
ROOT_SELECT="""
SELECT s.id::text AS id,s.owner_id::text AS owner_id,p.username,s.status,s.created_at,s.updated_at,s.completed_at,
 s.execution_id::text AS execution_id,COALESCE(r.runtime_status,s.status) AS runtime_status,
 COALESCE(r.checkpoint_seq,0) AS checkpoint_seq,
 GREATEST(COALESCE(s.total_tokens,0),COALESCE(b.used_total_tokens,0)) AS used_tokens,
 b.max_total_tokens AS max_tokens,COALESCE(b.used_tool_calls,0) AS used_tools,
 COALESCE(s.review_status#>>'{budget_state,unlimited}',s.review_status#>>'{initial_budget,unlimited}','false')='true' AS unlimited,
 COALESCE(b.elapsed_wall_clock_seconds,0) AS elapsed_seconds,
 CASE WHEN s.status IN ('paused','failed','canceled') THEN COALESCE(b.hard_stop_reason,r.terminal_failure_reason) END AS stop_reason,
 GREATEST(0,EXTRACT(EPOCH FROM (NOW()-COALESCE(r.last_heartbeat_at,s.updated_at))))::float AS stale_seconds,
 COALESCE(r.state_snapshot_json->'analysis_progress'->>'phase',r.runtime_status,s.status) AS current_stage,
 CASE WHEN s.review_status->>'audit_status'='manually_edited_unaudited' THEN 'manually_edited_unaudited'
      WHEN a.audit='{}'::jsonb AND (candidate.audit IS NOT NULL OR s.review_status ? 'report_sha256'
           OR s.review_status->>'audit_status'='unaudited') THEN 'unaudited'
      WHEN a.audit='{}'::jsonb THEN 'unrecorded'
      WHEN a.audit->>'audit_incomplete'='true' OR a.audit->>'budget_incomplete'='true' THEN 'incomplete'
      WHEN a.audit->>'needs_review'='false' THEN 'passed' ELSE 'needs_revision' END AS audit_status,
 CASE WHEN a.audit->'reader_quality' IS NULL THEN 'unrecorded'
      WHEN a.audit->'reader_quality'->>'passed'='true' THEN 'passed'
      WHEN a.audit->'reader_quality'->>'status'='incomplete' THEN 'incomplete' ELSE 'needs_revision' END AS reader_status,
 CASE WHEN a.audit->'surface_review' IS NULL THEN 'unrecorded'
      WHEN a.audit->'surface_review'->>'passed'='true' THEN 'passed'
      WHEN a.audit->'surface_review'->>'status'='incomplete' THEN 'incomplete' ELSE 'needs_revision' END AS surface_status,
 COALESCE((a.audit->>'required_claims')::int,0) AS required_claims,
 COALESCE((a.audit->>'required_supported_claims')::int,0) AS supported_claims,
 (SELECT COUNT(*)::int FROM jsonb_array_elements(CASE WHEN jsonb_typeof(a.audit->'claims')='array' THEN a.audit->'claims' ELSE '[]'::jsonb END) c
    WHERE c->>'verification_required'='false' OR c->>'verification_scope'='exempt' OR c->>'status'='exempt') AS exempt_claims,
 a.audit->>'audit_contract_version' AS audit_contract,
 COALESCE(ev.revision_events,0) AS revision_events,COALESCE(ev.replan_events,0) AS replan_events,
 COALESCE(ev.evidence_events,0) AS evidence_events,COALESCE(ev.recovery_events,0) AS recovery_events,
 COALESCE(ev.structure_retry_events,0) AS structure_retry_events,
 COALESCE((SELECT COUNT(*) FROM jsonb_array_elements(COALESCE(s.skill_context->'effective_skill_ids','[]'::jsonb))),0)::int AS method_selected,
 (SELECT COUNT(DISTINCT e->>'skill_id')::int FROM research_model_receipts m,
    jsonb_array_elements(COALESCE(m.payload->'method_context'->'methods','[]'::jsonb)) e
    WHERE m.session_id=s.id AND m.payload->>'response_received'='true') AS method_sent,
 COALESCE(s.request_payload->'delivery'->'copied_from_template'->>'template_id',
    r.state_snapshot_json->'query_understanding'->'delivery'->'copied_from_template'->>'template_id') AS template_id
FROM research_sessions s LEFT JOIN auth_principals p ON p.id=s.owner_id
LEFT JOIN session_budget_state b ON b.session_id=s.id
LEFT JOIN session_runtime_state r ON r.session_id=s.id
LEFT JOIN LATERAL (
 SELECT COALESCE(NULLIF(s.review_status->'final_report_audit','null'::jsonb),
    NULLIF(r.state_snapshot_json#>'{review_status,final_report_audit}','null'::jsonb)) AS audit,
    encode(sha256(convert_to(s.final_report,'UTF8')),'hex') AS digest
) candidate ON TRUE
LEFT JOIN LATERAL (
 SELECT CASE WHEN COALESCE(s.review_status->>'audit_status','') NOT IN ('manually_edited_unaudited','unaudited')
    AND candidate.audit->>'report_sha256'=candidate.digest
    AND COALESCE(s.review_status->>'report_sha256',candidate.digest)=candidate.digest
    THEN candidate.audit ELSE '{}'::jsonb END AS audit
) a ON TRUE
LEFT JOIN LATERAL (
 SELECT COUNT(*) FILTER(WHERE agent='report' AND recovery->>'status'='running' AND recovery->>'message' LIKE '%修订%')::int AS revision_events,
  COUNT(DISTINCT COALESCE(plan_version,event_id)) FILTER(WHERE agent='replan' AND event_type IN ('agent_complete','agent_end'))::int AS replan_events,
  COUNT(*) FILTER(WHERE event_type='iteration_decision' AND content='replan: specific_evidence_gap')::int AS evidence_events,
  COUNT(*) FILTER(WHERE recovery->>'status'='resumed' OR recovery->>'policy'='checkpoint')::int AS recovery_events,
  COUNT(*) FILTER(WHERE recovery->>'policy'='structure' AND recovery->>'status'='running')::int AS structure_retry_events
 FROM (SELECT DISTINCT COALESCE(e->>'event_id',(e->>'timestamp')||':'||(e->>'event_type')||':'||(e->>'agent'),ordinality::text) AS event_id,
       e->>'agent' AS agent,e->>'event_type' AS event_type,e->>'content' AS content,e->'recovery' AS recovery,
       COALESCE(e->'plan_manifest'->>'plan_version',e->>'plan_version') AS plan_version
   FROM jsonb_array_elements(COALESCE(s.agent_trace,'[]'::jsonb)) WITH ORDINALITY e(e,ordinality)) dedup
) ev ON TRUE
"""
ROOT_WHERE=" WHERE s.created_at >= $1::timestamptz AND s.created_at < $2::timestamptz AND ($3::uuid IS NULL OR s.owner_id=$3::uuid) "


def bounds(start,end,days):
    try:return window_bounds(start,end,days)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc


def json_value(value):
    return json.loads(value) if isinstance(value,str) else value or {}


@router.get('/analytics')
async def analytics(principal:Admin,start:date|None=None,end:date|None=None,
    days:Annotated[int,Query(ge=1,le=366)]=7,owner_id:UUID|None=None,
    model:Annotated[str|None,Query(max_length=160)]=None,stage:Annotated[str|None,Query(max_length=80)]=None):
    lower,upper=bounds(start,end,days);owner=str(owner_id) if owner_id else None
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction(isolation='repeatable_read',readonly=True):
        await conn.execute("SET LOCAL statement_timeout='20s'")
        await conn.execute("SET LOCAL TIME ZONE 'UTC'")
        roots=[dict(row) for row in await conn.fetch(ROOT_SELECT+ROOT_WHERE,lower,upper,owner)]
        models=[dict(row) for row in await conn.fetch("""
          SELECT m.call_id::text AS id,m.session_id::text AS session_id,m.owner_id::text AS owner_id,m.updated_at AS at,
           m.payload->>'model' AS model,COALESCE(m.payload->'routing'->>'provider','unrecorded') AS provider,
           COALESCE(m.payload->'routing'->>'stage',m.payload->>'agent','unrecorded') AS stage,
           m.payload->>'status' AS status,COALESCE((m.payload->>'total_tokens')::bigint,0) AS tokens,
           (m.payload->>'reported_tokens')::bigint AS reported_tokens,(m.payload->>'reserved_tokens')::bigint AS reserved_tokens,
           COALESCE((m.payload->>'estimated')::boolean,TRUE) AS estimated,
           COALESCE((m.payload->>'cost_known')::boolean,FALSE) AS cost_known,(m.payload->>'cost_usd')::float AS cost_usd,
           (m.payload->>'duration_ms')::float AS duration_ms,
           (m.payload->'provider_usage'->'input_tokens'->>'cache_read')::bigint AS cache_read_tokens,
           (m.payload->'provider_usage'->'input_tokens'->>'cache_write')::bigint AS cache_write_tokens,
           (m.payload->'provider_usage'->>'input_breakdown_complete')::boolean AS cache_breakdown_complete
          FROM research_model_receipts m
          WHERE m.updated_at >= $1::timestamptz AND m.updated_at < $2::timestamptz AND ($3::uuid IS NULL OR m.owner_id=$3::uuid)
           AND ($4::text IS NULL OR m.payload->>'model'=$4)
           AND ($5::text IS NULL OR COALESCE(m.payload->'routing'->>'stage',m.payload->>'agent')=$5)
          """,lower,upper,owner,model,stage)]
        # Audit rows and late durable receipts can describe the same call. Prefer
        # the durable settlement; the pure projection deduplicates by call ID.
        tools=[dict(row) for row in await conn.fetch("""
          SELECT c.call_id AS id,c.session_id::text AS session_id,s.owner_id::text AS owner_id,
           COALESCE(c.completed_at,c.started_at,c.created_at) AS at,c.tool_name,c.status,c.error_category,
           (c.usage_source IN ('provider_reported','configured_price') AND NOT c.estimated) AS cost_known,
           c.cost_usd::float AS cost_usd,(EXTRACT(EPOCH FROM(c.completed_at-c.started_at))*1000)::float AS duration_ms
          FROM tool_call_audit c JOIN research_sessions s ON s.id=c.session_id
          WHERE COALESCE(c.completed_at,c.started_at,c.created_at)>=$1::timestamptz AND COALESCE(c.completed_at,c.started_at,c.created_at)<$2::timestamptz
            AND ($3::uuid IS NULL OR s.owner_id=$3::uuid)
          """,lower,upper,owner)]
        late=await conn.fetch("""SELECT m.operation_id,m.session_id::text AS session_id,m.owner_id::text AS owner_id,m.updated_at AS at,
            jsonb_build_object('calls',COALESCE(m.payload->'calls','[]'::jsonb)) AS payload
            FROM research_tool_receipts m WHERE m.updated_at>=$1::timestamptz AND m.updated_at<$2::timestamptz AND ($3::uuid IS NULL OR m.owner_id=$3::uuid)""",lower,upper,owner)
        for receipt in late:
            for call in json_value(receipt['payload']).get('calls',[]):
                tools.append({'id':call.get('call_id'),'session_id':receipt['session_id'],'owner_id':receipt['owner_id'],'at':receipt['at'],
                    'tool_name':call.get('tool_name'),'status':call.get('status'),
                    'cost_known':call.get('cost_usd') is not None and call.get('cost_basis') not in {None,'unknown'},
                    'cost_usd':call.get('cost_usd'),'duration_ms':call.get('duration_ms')})
        all_users=[dict(row) for row in await conn.fetch("SELECT id::text,username,role,is_active,created_at FROM auth_principals ORDER BY created_at")]
        users=[row for row in all_users if owner is None or row['id']==owner]
        documents=[dict(row) for row in await conn.fetch("""WITH refs AS (
            SELECT c->'locator'->>'source_id' AS source_id,COUNT(DISTINCT rs.id) AS references
            FROM research_sessions rs,jsonb_array_elements(CASE WHEN jsonb_typeof(rs.citations)='array' THEN rs.citations ELSE '[]'::jsonb END) c
            WHERE c->'locator'->>'source_id' IS NOT NULL GROUP BY c->'locator'->>'source_id'
            ) SELECT s.id::text,s.status,s.source_type,
            (SELECT COUNT(*) FROM documents d WHERE d.source_id=s.id) AS chunks,
            COALESCE(refs.references,0) AS references
            FROM document_sources s LEFT JOIN refs ON refs.source_id=s.id::text
            WHERE s.created_at>=$1::timestamptz AND s.created_at<$2::timestamptz AND ($3::uuid IS NULL OR s.owner_id=$3::uuid)""",lower,upper,owner)]
        processing=[dict(row) for row in await conn.fetch("""SELECT kind,status,COUNT(*)::int AS count,
            COUNT(*) FILTER(WHERE accepted)::int AS accepted,COUNT(*) FILTER(WHERE usage IS NOT NULL)::int AS usage_recorded
            FROM document_processing_operations WHERE created_at>=$1::timestamptz AND created_at<$2::timestamptz AND ($3::uuid IS NULL OR owner_id=$3::uuid) GROUP BY kind,status""",lower,upper,owner)]
        sync=[dict(row) for row in await conn.fetch("""SELECT status,COUNT(*)::int AS count FROM source_sync_runs
            WHERE created_at>=$1::timestamptz AND created_at<$2::timestamptz AND ($3::uuid IS NULL OR owner_id=$3::uuid) GROUP BY status""",lower,upper,owner)]
        inventory=dict(await conn.fetchrow("""SELECT (SELECT COUNT(*) FROM skill_meta WHERE NOT is_deleted AND ($1::uuid IS NULL OR owner_id=$1::uuid))::int AS skills,
            (SELECT COUNT(*) FROM skill_meta WHERE NOT is_deleted AND enabled AND ($1::uuid IS NULL OR owner_id=$1::uuid))::int AS enabled_skills,
            (SELECT COUNT(DISTINCT template_id) FROM research_delivery_templates WHERE ($1::uuid IS NULL OR owner_id=$1::uuid))::int AS templates,
            (SELECT COUNT(*) FROM research_delivery_templates WHERE ($1::uuid IS NULL OR owner_id=$1::uuid))::int AS template_versions""",owner))
        method_stages=[dict(row) for row in await conn.fetch("""SELECT stage,usage,COUNT(*)::int AS count FROM (
            SELECT m.session_id,m.payload->'method_context'->>'stage' AS stage,e->>'skill_id' AS skill_id,e->>'version' AS version,
             CASE WHEN bool_or(m.payload->>'response_received'='true') THEN 'sent'
                  WHEN bool_or(m.payload->>'dispatch_status'='dispatch_attempted') THEN 'delivery_unknown'
                  WHEN bool_or(m.payload->>'status'='inflight') THEN 'pending' ELSE 'not_sent' END AS usage
            FROM research_sessions s JOIN research_model_receipts m ON m.session_id=s.id,
             jsonb_array_elements(COALESCE(m.payload->'method_context'->'methods','[]'::jsonb)) e
            WHERE s.created_at>=$1::timestamptz AND s.created_at<$2::timestamptz AND ($3::uuid IS NULL OR s.owner_id=$3::uuid)
            GROUP BY m.session_id,m.payload->'method_context'->>'stage',e->>'skill_id',e->>'version'
            ) observations GROUP BY stage,usage""",lower,upper,owner)]
        options=[dict(row) for row in await conn.fetch("""SELECT DISTINCT payload->>'model' AS model,
            COALESCE(payload->'routing'->>'stage',payload->>'agent') AS stage FROM research_model_receipts
            WHERE updated_at>=$1::timestamptz AND updated_at<$2::timestamptz AND ($3::uuid IS NULL OR owner_id=$3::uuid)""",lower,upper,owner)]
    window={'start':lower.astimezone(ZONE).date().isoformat(),
        'end':(upper.astimezone(ZONE)-timedelta(days=1)).date().isoformat(),'timezone':'Asia/Shanghai'}
    result=summarize(roots,models,tools,users,documents,{**inventory,'stages':method_stages,
        'selected_tasks':sum(row['method_selected']>0 for row in roots),'sent_tasks':sum(row['method_sent']>0 for row in roots),
        'template_tasks':sum(bool(row.get('template_id')) for row in roots)},window)
    result['documents'].update(processing=processing,sync=sync)
    result.update(generated_at=datetime.now(UTC),filters={'owners':[{'id':row['id'],'username':row['username']} for row in all_users],
        'models':sorted({row['model'] for row in options if row['model']}),'stages':sorted({row['stage'] for row in options if row['stage']})},
        selection={'owner_id':owner,'model':model,'stage':stage})
    return result


@router.get('/analytics/tasks')
async def task_list(principal:Admin,start:date|None=None,end:date|None=None,
    days:Annotated[int,Query(ge=1,le=366)]=7,owner_id:UUID|None=None,
    status:Annotated[str|None,Query(pattern='^(pending|running|completed|paused|failed|canceled)$')]=None,
    limit:Annotated[int,Query(ge=1,le=100)]=12,offset:Annotated[int,Query(ge=0)]=0):
    lower,upper=bounds(start,end,days);owner=str(owner_id) if owner_id else None
    where=ROOT_WHERE+' AND ($4::text IS NULL OR s.status=$4) '
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction(isolation='repeatable_read',readonly=True):
        await conn.execute("SET LOCAL statement_timeout='20s'")
        await conn.execute("SET LOCAL TIME ZONE 'UTC'")
        total=await conn.fetchval('SELECT COUNT(*) FROM research_sessions s'+where,lower,upper,owner,status)
        rows=await conn.fetch(ROOT_SELECT+where+' ORDER BY s.created_at DESC,s.id LIMIT $5 OFFSET $6',lower,upper,owner,status,limit,offset)
    return {'items':[dict(row) for row in rows],'total':total,'limit':limit,'offset':offset}


@router.get('/analytics/tasks/{task_id}')
async def task_detail(task_id:UUID,principal:Admin):
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction(isolation='repeatable_read',readonly=True):
        await conn.execute("SET LOCAL statement_timeout='20s'")
        await conn.execute("SET LOCAL TIME ZONE 'UTC'")
        row=await conn.fetchrow(ROOT_SELECT+' WHERE s.id=$1',str(task_id))
        if row is None:raise HTTPException(404,'analytics_task_not_found')
        # Only allowlisted event descriptors are returned, never event content.
        events=await conn.fetch("""SELECT DISTINCT COALESCE(e->>'event_id',(e->>'timestamp')||':'||(e->>'event_type')||':'||(e->>'agent'),ordinality::text) AS id,
            e->>'timestamp' AS at,e->>'agent' AS stage,e->>'event_type' AS event_type,
            e->'recovery'->>'status' AS status,e->'recovery'->>'attempts' AS attempt,
            CASE WHEN e->>'agent'='replan' THEN 'replan'
                 WHEN e->>'event_type'='iteration_decision' THEN 'evidence'
                 WHEN e->'recovery'->>'policy'='checkpoint' OR e->'recovery'->>'status'='resumed' THEN 'checkpoint'
                 WHEN e->>'agent'='report' AND e->'recovery'->>'message' LIKE '%修订%' THEN 'revision'
                 ELSE 'stage_retry' END AS kind
            FROM research_sessions s,jsonb_array_elements(COALESCE(s.agent_trace,'[]'::jsonb)) WITH ORDINALITY e(e,ordinality)
            WHERE s.id=$1 AND (e ? 'recovery' OR e->>'agent'='replan' OR e->>'event_type'='iteration_decision')
            ORDER BY at NULLS LAST,id LIMIT 500""",str(task_id))
        versions=await conn.fetch("""SELECT sequence,status,created_at FROM (
            SELECT sequence,payload->>'status' AS status,created_at FROM research_report_versions WHERE session_id=$1
            ORDER BY sequence DESC LIMIT 64) versions ORDER BY sequence""",str(task_id))
    return {'task':dict(row),'loops':[dict(event) for event in events],
        'report_versions':[dict(version) for version in versions],
        'history_limit':500,'issue_changes':{'new':None,'resolved':None,'basis':'stable_issue_history_not_recorded'}}


@router.get('/kill-switch')
async def list_kill_switches(principal: Admin):
    return await read_kill_switches(await get_db_pool())


def _switch_entry(scope, value, reason, principal):
    value = "*" if scope == "global" else value.strip()
    if scope in {"owner", "session"}:
        try:
            value = str(UUID(value))
        except ValueError as exc:
            raise HTTPException(422, "invalid_switch_scope") from exc
    if not value or not reason.strip():
        raise HTTPException(422, "missing_switch_scope_or_reason")
    return {"id": str(uuid4()), "scope_type": scope, "scope_value": value, "reason": reason.strip(),
            "active": True, "created_by": principal.id, "created_at": datetime.now(UTC).isoformat()}


async def _cancel_sessions(conn, *, sessions=None, owner=None):
    rows = await conn.fetch(
        """UPDATE research_sessions SET status='canceled', updated_at=NOW(), completed_at=COALESCE(completed_at,NOW())
           WHERE status IN ('pending','running','paused') AND ($1::uuid IS NULL OR owner_id=$1)
           AND ($2::uuid[] IS NULL OR id=ANY($2)) RETURNING id""", owner, sessions,
    )
    ids = [r["id"] for r in rows]
    if ids:
        await conn.execute(
            """UPDATE session_runtime_state SET runtime_status='canceled', public_status='canceled',
               pending_approval_count=0, current_batch_json='[]',
               state_snapshot_json=COALESCE(state_snapshot_json,'{}') ||
                 '{"status":"canceled","runtime_status":"canceled","pending_approvals":[]}'::jsonb
               WHERE session_id=ANY($1::uuid[])""", ids,
        )
        await conn.execute(
            "UPDATE approval_requests SET status='denied' WHERE status='pending' AND session_id=ANY($1::uuid[])",
            ids,
        )
    return len(ids)


@router.post('/kill-switch')
async def activate_kill_switch(payload: KillSwitchCreateRequest, principal: Admin):
    entry = _switch_entry(payload.scope_type, payload.scope_value, payload.reason, principal)
    pool = await get_db_pool()
    canceled = 0
    async with pool.acquire() as conn, conn.transaction():
        snapshot = await change_kill_switch(conn, principal.id, add=entry)
        if payload.scope_type in {"global", "owner", "session"}:
            canceled = await _cancel_sessions(
                conn, owner=entry["scope_value"] if payload.scope_type == "owner" else None,
                sessions=[entry["scope_value"]] if payload.scope_type == "session" else None,
            )
    install_kill_switches(snapshot)
    if payload.scope_type == "owner":
        await publish_auth_revocation(None, principal_id=entry["scope_value"], reason="admin_kill_switch")
    return {"switch": entry, "version": snapshot["version"], "canceled_sessions": canceled}


@router.delete('/kill-switch/{switch_id}')
async def deactivate_kill_switch(switch_id: UUID, principal: Admin):
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        snapshot = await change_kill_switch(conn, principal.id, remove=str(switch_id))
        if snapshot is None:
            raise HTTPException(404, "kill_switch_not_found")
    install_kill_switches(snapshot)
    return {"deactivated": True, "switch_id": str(switch_id), "version": snapshot["version"]}


async def _digest_targets(conn, digest, owner):
    # The retained ledger stores source:, version: and text: identities, not a flat digest column.
    keys = [digest, f"source:{digest}", f"version:{digest}", f"text:{digest}"]
    evidence = await conn.fetch(
        """SELECT s.id AS session_id, s.owner_id
           FROM session_runtime_state r JOIN research_sessions s ON s.id=r.session_id
           CROSS JOIN LATERAL jsonb_each(r.state_snapshot_json->'evidence_ledger'->'sources') src
           CROSS JOIN LATERAL jsonb_each(src.value->'versions') ver
           WHERE ($1::uuid IS NULL OR s.owner_id=$1) AND (
               src.key=ANY($2::text[]) OR ver.key=ANY($2) OR ver.value->>'body_identity'=ANY($2)
               OR ver.value->'acquisition'->>'content_hash'=ANY($2)
               OR ver.value->'acquisition'->>'source_digest'=ANY($2))
           UNION ALL
           SELECT a.session_id, a.owner_id FROM research_source_assets a
           JOIN document_source_originals o ON o.owner_id=a.owner_id AND o.source_id=a.document_source_id
             AND o.parse_version_id=a.document_parse_version
           WHERE ($1::uuid IS NULL OR a.owner_id=$1) AND o.content_hash=ANY($2)""", owner, keys,
    )
    memories = await conn.fetch(
        """SELECT m.owner_id, m.source_task_id, m.episode_id, s.id AS session_id
           FROM research_episodic_memory m LEFT JOIN research_sessions s
             ON s.id::text=m.source_task_id AND s.owner_id=m.owner_id
           WHERE ($1::uuid IS NULL OR m.owner_id=$1) AND (
               m.applicable_conditions->>'source_digest'=ANY($2::text[])
               OR m.provenance->>'source_digest'=ANY($2)
               OR m.provenance->>'source_artifact_digest'=ANY($2)
               OR m.provenance->'source_digests' ?| $2)""", owner, keys,
    )
    return evidence, memories


def _operation(count, *, requested=True):
    return {"status": ("applied" if count else "no_match") if requested else "skipped", "count": count}


@asynccontextmanager
async def _containment_transaction(pool, operations):
    try:
        async with pool.acquire() as conn, conn.transaction():
            yield conn
    except asyncpg.PostgresError as exc:
        # No operation in this transaction can be reported as committed.
        logging.getLogger(__name__).error("Containment database error: %s", type(exc).__name__)
        failed = {name: {"status": "rolled_back", "count": 0} for name in operations}
        failed["transaction"] = {"status": "failed", "count": 0}
        raise HTTPException(503, {"contained": False, "operations": failed}) from exc


@router.post('/incidents/contain')
async def contain_security_incident(payload: IncidentContainmentRequest, principal: Admin):
    owner, session = payload.owner_id, payload.session_id
    server = (payload.mcp_server_id or "").strip()
    digest = (payload.source_digest or "").strip()
    if not any((owner, session, server, digest)):
        raise HTTPException(422, "containment_target_required")
    owner_only = owner and not (session or server or digest)
    sessions, owners = set(), set()
    snapshot = None
    operations = {}
    unmatched = []
    revoked = []
    credential_counts = {"auth_sessions": 0, "auth_api_tokens": 0}
    pool = await get_db_pool()
    async with _containment_transaction(pool, operations) as conn:
        if owner_only:
            found = await conn.fetchval("SELECT id FROM auth_principals WHERE id=$1", owner)
            if found:
                owners.add(str(found))
            else:
                unmatched.append("owner_id")
        if owner_only or session:
            direct = await conn.fetch(
                """SELECT id, owner_id FROM research_sessions WHERE ($1::uuid IS NULL OR owner_id=$1)
                   AND ($2::uuid IS NULL OR id=$2)""", owner, session,
            )
            if session and not direct:
                unmatched.append("session_id")
            sessions.update(str(r["id"]) for r in direct)
            owners.update(str(r["owner_id"]) for r in direct if r["owner_id"])

        evidence, memories = [], []
        if digest:
            evidence, memories = await _digest_targets(conn, digest, owner)
            if not (evidence or memories):
                unmatched.append("source_digest")
            for row in [*evidence, *memories]:
                if row["session_id"]:
                    sessions.add(str(row["session_id"]))
                if row["owner_id"]:
                    owners.add(str(row["owner_id"]))
        operations["source_lookup"] = {
            **_operation(len(evidence) + len(memories), requested=bool(digest)),
            "evidence": len(evidence), "memories": len(memories),
        }

        quarantined = 0
        if server:
            registered = await conn.fetchval(
                """UPDATE mcp_server_registry SET trust_status='quarantined',updated_at=NOW()
                   WHERE server_id=$1 RETURNING server_id""", server,
            )
            drawing_owner = await conn.fetchval(
                """UPDATE user_mcp_servers SET trust_status='quarantined', enabled=FALSE, approved_at=NULL,
                   approved_tools_sha256=NULL, revision=revision+1, updated_at=NOW()
                   WHERE id::text=$1 AND ($2::uuid IS NULL OR owner_id=$2) RETURNING owner_id""", server, owner,
            )
            quarantined = int(bool(registered)) + int(bool(drawing_owner))
            if drawing_owner:
                owners.add(str(drawing_owner))
            calls = await conn.fetch(
                """SELECT DISTINCT s.id, s.owner_id FROM tool_call_audit a JOIN research_sessions s ON s.id=a.session_id
                   WHERE ($2::uuid IS NULL OR s.owner_id=$2) AND (
                       a.safety_json->>'mcp_server_id'=$1 OR a.safety_json->>'server_id'=$1
                       OR a.args_json->>'server_id'=$1 OR a.args_json->>'mcp_server_id'=$1
                       OR starts_with(a.tool_name, 'mcp::' || $1 || '::')
                       OR (a.tool_name='mcp_proxy' AND starts_with(a.args_json->>'query', $1 || ':'))
                   )""", server, owner,
            )
            sessions.update(str(r["id"]) for r in calls)
            owners.update(str(r["owner_id"]) for r in calls if r["owner_id"])
            if quarantined:
                entry = _switch_entry("mcp_server", server, payload.reason, principal)
                snapshot = await change_kill_switch(conn, principal.id, add=entry)
            else:
                unmatched.append("mcp_server_id")
        operations["server_quarantine"] = _operation(quarantined, requested=bool(server))
        operations["kill_switch"] = _operation(int(snapshot is not None), requested=bool(server))

        canceled = await _cancel_sessions(conn, sessions=sorted(sessions)) if sessions else 0
        operations["cancel_sessions"] = _operation(canceled, requested=bool(sessions))
        if payload.revoke_credentials and owners:
            revoked, credential_counts = await invalidate_credentials(conn, sorted(owners))
        operations["revoke_credentials"] = {
            **_operation(len(revoked), requested=payload.revoke_credentials), **credential_counts,
        }

        # Quarantine using the actual owner/task pair, never a UUID cast of arbitrary source_task_id text.
        affected = await conn.fetch(
            """UPDATE research_episodic_memory m SET trust_tier='quarantined', validation_status='revoked',
                   provenance=provenance || '{"verified_by_owner":false}'::jsonb
               WHERE (validation_status<>'revoked' OR trust_tier<>'quarantined') AND (
                 m.owner_id=$1::uuid OR EXISTS (
                    SELECT 1 FROM research_sessions s WHERE s.id=ANY($2::uuid[])
                    AND s.id::text=m.source_task_id AND s.owner_id=m.owner_id)
                 OR (m.owner_id,m.episode_id) IN (SELECT * FROM unnest($3::uuid[], $4::text[]))
               ) RETURNING episode_id""",
            owner if owner_only else None, sorted(sessions),
            [r["owner_id"] for r in memories], [r["episode_id"] for r in memories],
        )
        operations["quarantine_memories"] = _operation(len(affected))

    # No local publication or SSE disconnect until the transaction has committed.
    if snapshot:
        install_kill_switches(snapshot)
    notified = 0
    for principal_id in revoked:
        if await publish_auth_revocation(None, principal_id=principal_id, reason="incident_containment"):
            notified += 1
    operations["revocation_notifications"] = _operation(notified, requested=bool(revoked))
    if notified < len(revoked):
        operations["revocation_notifications"]["status"] = "failed"
        unmatched.append("revocation_notifications")
    if payload.revoke_credentials and set(revoked) != owners:
        unmatched.append("credentials")
    applied = bool(canceled or quarantined or revoked or affected)
    return {
        "contained": applied and not unmatched,
        "operations": operations, "unmatched_targets": unmatched,
        "impacted_sessions": sorted(sessions), "impacted_owners": sorted(owners),
        "revoked_memories": len(affected), "canceled_sessions": canceled,
        "mcp_server_quarantined": server if quarantined else None,
    }

