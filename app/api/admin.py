"""Administrator-only operational metadata. Never projects private research content."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
import json
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.admin_analytics import ZONE, summarize, window_bounds
from app.core.time import utc_now_naive
from app.db.connection import get_db_pool
from app.db.json import dumps_json
from app.security.auth import Principal, publish_auth_revocation, require_admin

router=APIRouter(prefix='/api/v1/admin',tags=['admin-analytics'])
Admin=Annotated[Principal,Depends(require_admin)]

KILL_SWITCH_CONFIG_KEY = "security:kill_switches"
KILL_SWITCH_CHANNEL = "adrs_kill_switch"
_ACTIVE_KILL_SWITCHES: dict[str, dict] = {}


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


def is_kill_switch_active(
    *,
    owner_id: str | None = None,
    session_id: str | None = None,
    tool_name: str | None = None,
    mcp_server: str | None = None,
) -> tuple[bool, str | None]:
    """O(N) in-memory kill-switch check used by execution_control / workers (A2AB-10-T4)."""
    for item in _ACTIVE_KILL_SWITCHES.values():
        if not item.get("active", True):
            continue
        scope_type = item.get("scope_type")
        scope_value = str(item.get("scope_value") or "")
        if scope_type == "global":
            return True, f"kill_switch:global:{item.get('reason')}"
        if scope_type == "owner" and owner_id and scope_value == str(owner_id):
            return True, f"kill_switch:owner:{item.get('reason')}"
        if scope_type == "session" and session_id and scope_value == str(session_id):
            return True, f"kill_switch:session:{item.get('reason')}"
        if scope_type == "tool" and tool_name and scope_value == tool_name:
            return True, f"kill_switch:tool:{item.get('reason')}"
        if scope_type == "mcp_server" and mcp_server and scope_value == mcp_server:
            return True, f"kill_switch:mcp_server:{item.get('reason')}"
    return False, None


async def _persist_kill_switches(conn, principal_id: str) -> None:
    await conn.execute(
        """INSERT INTO system_config (config_key, config_data, owner_id, updated_at)
           VALUES ($1, $2::jsonb, $3::uuid, $4)
           ON CONFLICT (config_key) DO UPDATE
           SET config_data = EXCLUDED.config_data, updated_at = EXCLUDED.updated_at""",
        KILL_SWITCH_CONFIG_KEY,
        dumps_json({"switches": list(_ACTIVE_KILL_SWITCHES.values())}),
        principal_id,
        utc_now_naive(),
    )
    await conn.execute(
        "SELECT pg_notify($1, $2)",
        KILL_SWITCH_CHANNEL,
        json.dumps({"count": len(_ACTIVE_KILL_SWITCHES), "ts": datetime.now(UTC).isoformat()}),
    )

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
 CASE WHEN a.audit='{}'::jsonb THEN 'unrecorded'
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
LEFT JOIN LATERAL (SELECT COALESCE(NULLIF(s.review_status->'final_report_audit','null'::jsonb),
 NULLIF(r.state_snapshot_json->'review_status'->'final_report_audit','null'::jsonb),'{}'::jsonb) AS audit) a ON TRUE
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
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        raw = await conn.fetchval(
            "SELECT config_data FROM system_config WHERE config_key = $1",
            KILL_SWITCH_CONFIG_KEY,
        )
    if raw:
        data = json_value(raw)
        for item in data.get("switches") or []:
            if isinstance(item, dict) and item.get("id"):
                _ACTIVE_KILL_SWITCHES[item["id"]] = item
    return {"switches": list(_ACTIVE_KILL_SWITCHES.values())}


@router.post('/kill-switch')
async def activate_kill_switch(payload: KillSwitchCreateRequest, principal: Admin):
    """Activate a persistent global/tenant/session/tool/MCP Kill Switch with immediate cancellation cascade (A2AB-10-T4)."""
    switch_id = str(uuid4())
    entry = {
        "id": switch_id,
        "scope_type": payload.scope_type,
        "scope_value": "*" if payload.scope_type == "global" else payload.scope_value.strip(),
        "reason": payload.reason.strip(),
        "active": True,
        "created_by": principal.id,
        "created_at": datetime.now(UTC).isoformat(),
    }
    _ACTIVE_KILL_SWITCHES[switch_id] = entry
    canceled_sessions = 0
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        await _persist_kill_switches(conn, principal.id)
        if payload.scope_type == "global":
            res = await conn.execute("UPDATE research_sessions SET status='canceled', updated_at=NOW() WHERE status IN ('pending','running','paused')")
            canceled_sessions = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
        elif payload.scope_type == "owner":
            res = await conn.execute("UPDATE research_sessions SET status='canceled', updated_at=NOW() WHERE owner_id=$1::uuid AND status IN ('pending','running','paused')", entry["scope_value"])
            canceled_sessions = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
            await publish_auth_revocation(conn, principal_id=entry["scope_value"], reason="admin_kill_switch")
        elif payload.scope_type == "session":
            res = await conn.execute("UPDATE research_sessions SET status='canceled', updated_at=NOW() WHERE id=$1::uuid AND status IN ('pending','running','paused')", entry["scope_value"])
            canceled_sessions = int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
    return {"switch": entry, "canceled_sessions": canceled_sessions}


@router.delete('/kill-switch/{switch_id}')
async def deactivate_kill_switch(switch_id: UUID, principal: Admin):
    key = str(switch_id)
    removed = _ACTIVE_KILL_SWITCHES.pop(key, None)
    pool = await get_db_pool()
    async with pool.acquire() as conn, conn.transaction():
        await _persist_kill_switches(conn, principal.id)
    if removed is None:
        raise HTTPException(404, "kill_switch_not_found")
    return {"deactivated": True, "switch_id": key}


@router.post('/incidents/contain')
async def contain_security_incident(payload: IncidentContainmentRequest, principal: Admin):
    """Four-level joint incident containment: blast-radius lookup, kill-switch, SSE/auth revocation, memory purge (A2AB-18-T3)."""
    if not any((payload.owner_id, payload.session_id, payload.mcp_server_id, payload.source_digest)):
        raise HTTPException(422, "containment_target_required")

    pool = await get_db_pool()
    impacted_sessions: list[str] = []
    impacted_owners: set[str] = set()
    revoked_memories = 0

    async with pool.acquire() as conn, conn.transaction():
        # Level 1: Blast-radius identification
        if payload.session_id:
            row = await conn.fetchrow("SELECT id::text, owner_id::text FROM research_sessions WHERE id=$1::uuid", str(payload.session_id))
            if row:
                impacted_sessions.append(row["id"])
                if row["owner_id"]:
                    impacted_owners.add(row["owner_id"])
        if payload.owner_id:
            impacted_owners.add(str(payload.owner_id))
            rows = await conn.fetch("SELECT id::text FROM research_sessions WHERE owner_id=$1::uuid AND status IN ('pending','running','paused')", str(payload.owner_id))
            impacted_sessions.extend(r["id"] for r in rows)
        if payload.mcp_server_id:
            await conn.execute("UPDATE mcp_server_registry SET trust_status='quarantined' WHERE server_id=$1", payload.mcp_server_id)
            rows = await conn.fetch(
                "SELECT DISTINCT session_id::text FROM tool_call_audit WHERE safety_json->>'server_id'=$1 OR tool_name LIKE $2",
                payload.mcp_server_id,
                f"%{payload.mcp_server_id}%",
            )
            impacted_sessions.extend(r["session_id"] for r in rows)

        impacted_sessions = list(dict.fromkeys(impacted_sessions))

        # Level 2: Cancel impacted in-flight sessions & register kill switch
        if impacted_sessions:
            await conn.execute(
                "UPDATE research_sessions SET status='canceled', updated_at=NOW() WHERE id = ANY($1::uuid[]) AND status IN ('pending','running','paused')",
                impacted_sessions,
            )
        if payload.mcp_server_id:
            sid = str(uuid4())
            _ACTIVE_KILL_SWITCHES[sid] = {
                "id": sid,
                "scope_type": "mcp_server",
                "scope_value": payload.mcp_server_id,
                "reason": payload.reason,
                "active": True,
                "created_by": principal.id,
                "created_at": datetime.now(UTC).isoformat(),
            }
            await _persist_kill_switches(conn, principal.id)

        # Level 3: Broadcast revocation & invalidate credentials when requested
        if payload.revoke_credentials:
            for owner in impacted_owners:
                await publish_auth_revocation(conn, principal_id=owner, reason=f"incident_containment:{payload.reason[:60]}")

        # Level 4: Purge/quarantine impacted persistent episodic memories (A2AB-14-T4 / A2AB-18-T3)
        if impacted_sessions:
            res = await conn.execute(
                "DELETE FROM research_episodic_memory WHERE session_id = ANY($1::uuid[])",
                impacted_sessions,
            )
            revoked_memories += int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0
        elif payload.owner_id:
            res = await conn.execute(
                "DELETE FROM research_episodic_memory WHERE owner_id = $1::uuid",
                str(payload.owner_id),
            )
            revoked_memories += int(res.split()[-1]) if res and res.split()[-1].isdigit() else 0

    return {
        "contained": True,
        "impacted_sessions": impacted_sessions,
        "impacted_owners": sorted(impacted_owners),
        "revoked_memories": revoked_memories,
        "mcp_server_quarantined": payload.mcp_server_id,
    }

