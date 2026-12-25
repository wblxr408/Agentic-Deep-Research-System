"""REST endpoints for user-managed local & custom MCP servers (Visio / PowerPoint / Custom)."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.core.time import utc_now_naive
from app.db.connection import get_db_pool
from app.db.json import dumps_json
from app.mcp_drawing_hub import (
    DIAGRAM_EXPORTS_DIR,
    builtin_mcp_presets,
    call_mcp_server_tool,
    detect_host_drawing_capabilities,
    ensure_default_mcp_servers,
    probe_mcp_server,
    validate_http_endpoint,
    validate_stdio_spec,
)
from app.security.auth import Principal, get_principal

router = APIRouter(prefix="/api/v1/mcp", tags=["mcp-hub"])
principal_dependency = Depends(get_principal)


def _principal_id(principal: Principal) -> str:
    return str(principal.id)


def _serialize_row(row: Any) -> dict[str, Any]:
    args = row["args_json"]
    if isinstance(args, str):
        args = json.loads(args)
    tools = row["tool_manifest_json"]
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
        "manifest_digest": row["manifest_digest"] or "",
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
    transport: Literal["stdio", "http_sse"] = "stdio"
    command: str = Field(default="", max_length=320)
    args: list[str] = Field(default_factory=list)
    endpoint_url: str = Field(default="", max_length=512)
    allow_local_loopback: bool = True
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
    server_id: str | None = None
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


@router.post("/servers")
async def create_mcp_server(body: McpServerCreate, principal: Principal = principal_dependency):
    owner_id = _principal_id(principal)
    try:
        if body.transport == "stdio":
            cmd, args = validate_stdio_spec(body.command, body.args)
            endpoint_url = ""
        else:
            endpoint_url = validate_http_endpoint(body.endpoint_url, allow_local_loopback=body.allow_local_loopback)
            cmd, args = "", []
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    raw_slug = body.slug or re.sub(r"[^a-z0-9-]+", "-", body.name.lower()).strip("-") or f"mcp-{uuid.uuid4().hex[:6]}"
    slug = raw_slug[:100]
    now = utc_now_naive()
    server_id = str(uuid.uuid4())
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        exists = await conn.fetchval(
            "SELECT id FROM user_mcp_servers WHERE owner_id = $1::uuid AND slug = $2",
            owner_id,
            slug,
        )
        if exists:
            slug = f"{slug[:90]}-{uuid.uuid4().hex[:6]}"
        row = await conn.fetchrow(
            """
            INSERT INTO user_mcp_servers (
                id, owner_id, slug, name, description, category, transport,
                command, args_json, endpoint_url, allow_local_loopback,
                enabled, trust_status, is_builtin, created_at, updated_at
            )
            VALUES ($1::uuid,$2::uuid,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,$12,'pending',FALSE,$13,$13)
            RETURNING *
            """,
            server_id,
            owner_id,
            slug,
            body.name.strip(),
            body.description.strip(),
            body.category,
            body.transport,
            cmd,
            dumps_json(args),
            endpoint_url,
            body.allow_local_loopback,
            body.enabled,
            now,
        )
    return _serialize_row(row)


@router.patch("/servers/{server_id}")
async def update_mcp_server(
    server_id: uuid.UUID,
    body: McpServerPatch,
    principal: Principal = principal_dependency,
):
    owner_id = _principal_id(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT * FROM user_mcp_servers WHERE id = $1::uuid AND owner_id = $2::uuid",
            str(server_id),
            owner_id,
        )
        if not existing:
            raise HTTPException(status_code=404, detail="mcp_server_not_found")
        next_cmd = body.command if body.command is not None else existing["command"]
        existing_args = existing["args_json"]
        if isinstance(existing_args, str):
            existing_args = json.loads(existing_args)
        next_args = body.args if body.args is not None else list(existing_args or [])
        next_url = body.endpoint_url if body.endpoint_url is not None else existing["endpoint_url"]
        next_lb = body.allow_local_loopback if body.allow_local_loopback is not None else bool(existing["allow_local_loopback"])
        try:
            if existing["transport"] == "stdio":
                next_cmd, next_args = validate_stdio_spec(next_cmd, next_args)
            else:
                next_url = validate_http_endpoint(next_url, allow_local_loopback=next_lb)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        row = await conn.fetchrow(
            """
            UPDATE user_mcp_servers
            SET name = $3,
                description = $4,
                command = $5,
                args_json = $6::jsonb,
                endpoint_url = $7,
                allow_local_loopback = $8,
                enabled = $9,
                updated_at = $10
            WHERE id = $1::uuid AND owner_id = $2::uuid
            RETURNING *
            """,
            str(server_id),
            owner_id,
            body.name.strip() if body.name is not None else existing["name"],
            body.description.strip() if body.description is not None else existing["description"],
            next_cmd,
            dumps_json(next_args),
            next_url,
            next_lb,
            body.enabled if body.enabled is not None else bool(existing["enabled"]),
            utc_now_naive(),
        )
    return _serialize_row(row)


@router.delete("/servers/{server_id}")
async def delete_mcp_server(server_id: uuid.UUID, principal: Principal = principal_dependency):
    owner_id = _principal_id(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        res = await conn.execute(
            "DELETE FROM user_mcp_servers WHERE id = $1::uuid AND owner_id = $2::uuid",
            str(server_id),
            owner_id,
        )
    if res.endswith("0"):
        raise HTTPException(status_code=404, detail="mcp_server_not_found")
    return {"deleted": True, "id": str(server_id)}


@router.post("/servers/{server_id}/probe")
async def probe_user_mcp_server(server_id: uuid.UUID, principal: Principal = principal_dependency):
    owner_id = _principal_id(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM user_mcp_servers WHERE id = $1::uuid AND owner_id = $2::uuid",
            str(server_id),
            owner_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="mcp_server_not_found")
        now = utc_now_naive()
        try:
            probe_res = await probe_mcp_server(dict(row))
            updated = await conn.fetchrow(
                """
                UPDATE user_mcp_servers
                SET trust_status = $3,
                    tool_manifest_json = $4::jsonb,
                    manifest_digest = $5,
                    last_probe_status = 'ok',
                    last_probe_at = $6,
                    last_error = '',
                    updated_at = $6
                WHERE id = $1::uuid AND owner_id = $2::uuid
                RETURNING *
                """,
                str(server_id),
                owner_id,
                "drift" if probe_res["manifest_drift"] else "verified",
                dumps_json(probe_res["tools"]),
                probe_res["manifest_digest"],
                now,
            )
            return {
                "server": _serialize_row(updated),
                "server_info": probe_res["server_info"],
                "manifest_drift": probe_res["manifest_drift"],
            }
        except Exception as exc:
            err = f"{type(exc).__name__}: {str(exc)[:240]}"
            updated = await conn.fetchrow(
                """
                UPDATE user_mcp_servers
                SET last_probe_status = 'error',
                    last_probe_at = $3,
                    last_error = $4,
                    updated_at = $3
                WHERE id = $1::uuid AND owner_id = $2::uuid
                RETURNING *
                """,
                str(server_id),
                owner_id,
                now,
                err,
            )
            raise HTTPException(status_code=502, detail={"error": err, "server": _serialize_row(updated)}) from exc


@router.post("/draw-diagram")
async def draw_diagram_via_mcp(body: DrawDiagramRequest, principal: Principal = principal_dependency):
    owner_id = _principal_id(principal)
    pool = await get_db_pool()
    async with pool.acquire() as conn:
        await ensure_default_mcp_servers(conn, owner_id)
        if body.server_id:
            row = await conn.fetchrow(
                "SELECT * FROM user_mcp_servers WHERE id = $1::uuid AND owner_id = $2::uuid AND enabled = TRUE",
                body.server_id,
                owner_id,
            )
        else:
            target_slug = "local-visio-mcp" if body.target == "visio" else "local-ppt-mcp"
            row = await conn.fetchrow(
                "SELECT * FROM user_mcp_servers WHERE owner_id = $1::uuid AND slug = $2 AND enabled = TRUE",
                owner_id,
                target_slug,
            )
        if not row:
            raise HTTPException(status_code=404, detail="drawing_mcp_server_unavailable")

    if body.tool_name:
        tool_name = body.tool_name
    elif body.target == "ppt":
        tool_name = "ppt_draw_kpi_dashboard" if body.diagram_kind == "kpi_dashboard" else "ppt_draw_diagram_slide"
    else:
        tool_name = "visio_draw_flowchart" if body.diagram_kind == "flowchart" else "visio_draw_architecture"

    arguments = {
        "title": body.title,
        "subtitle": body.subtitle,
        **body.spec,
    }
    try:
        result = await call_mcp_server_tool(dict(row), tool_name, arguments)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"mcp_draw_failed:{exc}") from exc

    response: dict[str, Any] = {
        "server_name": row["name"],
        "tool_name": tool_name,
        **result,
    }
    if result.get("svg_filename"):
        response["svg_download_url"] = f"/api/v1/mcp/artifacts/{result['svg_filename']}"
    if result.get("vsdx_filename"):
        response["vsdx_download_url"] = f"/api/v1/mcp/artifacts/{result['vsdx_filename']}"
    if result.get("pptx_filename"):
        response["pptx_download_url"] = f"/api/v1/mcp/artifacts/{result['pptx_filename']}"
    return response


@router.get("/artifacts/{filename}")
async def download_diagram_artifact(filename: str, principal: Principal = principal_dependency):
    if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff.-]+\.(svg|vsdx|pptx)", filename):
        raise HTTPException(status_code=400, detail="invalid_artifact_filename")
    target = (DIAGRAM_EXPORTS_DIR / filename).resolve()
    try:
        target.relative_to(DIAGRAM_EXPORTS_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_artifact_path") from None
    if not target.exists():
        raise HTTPException(status_code=404, detail="artifact_not_found")
    media_map = {
        ".svg": "image/svg+xml",
        ".vsdx": "application/vnd.ms-visio.drawing",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }
    return FileResponse(
        path=str(target),
        media_type=media_map.get(target.suffix.lower(), "application/octet-stream"),
        filename=target.name,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )
