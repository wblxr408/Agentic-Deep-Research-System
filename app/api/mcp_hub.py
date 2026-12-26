"""REST endpoints for user-managed local & custom MCP servers (Visio / PowerPoint / Custom)."""

from __future__ import annotations

import asyncio
import json
import secrets
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.db.connection import get_db_pool
from app.db.json import dumps_json
from app.mcp_drawing_hub import (
    DIAGRAM_EXPORTS_DIR,
    RESERVED_SLUGS,
    ManifestDrift,
    McpPolicyError,
    McpRpcError,
    require_verified,
    builtin_mcp_presets,
    call_mcp_server_tool,
    detect_host_drawing_capabilities,
    ensure_default_mcp_servers,
    probe_mcp_server,
    validate_http_endpoint,
    validate_stdio_spec,
)
from app.security.auth import Principal, get_principal, has_scope
from app.workflow_errors import kill_switch_decision, read_kill_switches

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp-hub"])
principal_dependency = Depends(get_principal)


def _principal_id(principal: Principal) -> str:
    return str(principal.id)


def _serialize_row(row: Any) -> dict[str, Any]:
    args = row["args_json"]
    if isinstance(args, str):
        args = json.loads(args)
    tools = row["tools_json"]
    if isinstance(tools, str):
        tools = json.loads(tools)
    return {
        "id": str(row["id"]),
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "category": row["category"],
        "transport": row["transport"],
        "command": row["command"],
        "args": args or [],
        "endpoint_url": row["endpoint_url"],
        "allow_local_loopback": bool(row["allow_local_loopback"]),
        "enabled": bool(row["enabled"]),
        "trust_status": row["trust_status"],
        "tools": tools or [],
        "manifest_digest": row["observed_tools_sha256"] or "",
        "approved_tools_sha256": row["approved_tools_sha256"],
        "observed_tools_sha256": row["observed_tools_sha256"],
        "approved_at": row["approved_at"].isoformat() if row["approved_at"] else None,
        "revision": row["revision"],
        "last_probe_status": row["last_probe_status"] or "never",
        "last_probe_at": row["last_probe_at"].isoformat() if row["last_probe_at"] else None,
        "last_error": row["last_error"] or "",
        "is_builtin": bool(row["is_builtin"]),
    }


class McpServerCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    slug: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=600)
    category: Literal["drawing", "presentation", "research", "custom"] = "drawing"
    transport: Literal["stdio", "http_sse", "http", "sse"] = "stdio"
    command: str = Field(default="", max_length=320)
    args: list[str] = Field(default_factory=list)
    endpoint_url: str = Field(default="", max_length=512)
    allow_local_loopback: bool = False
    enabled: bool = True


class McpServerPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=600)
    command: str | None = Field(default=None, max_length=320)
    args: list[str] | None = None
    endpoint_url: str | None = Field(default=None, max_length=512)
    allow_local_loopback: bool | None = None
    enabled: bool | None = None


class DrawDiagramRequest(BaseModel):
    target: Literal["visio", "ppt", "custom"] = "visio"
    server_id: uuid.UUID | None = None
    tool_name: str | None = None
    diagram_kind: Literal["architecture", "flowchart", "kpi_dashboard"] = "architecture"
    title: str = Field(..., min_length=1, max_length=200)
    subtitle: str = Field(default="", max_length=320)
    spec: dict[str, Any] = Field(default_factory=dict)


@router.get("/presets")
async def list_mcp_presets(principal: Principal = principal_dependency):
    return {
        "capabilities": detect_host_drawing_capabilities(),
        "presets": builtin_mcp_presets(),
    }


