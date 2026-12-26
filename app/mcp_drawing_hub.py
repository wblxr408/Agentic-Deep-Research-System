"""Drawing MCP admission, pinned transport and live manifest checks (A2AB-01/07/11/15/16)."""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager, suppress
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.core.time import utc_now_naive
from app.db.json import dumps_json
from app.security.auth import API_TOKEN_SCHEMA_SQL
from app.security.egress import create_pinned_async_client, validate_egress_url

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGES_DIR = REPO_ROOT / "mcp_bridges"
DIAGRAM_EXPORTS_DIR = REPO_ROOT / "exports" / "diagrams"

MCP_DRAWING_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_mcp_servers (
    id UUID PRIMARY KEY,
    owner_id UUID NOT NULL REFERENCES auth_principals(id) ON DELETE CASCADE,
    slug VARCHAR(120) NOT NULL,
    name VARCHAR(160) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    category VARCHAR(40) NOT NULL DEFAULT 'drawing',
    transport VARCHAR(20) NOT NULL DEFAULT 'stdio',
    command TEXT NOT NULL DEFAULT '',
    args_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    endpoint_url TEXT NOT NULL DEFAULT '',
    allow_local_loopback BOOLEAN NOT NULL DEFAULT FALSE,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    trust_status TEXT NOT NULL DEFAULT 'unverified',
    tool_manifest_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    manifest_digest VARCHAR(128) NOT NULL DEFAULT '',
    last_probe_status VARCHAR(32) NOT NULL DEFAULT 'never',
    last_probe_at TIMESTAMP,
    last_error TEXT NOT NULL DEFAULT '',
    is_builtin BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (owner_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_user_mcp_servers_owner ON user_mcp_servers (owner_id, created_at DESC);
ALTER TABLE user_mcp_servers ADD COLUMN IF NOT EXISTS approved_tools_sha256 TEXT;
ALTER TABLE user_mcp_servers ADD COLUMN IF NOT EXISTS observed_tools_sha256 TEXT;
ALTER TABLE user_mcp_servers ADD COLUMN IF NOT EXISTS trust_status TEXT NOT NULL DEFAULT 'unverified';
ALTER TABLE user_mcp_servers ALTER COLUMN trust_status SET DEFAULT 'unverified';
ALTER TABLE user_mcp_servers ADD COLUMN IF NOT EXISTS approved_at TIMESTAMPTZ;
ALTER TABLE user_mcp_servers ADD COLUMN IF NOT EXISTS tools_json JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE user_mcp_servers ADD COLUMN IF NOT EXISTS revision BIGINT NOT NULL DEFAULT 0;
UPDATE user_mcp_servers SET trust_status='unverified'
 WHERE approved_tools_sha256 IS NULL AND trust_status IN ('verified','pending','drift');
CREATE TABLE IF NOT EXISTS mcp_drawing_artifacts (
    artifact_id TEXT PRIMARY KEY,
    owner_id UUID NOT NULL,
    server_id TEXT,
    filename TEXT NOT NULL,
    resolved_path TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size_bytes BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# Existing database bootstrap imports this name.
MCP_HUB_SCHEMA_SQL = MCP_DRAWING_SCHEMA_SQL + API_TOKEN_SCHEMA_SQL
MAX_RPC_BYTES = 2 * 1024 * 1024
_BUILTINS = (
    ("visio_local", "local-visio-mcp", str(BRIDGES_DIR / "visio_mcp_server.py")),
    ("ppt_local", "local-ppt-mcp", str(BRIDGES_DIR / "ppt_mcp_server.py")),
)
RESERVED_SLUGS = frozenset(name for profile in _BUILTINS for name in profile[:2])


class McpPolicyError(ValueError):
    """An unapproved operation, independent of bridge availability."""


class ManifestDrift(ValueError):
    pass


class McpRpcError(ValueError):
    def __init__(self, code: str, rpc_code: int | None = None):
        self.code = code
        self.rpc_code = rpc_code
        super().__init__(code)


def compute_manifest_digest(tools: list[dict[str, Any]]) -> str:
    canonical = sorted(tools, key=lambda item: item["name"])
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_stdio_spec(command: str, args: list[str], *, slug: str = "") -> tuple[str, list[str]]:
    # No deployment-defined commands are enabled. Even admins must use an exact preset.
    for profile, legacy_slug, script in _BUILTINS:
        if slug in RESERVED_SLUGS and slug not in (profile, legacy_slug):
            continue
        if command == sys.executable and args == [script]:
            return sys.executable, [script]
    raise McpPolicyError("unapproved_mcp_launch_profile")


def _egress_policy(url: str, allow_local_loopback: bool, is_admin: bool):
    host = urlsplit(url).hostname
    if host in {"localhost", "127.0.0.1", "::1"}:
        if not (allow_local_loopback and is_admin and os.getenv("ADRS_MCP_ALLOW_LOOPBACK", "").lower() == "true"):
            raise McpPolicyError("local_mcp_disabled")
        return {"require_https": False, "allow_local_hosts": frozenset({host})}
    return {"require_https": True, "allow_local_hosts": frozenset()}


def validate_http_endpoint(url: str, *, allow_local_loopback: bool = False, is_admin: bool = False) -> str:
    raw = url.strip()
    policy = _egress_policy(raw, allow_local_loopback, is_admin)
    validate_egress_url(raw, **policy)
    return raw


def detect_host_drawing_capabilities() -> dict[str, Any]:
    visio_com = False
    ppt_com = False
    pptx_pkg = False
    try:
        import pptx  # noqa: F401
        pptx_pkg = True
    except ImportError:
        pptx_pkg = False
    if sys.platform == "win32":
        try:
            import winreg

            for prog_id, key in (("Visio.Application", "visio"), ("PowerPoint.Application", "ppt")):
                try:
                    with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id):
                        if key == "visio":
                            visio_com = True
                        else:
                            ppt_com = True
                except OSError:
                    continue
        except Exception:
            pass
    return {
        "platform": sys.platform,
        "visio_com_available": visio_com,
        "powerpoint_com_available": ppt_com,
        "python_pptx_available": pptx_pkg,
        "python_executable": sys.executable,
    }


def builtin_mcp_presets() -> list[dict[str, Any]]:
    py = sys.executable
    return [
        {
            "slug": "local-visio-mcp",
            "profile": "visio_local",
            "name": "Microsoft Visio 本地绘图 MCP",
            "description": "驱动本机 Microsoft Visio（COM）绘制可编辑 .vsdx 架构图，未装 Visio 时输出 SVG。流程图仅支持 SVG。",
            "category": "drawing",
            "transport": "stdio",
            "command": py,
            "args": [str(BRIDGES_DIR / "visio_mcp_server.py")],
            "endpoint_url": "",
            "allow_local_loopback": False,
            "is_builtin": True,
        },
        {
            "slug": "local-ppt-mcp",
            "profile": "ppt_local",
            "name": "Microsoft PowerPoint 本地绘幻灯 MCP",
            "description": "生成可编辑的 16:9 PowerPoint (.pptx) 分层架构图、流程图与 KPI 基准对比仪表盘。",
            "category": "presentation",
            "transport": "stdio",
            "command": py,
            "args": [str(BRIDGES_DIR / "ppt_mcp_server.py")],
            "endpoint_url": "",
            "allow_local_loopback": False,
            "is_builtin": True,
        },
        {
            "slug": "local-visio-http",
            "name": "Visio 本地 HTTP 守护桥接",
            "description": "连接通过 `visio_mcp_server.py --http 127.0.0.1:8765` 启动的常驻 Visio 绘图服务。",
            "category": "drawing",
            "transport": "http_sse",
            "command": "",
            "args": [],
            "endpoint_url": "http://127.0.0.1:8765/mcp",
            "allow_local_loopback": False,
            "is_builtin": False,
        },
        {
            "slug": "local-ppt-http",
            "name": "PowerPoint 本地 HTTP 守护桥接",
            "description": "连接通过 `ppt_mcp_server.py --http 127.0.0.1:8766` 启动的常驻 PowerPoint 绘图服务。",
            "category": "presentation",
            "transport": "http_sse",
            "command": "",
            "args": [],
            "endpoint_url": "http://127.0.0.1:8766/mcp",
            "allow_local_loopback": False,
            "is_builtin": False,
        },
    ]


async def ensure_default_mcp_servers(conn: Any, owner_id: str) -> None:
    from app.security.auth import ensure_local_owner

    await ensure_local_owner(conn, owner_id)
    now = utc_now_naive()
    for preset in builtin_mcp_presets():
        if not preset["is_builtin"]:
            continue
        await conn.execute(
            """
            INSERT INTO user_mcp_servers (
                id, owner_id, slug, name, description, category, transport,
                command, args_json, endpoint_url, allow_local_loopback,
                enabled, trust_status, is_builtin, created_at, updated_at
            )
            VALUES ($1::uuid,$2::uuid,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,TRUE,'unverified',TRUE,$12,$12)
            ON CONFLICT (owner_id, slug) DO NOTHING
            """,
            str(uuid.uuid5(uuid.NAMESPACE_URL, f"adrs:mcp:{owner_id}:{preset['slug']}")),
            owner_id,
            preset["slug"],
            preset["name"],
            preset["description"],
            preset["category"],
            preset["transport"],
            preset["command"],
            dumps_json(preset["args"]),
            preset["endpoint_url"],
            preset["allow_local_loopback"],
            now,
        )


def _sanitized_child_env() -> dict[str, str]:
    try:
        from app.security.sandbox import build_sanitized_env

        env = build_sanitized_env("mcp")
    except Exception:
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE", "HOME", "PATHEXT"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _rpc_result(message: Any, expected_id: int) -> dict[str, Any]:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise McpRpcError("mcp_invalid_response")
    # bool is an int subclass and must not match request 1.
    if type(message.get("id")) is not int or message["id"] != expected_id:
        raise McpRpcError("mcp_response_id_mismatch")
    if "error" in message:
        error = message["error"]
        code = error.get("code") if isinstance(error, dict) else None
        raise McpRpcError("mcp_jsonrpc_error", code if type(code) is int else None)
    if not isinstance(message.get("result"), dict) or "method" in message:
        raise McpRpcError("mcp_invalid_result")
    return message["result"]


async def _discard(stream):
    while await stream.read(65536):
        pass


async def _reap(proc, stderr_task):
    try:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
    finally:
        stderr_task.cancel()
        await asyncio.gather(stderr_task, return_exceptions=True)
        # A paused StreamReader can otherwise keep Process.wait() blocked.
        await asyncio.gather(_discard(proc.stdout), _discard(proc.stderr), proc.wait())


@asynccontextmanager
async def _stdio_session(row):
    args = row.get("args_json", row.get("args"))
    if isinstance(args, str):
        args = json.loads(args)
    cmd, args = validate_stdio_spec(row.get("command"), args, slug=row.get("slug", ""))
    proc = await asyncio.create_subprocess_exec(
        cmd, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=MAX_RPC_BYTES, cwd=str(REPO_ROOT), env=_sanitized_child_env(),
    )
    overflow = False

    async def read_stderr():
        nonlocal overflow
        remaining = MAX_RPC_BYTES
        while chunk := await proc.stderr.read(65536):
            remaining -= len(chunk)
            if remaining < 0:
                overflow = True
                with suppress(ProcessLookupError):
                    proc.kill()
                return

    async def rpc(request):
        proc.stdin.write((json.dumps(request, ensure_ascii=False, allow_nan=False) + "\n").encode())
        await proc.stdin.drain()
        if "id" not in request:
            return
        try:
            line = await proc.stdout.readline()
        except ValueError as exc:
            raise McpRpcError("mcp_output_limit") from exc
        if overflow or len(line) > MAX_RPC_BYTES:
            raise McpRpcError("mcp_output_limit")
        if not line:
            raise McpRpcError("mcp_empty_response")
        return _rpc_result(json.loads(line.decode("utf-8")), request["id"])

    stderr_task = asyncio.create_task(read_stderr())
    try:
        yield rpc
    finally:
        cleanup = asyncio.create_task(_reap(proc, stderr_task))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise


async def _http_message(response):
    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type not in {"application/json", "text/event-stream"}:
        raise McpRpcError("mcp_unsupported_content_type")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise McpRpcError("mcp_unsupported_encoding")
    data = bytearray()
    total = 0
    lines = []
    async for chunk in response.aiter_raw():
        total += len(chunk)
        if total > MAX_RPC_BYTES:
            raise McpRpcError("mcp_output_limit")
        data.extend(chunk)
        if content_type == "text/event-stream":
            # Consume a complete SSE event without waiting for a long-lived stream to close.
            fields = data.split(b"\n")
            data = bytearray(fields.pop())
            for field in fields:
                line = field.rstrip(b"\r")
                if line.startswith(b"data:"):
                    lines.append(line[5:].lstrip(b" "))
                elif not line and lines:
                    return json.loads(b"\n".join(lines).decode("utf-8"))
    if content_type == "text/event-stream":
        raise McpRpcError("mcp_incomplete_sse_event")
    return json.loads(data.decode("utf-8"))


@asynccontextmanager
async def _http_session(row, is_admin):
    url = row["endpoint_url"]
    policy = _egress_policy(url, bool(row.get("allow_local_loopback")), is_admin)
    await asyncio.to_thread(validate_egress_url, url, **policy)
    headers = {"Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
    async with create_pinned_async_client(**policy, follow_redirects=False, timeout=15) as client:
        async def rpc(request):
            async with client.stream("POST", url, json=request, headers=headers) as response:
                response.raise_for_status()
                if "id" not in request:
                    return
                result = _rpc_result(await _http_message(response), request["id"])
                if request["method"] == "initialize":
                    if session := response.headers.get("mcp-session-id"):
                        headers["Mcp-Session-Id"] = session
                    if version := result.get("protocolVersion"):
                        headers["MCP-Protocol-Version"] = version
                return result
        yield rpc


def _session(row, is_admin):
    if row["transport"] == "stdio":
        return _stdio_session(row)
    if row["transport"] in {"http_sse", "http", "sse"}:
        return _http_session(row, is_admin)
    raise McpPolicyError("unsupported_mcp_transport")


async def _live_manifest(rpc, row):
    init = await rpc({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                   "clientInfo": {"name": "DeepIntel-ADRS", "version": "1.3.0"}},
    })
    await rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
    result = await rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools = result.get("tools")
    if not isinstance(tools, list) or result.get("nextCursor"):
        raise McpRpcError("mcp_invalid_or_incomplete_manifest")
    names = set()
    for tool in tools:
        if (not isinstance(tool, dict) or not isinstance(tool.get("name"), str)
                or not tool["name"].strip() or tool["name"] in names
                or not isinstance(tool.get("inputSchema"), dict)):
            raise McpRpcError("mcp_invalid_tool")
        names.add(tool["name"])
    digest = compute_manifest_digest(tools)
    approved = row.get("approved_tools_sha256")
    return {"ok": True, "server_info": init.get("serverInfo") or {}, "tools": tools,
            "manifest_digest": digest, "manifest_drift": bool(approved and approved != digest)}


async def probe_mcp_server(server_row: dict[str, Any], *, is_admin: bool = False) -> dict[str, Any]:
    async with asyncio.timeout(15), _session(server_row, is_admin) as rpc:
        return await _live_manifest(rpc, server_row)


def require_verified(row):
    approved = row.get("approved_tools_sha256")
    if row.get("trust_status") == "drifted" or (approved and approved != row.get("observed_tools_sha256")):
        raise ManifestDrift("mcp_manifest_drift")
    if not approved or row.get("trust_status") != "verified" or not row.get("enabled", True):
        raise McpPolicyError("mcp_approval_required")


async def call_mcp_server_tool(
    server_row: dict[str, Any], tool_name: str, arguments: dict[str, Any], *,
    is_admin: bool = False, before_dispatch=None,
) -> dict[str, Any]:
    require_verified(server_row)
    async with asyncio.timeout(25), _session(server_row, is_admin) as rpc:
        live = await _live_manifest(rpc, server_row)
        if before_dispatch:
            await before_dispatch(live)
        if live["manifest_drift"]:
            raise ManifestDrift("mcp_manifest_drift")
        if not any(t["name"] == tool_name for t in live["tools"]):
            raise McpPolicyError("tool_not_in_approved_manifest")
        result = await rpc({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        })

    if result.get("isError"):
        raise McpRpcError("mcp_tool_execution_error")
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and structured:
        return structured
    for item in result.get("content") or []:
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
            try:
                parsed = json.loads(item["text"])
            except json.JSONDecodeError:
                return {"text": item["text"]}
            if isinstance(parsed, dict) and parsed:
                return parsed
    raise McpRpcError("mcp_invalid_tool_result")
