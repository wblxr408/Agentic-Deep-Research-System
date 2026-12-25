"""Governed Local & Custom MCP Drawing Hub (Visio / PowerPoint / User Custom MCPs).

Security alignment (A2ABreak v2.0):
- A2AB-01/15: ETDI SHA-256 tool manifest pinning & drift detection across probes.
- A2AB-05/06: Strict command validation (no shell metacharacters, shell=False, sanitized env).
- A2AB-08: Explicit opt-in required for local loopback HTTP MCPs; blocks cloud metadata IPs.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.time import utc_now_naive
from app.db.json import dumps_json

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGES_DIR = REPO_ROOT / "mcp_bridges"
DIAGRAM_EXPORTS_DIR = REPO_ROOT / "exports" / "diagrams"

MCP_HUB_SCHEMA_SQL = """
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
    trust_status VARCHAR(24) NOT NULL DEFAULT 'pending',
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
"""

_SHELL_META_RE = re.compile(r"[;&|<>`$\r\n]")
_ALLOWED_STDIO_BINARIES = {
    "python",
    "python3",
    "python.exe",
    "node",
    "node.exe",
    "npx",
    "npx.cmd",
    "uv",
    "uv.exe",
    "uvx",
    "uvx.exe",
    "deno",
    "deno.exe",
}


def compute_manifest_digest(tools: list[dict[str, Any]]) -> str:
    canonical = sorted(
        (
            {
                "name": str(item.get("name") or ""),
                "description": str(item.get("description") or ""),
                "inputSchema": item.get("inputSchema") or {},
            }
            for item in tools
            if isinstance(item, dict)
        ),
        key=lambda x: x["name"],
    )
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_stdio_spec(command: str, args: list[str]) -> tuple[str, list[str]]:
    cmd = str(command or "").strip()
    if not cmd or _SHELL_META_RE.search(cmd):
        raise ValueError("invalid_mcp_command")
    base = Path(cmd).name.lower()
    if base not in _ALLOWED_STDIO_BINARIES:
        raise ValueError(f"unsupported_stdio_executable:{base}")
    clean_args: list[str] = []
    for raw in args:
        arg = str(raw)
        if _SHELL_META_RE.search(arg) or len(arg) > 512:
            raise ValueError("invalid_mcp_arg")
        clean_args.append(arg)
    return cmd, clean_args


def validate_http_endpoint(url: str, *, allow_local_loopback: bool) -> str:
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("invalid_mcp_endpoint_url")
    host = parsed.hostname.lower()
    is_loopback = host in {"localhost", "127.0.0.1", "::1"}
    if is_loopback:
        if not allow_local_loopback:
            raise ValueError("local_loopback_requires_opt_in")
        return raw
    if parsed.scheme != "https":
        raise ValueError("remote_mcp_requires_https")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError("mcp_private_ip_blocked")
    except ValueError as exc:
        if str(exc) == "mcp_private_ip_blocked":
            raise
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
            "name": "Microsoft Visio 本地绘图 MCP",
            "description": "驱动本机 Microsoft Visio（COM）绘制可编辑 .vsdx 架构图与流程图；未装 Visio 时自动输出出版级矢量 SVG。",
            "category": "drawing",
            "transport": "stdio",
            "command": py,
            "args": [str(BRIDGES_DIR / "visio_mcp_server.py")],
            "endpoint_url": "",
            "allow_local_loopback": True,
            "is_builtin": True,
        },
        {
            "slug": "local-ppt-mcp",
            "name": "Microsoft PowerPoint 本地绘幻灯 MCP",
            "description": "生成 100% 可编辑的 16:9 PowerPoint (.pptx) 分层架构图、KPI 基准对比仪表盘与研究演示页。",
            "category": "presentation",
            "transport": "stdio",
            "command": py,
            "args": [str(BRIDGES_DIR / "ppt_mcp_server.py")],
            "endpoint_url": "",
            "allow_local_loopback": True,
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
            "allow_local_loopback": True,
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
            "allow_local_loopback": True,
            "is_builtin": False,
        },
    ]


async def ensure_default_mcp_servers(conn: Any, owner_id: str) -> None:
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
            VALUES ($1::uuid,$2::uuid,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,TRUE,'verified',TRUE,$12,$12)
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
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


async def _stdio_rpc_exchange(
    command: str,
    args: list[str],
    requests: list[dict[str, Any]],
    *,
    timeout_s: float = 15.0,
) -> list[dict[str, Any]]:
    cmd, clean_args = validate_stdio_spec(command, args)
    proc = await asyncio.create_subprocess_exec(
        cmd,
        *clean_args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(REPO_ROOT),
        env=_sanitized_child_env(),
    )
    payload = ("\n".join(json.dumps(req, ensure_ascii=False) for req in requests) + "\n").encode("utf-8")
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        raise TimeoutError("mcp_stdio_timeout") from None
    lines = [line.strip() for line in stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
    responses: list[dict[str, Any]] = []
    for line in lines:
        try:
            responses.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not responses:
        err_msg = stderr.decode("utf-8", errors="replace").strip()[:240]
        raise ValueError(f"mcp_empty_response:{err_msg or proc.returncode}")
    return responses


async def _http_rpc_call(
    endpoint_url: str,
    request_body: dict[str, Any],
    *,
    allow_local_loopback: bool,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    url = validate_http_endpoint(endpoint_url, allow_local_loopback=allow_local_loopback)
    async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False) as client:
        resp = await client.post(url, json=request_body, headers={"Content-Type": "application/json"})
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("mcp_http_invalid_json")
        return data


async def probe_mcp_server(server_row: dict[str, Any]) -> dict[str, Any]:
    transport = str(server_row.get("transport") or "stdio")
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "clientInfo": {"name": "DeepIntel-ADRS", "version": "1.3.0"},
            "capabilities": {},
        },
    }
    list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    if transport == "stdio":
        args = server_row.get("args_json")
        if isinstance(args, str):
            args = json.loads(args)
        responses = await _stdio_rpc_exchange(
            str(server_row.get("command") or ""),
            list(args or []),
            [init_req, list_req],
        )
        list_resp = next((r for r in responses if r.get("id") == 2), responses[-1])
        init_resp = next((r for r in responses if r.get("id") == 1), {})
    else:
        allow_lb = bool(server_row.get("allow_local_loopback"))
        url = str(server_row.get("endpoint_url") or "")
        init_resp = await _http_rpc_call(url, init_req, allow_local_loopback=allow_lb)
        list_resp = await _http_rpc_call(url, list_req, allow_local_loopback=allow_lb)

    tools = list(((list_resp.get("result") or {}).get("tools")) or [])
    digest = compute_manifest_digest(tools)
    prev_digest = str(server_row.get("manifest_digest") or "")
    drift = bool(prev_digest and prev_digest != digest)
    return {
        "ok": True,
        "server_info": (init_resp.get("result") or {}).get("serverInfo") or {},
        "tools": tools,
        "manifest_digest": digest,
        "manifest_drift": drift,
    }


async def call_mcp_server_tool(
    server_row: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    transport = str(server_row.get("transport") or "stdio")
    init_req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    call_req = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    if transport == "stdio":
        args = server_row.get("args_json")
        if isinstance(args, str):
            args = json.loads(args)
        responses = await _stdio_rpc_exchange(
            str(server_row.get("command") or ""),
            list(args or []),
            [init_req, call_req],
            timeout_s=25.0,
        )
        call_resp = next((r for r in responses if r.get("id") == 2), responses[-1])
    else:
        allow_lb = bool(server_row.get("allow_local_loopback"))
        url = str(server_row.get("endpoint_url") or "")
        call_resp = await _http_rpc_call(url, call_req, allow_local_loopback=allow_lb, timeout_s=25.0)

    result = call_resp.get("result") or {}
    if result.get("isError"):
        msg = ""
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("text"):
                msg += str(item["text"])
        raise ValueError(msg or "mcp_tool_execution_error")
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("text"):
            try:
                parsed = json.loads(str(item["text"]))
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {"text": str(item["text"])}
    return {"raw": result}