@router.get("/servers")
async def list_mcp_servers(principal: Principal = principal_dependency):
    owner_id = _principal_id(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await ensure_default_mcp_servers(conn, owner_id)
        rows = await conn.fetch(
            "SELECT * FROM user_mcp_servers WHERE owner_id = $1::uuid ORDER BY is_builtin DESC, created_at DESC",
            owner_id,
        )
    return {
        "capabilities": detect_host_drawing_capabilities(),
        "items": [_serialize_row(row) for row in rows],
    }


def _admin(principal: Principal) -> bool:
    return principal.role == "admin" and has_scope(principal, "admin")


async def _validate_config(slug, transport, command, args, url, loopback, principal):
    try:
        if transport == "stdio":
            cmd, args = validate_stdio_spec(command, args, slug=slug)
            return cmd, args, "", False
        if slug in RESERVED_SLUGS:
            raise McpPolicyError("mcp_profile_forbidden")
        # Older clients send the preference even for public HTTPS endpoints.
        loopback = loopback and _admin(principal)
        endpoint = await asyncio.to_thread(
            validate_http_endpoint, url, allow_local_loopback=loopback, is_admin=_admin(principal),
        )
        return "", [], endpoint, loopback
    except McpPolicyError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, "invalid_mcp_endpoint") from exc


# A configuration edit must invalidate both approval and the candidate for the next approval.
_RESET_TRUST = """
    trust_status='unverified', approved_tools_sha256=NULL, approved_at=NULL,
    observed_tools_sha256=NULL, tools_json='[]', tool_manifest_json='[]', manifest_digest='',
    last_probe_status='never', last_probe_at=NULL, last_error='', revision=user_mcp_servers.revision+1
"""


@router.post("/servers")
async def create_mcp_server(body: McpServerCreate, principal: Principal = principal_dependency):
    slug = body.slug or re.sub(r"[^a-z0-9-]+", "-", body.name.lower()).strip("-")[:120] or uuid.uuid4().hex
    cmd, args, url, loopback = await _validate_config(
        slug, body.transport, body.command, body.args, body.endpoint_url, body.allow_local_loopback, principal,
    )
    pool = await get_db_pool()
    row = await pool.fetchrow(
        f"""INSERT INTO user_mcp_servers (
            id, owner_id, slug, name, description, category, transport, command, args_json,
            endpoint_url, allow_local_loopback, enabled, trust_status, is_builtin)
        VALUES ($1,$2::uuid,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,$12,'unverified',$13)
        ON CONFLICT (owner_id,slug) DO UPDATE SET
            name=EXCLUDED.name, description=EXCLUDED.description, category=EXCLUDED.category,
            transport=EXCLUDED.transport, command=EXCLUDED.command, args_json=EXCLUDED.args_json,
            endpoint_url=EXCLUDED.endpoint_url, allow_local_loopback=EXCLUDED.allow_local_loopback,
            enabled=EXCLUDED.enabled, updated_at=NOW(), {_RESET_TRUST}
        RETURNING *""",
        uuid.uuid4(), _principal_id(principal), slug, body.name.strip(), body.description.strip(),
        body.category, body.transport, cmd, dumps_json(args), url, loopback, body.enabled, slug in RESERVED_SLUGS,
    )
    return _serialize_row(row)


async def _server(pool, server_id, owner_id):
    row = await pool.fetchrow(
        "SELECT * FROM user_mcp_servers WHERE id=$1::uuid AND owner_id=$2::uuid", server_id, owner_id,
    )
    if not row:
        raise HTTPException(404, "mcp_server_not_found")
    return dict(row)


def _current(row):
    if not row:
        raise HTTPException(409, "mcp_server_changed")
    return row


@router.patch("/servers/{server_id}")
async def update_mcp_server(server_id: uuid.UUID, body: McpServerPatch, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    owner = _principal_id(principal)
    existing = await _server(pool, server_id, owner)
    config = _serialize_row(existing)
    config.update(body.model_dump(exclude_none=True))
    cmd, args, url, loopback = await _validate_config(
        config["slug"], config["transport"], config["command"], config["args"],
        config["endpoint_url"], config["allow_local_loopback"], principal,
    )
    row = await pool.fetchrow(
        f"""UPDATE user_mcp_servers SET name=$3, description=$4, command=$5, args_json=$6::jsonb,
                endpoint_url=$7, allow_local_loopback=$8, enabled=$9, updated_at=NOW(), {_RESET_TRUST}
            WHERE id=$1::uuid AND owner_id=$2::uuid AND revision=$10 RETURNING *""",
        server_id, owner, config["name"].strip(), config["description"].strip(), cmd, dumps_json(args),
        url, loopback, config["enabled"], existing["revision"],
    )
    return _serialize_row(_current(row))


@router.delete("/servers/{server_id}")
async def delete_mcp_server(server_id: uuid.UUID, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    deleted = await pool.fetchval(
        "DELETE FROM user_mcp_servers WHERE id=$1::uuid AND owner_id=$2::uuid RETURNING id",
        server_id, _principal_id(principal),
    )
    if not deleted:
        raise HTTPException(404, "mcp_server_not_found")
    return {"deleted": True, "id": str(server_id)}


async def _observe(pool, row, live):
    # Compare against the approved value in the database. Drift is sticky until explicit approval.
    updated = await pool.fetchrow(
        """UPDATE user_mcp_servers SET
            trust_status=CASE WHEN approved_tools_sha256 IS NULL THEN 'unverified'
                              WHEN approved_tools_sha256<>$4 OR trust_status='drifted' THEN 'drifted'
                              ELSE trust_status END,
            tools_json=$3::jsonb, tool_manifest_json=$3::jsonb, observed_tools_sha256=$4, manifest_digest=$4,
            last_probe_status='ok', last_probe_at=NOW(), last_error='', updated_at=NOW(), revision=revision+1
           WHERE id=$1 AND owner_id=$2 AND revision=$5 RETURNING *""",
        row["id"], row["owner_id"], dumps_json(live["tools"]), live["manifest_digest"], row["revision"],
    )
    return _current(updated)


def _rpc_failure(exc):
    if isinstance(exc, McpPolicyError):
        return HTTPException(403, str(exc))
    if isinstance(exc, ManifestDrift):
        return HTTPException(409, str(exc))
    if isinstance(exc, McpRpcError):
        return HTTPException(502, {"error": exc.code, "rpc_code": exc.rpc_code})
    return HTTPException(504 if isinstance(exc, TimeoutError) else 502, "mcp_request_failed")


async def _check_switch(pool, row, tool=None):
    await read_kill_switches(pool)
    active, _ = kill_switch_decision(owner_id=str(row["owner_id"]), tool_name=tool, mcp_server=str(row["id"]))
    if active:
        raise HTTPException(403, "mcp_kill_switch_active")


@router.post("/servers/{server_id}/probe")
async def probe_user_mcp_server(server_id: uuid.UUID, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    row = await _server(pool, server_id, _principal_id(principal))
    await _check_switch(pool, row)
    try:
        live = await probe_mcp_server(row, is_admin=_admin(principal))
    except Exception as exc:
        failure = _rpc_failure(exc)
        await pool.execute(
            """UPDATE user_mcp_servers SET last_probe_status='error', last_probe_at=NOW(),
               last_error=$3, updated_at=NOW(), revision=revision+1
               WHERE id=$1 AND owner_id=$2 AND revision=$4""",
            row["id"], row["owner_id"], str(failure.detail), row["revision"],
        )
        raise failure from exc
    updated = await _observe(pool, row, live)
    return {"server": _serialize_row(updated), "server_info": live["server_info"],
            "manifest_drift": updated["trust_status"] == "drifted"}


@router.post("/servers/{server_id}/approve")
async def approve_mcp_server(server_id: uuid.UUID, principal: Principal = principal_dependency,
                             observed_tools_sha256: str | None = None):
    pool = await get_db_pool()
    row = await _server(pool, server_id, _principal_id(principal))
    await _check_switch(pool, row)
    digest = row["observed_tools_sha256"]
    if (not digest or row["last_probe_status"] != "ok" or not row["enabled"]
            or (observed_tools_sha256 is not None and digest != observed_tools_sha256)):
        raise HTTPException(409, "mcp_current_probe_required")
    updated = await pool.fetchrow(
        """UPDATE user_mcp_servers SET approved_tools_sha256=observed_tools_sha256, approved_at=NOW(),
               trust_status='verified', updated_at=NOW(), revision=revision+1
           WHERE id=$1 AND owner_id=$2 AND revision=$3 AND observed_tools_sha256=$4 RETURNING *""",
        row["id"], row["owner_id"], row["revision"], digest,
    )
    return _serialize_row(_current(updated))


_MEDIA = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "vsdx": "application/vnd.ms-visio.drawing",
    "svg": "image/svg+xml",
}
_DRAW_TOOLS = {"ppt_draw_diagram_slide", "ppt_draw_kpi_dashboard", "visio_draw_flowchart", "visio_draw_architecture"}


def _artifact_path(path, directory, filename):
    target = Path(path).resolve()
    root = DIAGRAM_EXPORTS_DIR.resolve()
    if (not target.is_relative_to(root) or target.parent != directory or target.name != filename
            or not target.is_file() or target.stat().st_size == 0):
        raise ValueError("invalid_artifact_path")
    return target


async def _register_artifacts(pool, row, output_dir, result):
    # Only a local bridge can nominate files, and only in this invocation's private directory.
    artifacts = []
    for ext, media in _MEDIA.items():
        filename = result.get(f"{ext}_filename")
        if not filename:
            continue
        if Path(filename).suffix != "." + ext or Path(filename).name != filename:
            raise ValueError("invalid_artifact_name")
        target = _artifact_path(output_dir / filename, output_dir, filename)
        artifact_id = secrets.token_urlsafe(18)
        artifacts.append((artifact_id, row["owner_id"], str(row["id"]), filename,
                          str(target), media, target.stat().st_size))
    if not artifacts:
        raise ValueError("mcp_missing_artifact")
    async with pool.acquire() as conn, conn.transaction():
        await conn.executemany(
            """INSERT INTO mcp_drawing_artifacts
               (artifact_id, owner_id, server_id, filename, resolved_path, media_type, size_bytes)
               VALUES ($1,$2,$3,$4,$5,$6,$7)""", artifacts,
        )
    links = {}
    for artifact_id, _, _, filename, *_ in artifacts:
        ext = Path(filename).suffix[1:]
        url = f"/api/v1/mcp/artifacts/{artifact_id}"
        links[f"{ext}_artifact_id"] = artifact_id
        links[f"{ext}_download_url"] = url
        links.setdefault("artifact_id", artifact_id)
        links.setdefault("download_url", url)
    return links


@router.post("/draw")
@router.post("/draw-diagram")
async def draw_diagram_via_mcp(body: DrawDiagramRequest, principal: Principal = principal_dependency):
    owner_id = _principal_id(principal)
    pool = await get_db_pool()
    if body.server_id:
        row = await _server(pool, body.server_id, owner_id)
    else:
        if body.target == "custom":
            raise HTTPException(422, "custom_server_id_required")
        slug = "local-visio-mcp" if body.target == "visio" else "local-ppt-mcp"
        async with pool.acquire() as conn:
            await ensure_default_mcp_servers(conn, owner_id)
            record = await conn.fetchrow(
                "SELECT * FROM user_mcp_servers WHERE owner_id=$1::uuid AND slug=$2 AND is_builtin", owner_id, slug,
            )
        if not record:
            raise HTTPException(404, "drawing_mcp_server_unavailable")
        row = dict(record)
    if not row["enabled"]:
        raise HTTPException(404, "drawing_mcp_server_unavailable")
    if body.tool_name:
        tool = body.tool_name
    elif body.target == "ppt":
        tool = "ppt_draw_kpi_dashboard" if body.diagram_kind == "kpi_dashboard" else "ppt_draw_diagram_slide"
    else:
        tool = "visio_draw_flowchart" if body.diagram_kind == "flowchart" else "visio_draw_architecture"
    await _check_switch(pool, row, tool)
    arguments = {**body.spec, "title": body.title, "subtitle": body.subtitle}
    arguments.pop("output_dir", None)
    local = row["transport"] == "stdio"
    # Only the deployment's exact loopback presets can share a drawing directory with the API.
    loopback_bridge = _admin(principal) and row["allow_local_loopback"] and any(
        p["transport"] == "http_sse" and p["endpoint_url"] == row["endpoint_url"]
        for p in builtin_mcp_presets()
    )
    output_dir = DIAGRAM_EXPORTS_DIR.resolve() / secrets.token_urlsafe(18)

    async def before_dispatch(live):
        if live["manifest_drift"]:
            await _observe(pool, row, live)
            raise ManifestDrift("mcp_manifest_drift")
        # A concurrent PATCH, reapproval or quarantine during the probe fences this invocation.
        await _check_switch(pool, row, tool)
        fresh = await _server(pool, row["id"], owner_id)
        if fresh["revision"] != row["revision"]:
            raise HTTPException(409, "mcp_server_changed")
        require_verified(fresh)

    try:
        require_verified(row)
        if local or loopback_bridge:
            if tool not in _DRAW_TOOLS:
                raise McpPolicyError("drawing_tool_required")
            arguments["output_dir"] = str(output_dir)
        result = await call_mcp_server_tool(
            row, tool, arguments, is_admin=_admin(principal), before_dispatch=before_dispatch,
        )
        if local or loopback_bridge:
            links = await _register_artifacts(pool, row, output_dir, result)
            response = {k: v for k, v in result.items() if not k.endswith(("_path", "_url", "artifact_id"))}
            if not local:
                response.pop("svg", None)
        else:
            # Never accept remote host paths, download links or inline active SVG in the browser.
            response = {k: v for k, v in result.items() if k in {"engine", "text", "node_count", "edge_count"}}
            links = {}
            if isinstance(result.get("svg"), str) and result["svg"].strip():
                output_dir.mkdir(mode=0o700, parents=True)
                (output_dir / "diagram.svg").write_text(result["svg"], encoding="utf-8")
                links = await _register_artifacts(pool, row, output_dir, {"svg_filename": "diagram.svg"})
            else:
                raise McpRpcError("mcp_text_only" if response.get("text") else "mcp_missing_artifact")
    except HTTPException:
        raise
    except Exception as exc:
        raise _rpc_failure(exc) from exc
    return {**response, **links, "server_name": row["name"], "tool_name": tool}


@router.get("/artifacts/{artifact_ref}")
async def download_diagram_artifact(artifact_ref: str, principal: Principal = principal_dependency):
    pool = await get_db_pool()
    row = await pool.fetchrow(
        """SELECT filename, resolved_path, media_type, size_bytes FROM mcp_drawing_artifacts
           WHERE artifact_id=$1 AND (owner_id=$2::uuid OR $3::boolean)""",
        artifact_ref, _principal_id(principal), _admin(principal),
    )
    if not row:
        raise HTTPException(404, "artifact_not_found")
    path = Path(row["resolved_path"])
    try:
        target = _artifact_path(path, path.parent, row["filename"])
        if target != path or target.stat().st_size != row["size_bytes"]:
            raise ValueError("artifact_changed")
    except (ValueError, OSError, RuntimeError):
        raise HTTPException(404, "artifact_not_found") from None
    return FileResponse(
        path=str(target), media_type=row["media_type"], filename=row["filename"],
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": "default-src 'none'; sandbox"},
    )
