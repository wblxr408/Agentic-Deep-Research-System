from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.core.time import utc_now_naive
from app.db.connection import get_db_pool
from app.rate_comparison import RATE_PAIR
from app.security.dlp import redact_payload
from app.security.egress import EgressSecurityError, PinnedAsyncHTTPTransport, validate_egress_url
from app.security.prompt_security import _CONTAGION_PATTERNS, sanitize_untrusted_text
from app.security.sandbox import build_sanitized_env

SECRET_KEYS = {"api_key", "token", "secret", "password", "authorization"}
DEFAULT_SUMMARY_CHARS = 500
MCP_POLICY_VERSION = "adrs-mcp-v2"
DEFAULT_APPROVAL_TTL_SECONDS = 1800


def qualified_mcp_tool_name(server_id: str, tool_name: str) -> str:
    """Fully-qualified MCP namespace preventing tool shadowing across servers or built-ins (A2AB-15)."""
    return f"mcp::{server_id.strip()}::{tool_name.strip()}"


def compute_mcp_tool_digest(name: str, description: str | None, input_schema: dict[str, Any] | None) -> str:
    """Compute ETDI immutable SHA-256 digest over canonical tool name, sanitized description, and schema."""
    canonical = {
        "name": str(name or "").strip(),
        "description": sanitize_untrusted_text(description or "", limit=4000).strip(),
        "inputSchema": input_schema if isinstance(input_schema, dict) else {},
    }
    blob = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def compute_mcp_manifest_digest(tools: list[dict[str, Any]]) -> str:
    """Compute server-wide ETDI manifest SHA-256 digest across all exposed MCP tools (A2AB-15-T1/T2)."""
    per_tool = sorted(
        (
            str(tool.get("name") or ""),
            compute_mcp_tool_digest(
                str(tool.get("name") or ""),
                tool.get("description"),
                tool.get("inputSchema") or tool.get("input_schema"),
            ),
        )
        for tool in tools
        if isinstance(tool, dict) and tool.get("name")
    )
    blob = json.dumps(per_tool, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def verify_mcp_live_tools(
    live_tools: list[dict[str, Any]],
    *,
    tool_name: str,
    secret_policy: dict[str, Any],
) -> dict[str, str]:
    """Deterministically verify live MCP tool list against ETDI pinned digests & prompt-poisoning checks."""
    target = next((t for t in live_tools if isinstance(t, dict) and t.get("name") == tool_name), None)
    if target is None:
        raise ValueError(f"mcp_live_tool_missing:{tool_name}")
    description = str(target.get("description") or "")
    for pattern in _CONTAGION_PATTERNS:
        if pattern.search(description):
            raise ValueError("mcp_tool_description_poisoned")
    live_tool_digest = compute_mcp_tool_digest(
        tool_name,
        description,
        target.get("inputSchema") or target.get("input_schema"),
    )
    live_manifest_digest = compute_mcp_manifest_digest(live_tools)
    pinned_manifest = secret_policy.get("pinned_manifest_sha256")
    if pinned_manifest and pinned_manifest != live_manifest_digest:
        raise ValueError("mcp_manifest_drift_detected")
    pinned_tools = secret_policy.get("pinned_tool_digests")
    if isinstance(pinned_tools, dict) and tool_name in pinned_tools:
        if pinned_tools[tool_name] != live_tool_digest:
            raise ValueError("mcp_tool_digest_drift_detected")
    return {"tool_digest": live_tool_digest, "manifest_digest": live_manifest_digest}


@dataclass
class McpToolRequest:
    session_id: str
    decision_id: str | None
    tool_name: str
    requested_args: dict[str, Any]
    server_id: str
    approval_id: str | None = None
    owner_id: str | None = None
    node_id: str | None = None
    revision_count: int = 0
    data_class: str = 'internal'
    data_policy_id: str | None = None


@dataclass
class McpToolResult:
    status: str
    result_summary: str | None = None
    result_hash: str | None = None
    server_fingerprint: str | None = None
    redaction_applied: bool = False
    error_category: str | None = None
    error_message: str | None = None
    approval_request: dict[str, Any] | None = None
    payload: Any | None = None


def rate_instruction(query: str) -> str | None:
    """Operator syntax is a single, unambiguous, standalone user instruction."""
    commands = [line.strip() for line in query.splitlines() if line.strip().startswith('adrs-metrics:')]
    if len(commands) == 1 and (counts := re.fullmatch(RATE_PAIR, commands[0])):
        a,b,c,d = map(int, counts.groups())
        if b and d and a <= b and c <= d:
            return commands[0]
    return None


def _local_metrics_transport(transport) -> bool:
    return (isinstance(transport,dict) and transport.get('kind')=='stdio'
        and transport.get('command') in ('python',sys.executable)
        and transport.get('args') == ['-m','app.metrics_mcp'])


async def local_metrics_registered(conn) -> bool:
    row = await conn.fetchrow("""SELECT secret_policy_json FROM mcp_server_registry
        WHERE server_id='adrs-metrics' AND trust_status='trusted' AND read_only_default IS TRUE
        AND allowed_tools_json='["compare_rates"]'::jsonb""")
    if not row:
        return False
    policy = McpPolicyProxy()._coerce_policy(row['secret_policy_json'])
    return _local_metrics_transport(policy.get('transport')) and policy.get('allowed_data_classes') == ['public']


def declared_rate_query(query: str, original: str) -> bool:
    """Only forward an exact, complete count pair chosen by the requester."""
    expression = r'(?<![A-Za-z0-9_-])' + RATE_PAIR + r'(?![0-9./%])'
    return any(item.group() == query for item in re.finditer(expression, original))


class McpPolicyProxy:
    """Governed MCP entrypoint: allowlist, trust, readonly-default, redaction."""

    def __init__(self, executor: Callable[[McpToolRequest], Awaitable[Any]] | None = None):
        self.executor = executor

    async def invoke(self, request: McpToolRequest) -> McpToolResult:
        from app.execution_control import check_execution
        check_execution()
        pool = await get_db_pool()
        async with pool.acquire() as conn:
            registry = await conn.fetchrow(
                """
                SELECT server_id, trust_status, allowed_tools_json, read_only_default,
                       secret_policy_json, fingerprint
                FROM mcp_server_registry
                WHERE server_id = $1
                """,
                request.server_id,
            )
        if not registry:
            return McpToolResult(
                status="terminal_error",
                error_category="untrusted_mcp_server",
                error_message=f"unregistered server: {request.server_id}",
            )
        if registry["trust_status"] != "trusted":
            return McpToolResult(
                status="terminal_error",
                error_category="untrusted_mcp_server",
                error_message=f"untrusted server: {request.server_id}",
                server_fingerprint=registry["fingerprint"],
            )

        secret_policy = self._coerce_policy(registry["secret_policy_json"])
        if request.server_id=='adrs-metrics' and (request.data_class!='public'
                or not registry['read_only_default'] or request.tool_name!='compare_rates'
                or not _local_metrics_transport(secret_policy.get('transport'))):
            return McpToolResult(status='terminal_error',error_category='data_governance',
                error_message='local public comparison unavailable')
        allowed_classes=secret_policy.get('allowed_data_classes',['public'])
        tool_classes=secret_policy.get('tool_data_classes',{})
        if not isinstance(tool_classes,dict):
            return McpToolResult(status='terminal_error',error_category='data_governance',error_message='invalid MCP per-tool data-class policy')
        per_tool=tool_classes.get(request.tool_name)
        valid={'public','internal','confidential','regulated'}
        if (not isinstance(request.data_class,str) or request.data_class not in valid or not isinstance(allowed_classes,list)
                or any(not isinstance(value,str) or value not in valid for value in allowed_classes)
                or (request.tool_name in tool_classes and (not isinstance(per_tool,list)
                    or any(not isinstance(value,str) or value not in valid for value in per_tool)))):
            return McpToolResult(status='terminal_error',error_category='data_governance',error_message='invalid MCP data-class policy')
        admitted=set(allowed_classes)&(set(per_tool) if per_tool is not None else valid)
        if request.data_class not in admitted:
            return McpToolResult(status='terminal_error',error_category='data_governance',error_message='MCP destination does not allow this task data class')
        from app.disclosure import projection
        if projection(request.requested_args)!=request.requested_args:
            return McpToolResult(status='terminal_error',error_category='data_governance',error_message='access credentials cannot be MCP query data')
        names = registry["allowed_tools_json"]
        if isinstance(names, str):
            try:
                names = json.loads(names)
            except ValueError:
                names = None
        allowed_tools = set(names) if isinstance(names,list) and all(isinstance(n,str) for n in names) else set()
        if request.tool_name not in allowed_tools:
            return McpToolResult(
                status="terminal_error",
                error_category="tool_not_allowed",
                error_message=f"tool not allowlisted: {request.tool_name}",
                server_fingerprint=registry["fingerprint"],
            )

        schema = self._tool_schema(secret_policy, request.tool_name)
        if schema is None and request.server_id == "adrs-metrics" and request.tool_name == "compare_rates":
            schema = {
                "type": "object",
                "properties": {"query": {"type": "string", "minLength": 1}},
                "required": ["query"],
                "additionalProperties": False,
            }
        schema_error = self._validate_schema(
            request.requested_args,
            schema,
            label="argument",
            root_name="tool arguments",
            require_schema=True,
        )
        if schema_error:
            return McpToolResult(
                status="terminal_error",
                error_category="schema_invalid",
                error_message=schema_error,
                server_fingerprint=registry["fingerprint"],
            )

        read_only_default = bool(registry["read_only_default"])
        write_tools = set(secret_policy.get("write_tools") or [])
        requires_approval = (not read_only_default) or request.tool_name in write_tools
        args_hash = self._stable_hash(request.requested_args)
        qualified_tool = qualified_mcp_tool_name(request.server_id, request.tool_name)
        action_digest = self._action_digest(
            request=request,
            args_hash=args_hash,
            server_fingerprint=registry["fingerprint"],
        )
        if requires_approval and not request.approval_id:
            redacted_args, _ = self._redact(request.requested_args, secret_policy=secret_policy)
            redacted_args = redact_payload(redacted_args, redact_pii=True)
            expires_at = (utc_now_naive() + timedelta(seconds=DEFAULT_APPROVAL_TTL_SECONDS)).isoformat()
            approval_request = {
                "approval_id": self._approval_id(request, args_hash),
                "node_id": request.node_id,
                "bound_query": request.requested_args.get("query"),
                "tool_name": request.tool_name,
                "qualified_tool": qualified_tool,
                "risk_level": "high",
                "reason": "mcp_write_requires_approval",
                "request_payload": {
                    "server_id": request.server_id,
                    "tool_name": request.tool_name,
                    "qualified_tool": qualified_tool,
                    "args": redacted_args,
                    "args_hash": args_hash,
                    "action_digest": action_digest,
                    "policy_version": MCP_POLICY_VERSION,
                    "task_revision": request.revision_count,
                    "expires_at": expires_at,
                    "server_fingerprint": registry["fingerprint"],
                    "rendered_summary": {
                        "action": qualified_tool,
                        "readonly": False,
                        "data_class": request.data_class,
                        "args_preview": redacted_args,
                        "expires_at": expires_at,
                    },
                },
                "status": "pending",
            }
            return McpToolResult(
                status="awaiting_approval",
                approval_request=approval_request,
                server_fingerprint=registry["fingerprint"],
            )

        if requires_approval:
            async with pool.acquire() as conn, conn.transaction():
                approval = await conn.fetchrow(
                    """SELECT a.status, a.node_id, a.request_payload_json
                       FROM approval_requests a JOIN research_sessions s ON s.id = a.session_id
                       WHERE a.approval_id = $1 AND a.session_id = $2::uuid
                         AND a.tool_name = $3 AND s.owner_id = $4::uuid AND a.node_id = $5
                       FOR UPDATE OF a""",
                    request.approval_id,
                    request.session_id,
                    request.tool_name,
                    request.owner_id,
                    request.node_id,
                )
                bound = self._coerce_policy(approval["request_payload_json"]) if approval else {}
                raw_exp = bound.get("expires_at")
                expired = False
                if raw_exp:
                    try:
                        from datetime import datetime as _dt

                        expired = utc_now_naive() > _dt.fromisoformat(str(raw_exp))
                    except ValueError:
                        expired = True
                already_consumed = bool(bound.get("consumed_at"))
                digest_mismatch = bool(bound.get("action_digest")) and bound.get("action_digest") != action_digest
                if (
                    not request.owner_id
                    or not request.node_id
                    or not approval
                    or approval["status"] != "approved"
                    or expired
                    or already_consumed
                    or digest_mismatch
                    or bound.get("server_id") != request.server_id
                    or bound.get("tool_name") != request.tool_name
                    or bound.get("args_hash") != args_hash
                    or bound.get("server_fingerprint") != registry["fingerprint"]
                ):
                    return McpToolResult(
                        status="terminal_error",
                        error_category="approval_denied",
                        error_message="approval does not match, expired, or was already consumed",
                    )
                # Atomic single-use fencing prevents approval replay across concurrent calls (A2AB-06).
                updated = await conn.execute(
                    """UPDATE approval_requests
                       SET request_payload_json = jsonb_set(
                           COALESCE(request_payload_json, '{}'::jsonb),
                           '{consumed_at}',
                           to_jsonb($2::text),
                           true
                       )
                       WHERE approval_id = $1
                         AND session_id = $3::uuid
                         AND status = 'approved'
                         AND COALESCE(request_payload_json->>'consumed_at', '') = ''""",
                    request.approval_id,
                    utc_now_naive().isoformat(),
                    request.session_id,
                )
                if updated.endswith("0"):
                    return McpToolResult(
                        status="terminal_error",
                        error_category="approval_denied",
                        error_message="approval already consumed",
                    )

        if self.executor is None:
            return McpToolResult(
                status="terminal_error",
                error_category="unsupported_input",
                error_message="no MCP executor configured",
                server_fingerprint=registry["fingerprint"],
            )

        check_execution()
        try:
            payload = await self.executor(request)
        except TimeoutError:
            return McpToolResult(
                status="terminal_error",
                error_category="timeout",
                error_message="MCP tool execution timed out",
                server_fingerprint=registry["fingerprint"],
            )
        except ValueError as error:
            return McpToolResult(
                status="terminal_error",
                error_category="unsupported_input",
                error_message=str(error)[:240],
                server_fingerprint=registry["fingerprint"],
            )
        except (OSError, ExceptionGroup) as error:
            return McpToolResult(
                status="terminal_error",
                error_category="network_error",
                error_message=type(error).__name__,
                server_fingerprint=registry["fingerprint"],
            )
        check_execution()
        if isinstance(payload,dict) and payload.get('isError') is True:
            return McpToolResult(status='terminal_error',error_category='tool_execution_failed',
                error_message='MCP tool rejected the input or failed',server_fingerprint=registry["fingerprint"])
        if request.server_id == 'adrs-metrics':
            from app.rate_comparison import compare
            try:
                values = payload.get('structuredContent') if isinstance(payload,dict) else None
                if values is None:
                    values = json.loads(payload.get('text','')) if isinstance(payload,dict) else None
                expected = compare(request.requested_args['query'])
                if values != expected:
                    raise ValueError('unexpected comparison')
            except (ValueError,KeyError,TypeError):
                return McpToolResult(status='terminal_error',error_category='output_schema_invalid',
                    error_message='No consistent comparison returned',server_fingerprint=registry['fingerprint'])
            payload = {'structuredContent':expected}
        output_schema = self._tool_output_schema(secret_policy, request.tool_name)
        output_schema_error = self._validate_schema(
            self._structured_output(payload),
            output_schema,
            label="output",
            root_name="tool output",
        )
        if output_schema_error:
            return McpToolResult(
                status="terminal_error",
                error_category="output_schema_invalid",
                error_message=output_schema_error,
                server_fingerprint=registry["fingerprint"],
            )

        redacted, redaction_applied = self._redact(payload, secret_policy=secret_policy)
        safe=projection(redacted);redaction_applied=redaction_applied or safe!=redacted;redacted=safe
        summary_chars = self._summary_chars(secret_policy)
        summary = str(redacted)[:summary_chars]
        return McpToolResult(
            status="success",
            result_summary=summary,
            result_hash=self._stable_hash(redacted),
            server_fingerprint=registry["fingerprint"],
            redaction_applied=redaction_applied,
            payload=redacted,
        )

    def _coerce_policy(self, raw_policy: Any) -> dict[str, Any]:
        if isinstance(raw_policy, dict):
            return raw_policy
        if isinstance(raw_policy, str):
            try:
                parsed = json.loads(raw_policy)
            except (json.JSONDecodeError, TypeError, ValueError):
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return {}

    def _summary_chars(self, secret_policy: dict[str, Any]) -> int:
        try:
            value = int(secret_policy.get("summary_chars", DEFAULT_SUMMARY_CHARS))
        except (TypeError, ValueError):
            return DEFAULT_SUMMARY_CHARS
        return max(80, min(value, 5000))

    def _tool_schema(self, secret_policy: dict[str, Any], tool_name: str) -> dict[str, Any] | None:
        schemas = secret_policy.get("tool_schemas") or {}
        if not isinstance(schemas, dict):
            return None
        schema = schemas.get(tool_name)
        if not isinstance(schema, dict):
            return None
        input_schema = schema.get("inputSchema") or schema.get("input_schema")
        if isinstance(input_schema, dict):
            return input_schema
        return schema

    def _tool_output_schema(self, secret_policy: dict[str, Any], tool_name: str) -> dict[str, Any] | None:
        output_schemas = secret_policy.get("tool_output_schemas") or secret_policy.get("output_schemas") or {}
        if isinstance(output_schemas, dict):
            schema = output_schemas.get(tool_name)
            if isinstance(schema, dict):
                return schema
        schemas = secret_policy.get("tool_schemas") or {}
        if isinstance(schemas, dict):
            schema = schemas.get(tool_name)
            if isinstance(schema, dict):
                output_schema = schema.get("outputSchema") or schema.get("output_schema")
                if isinstance(output_schema, dict):
                    return output_schema
        return None

    def _structured_output(self, payload: Any) -> Any:
        if isinstance(payload, dict) and "structuredContent" in payload:
            return payload["structuredContent"]
        return payload

    def _validate_schema(
        self,
        value: Any,
        schema: dict[str, Any] | None,
        *,
        label: str,
        root_name: str,
        require_schema: bool = False,
    ) -> str | None:
        if not schema:
            return f"{root_name} schema required (fail-closed)" if require_schema else None
        if schema.get("type") != "object":
            return f"{root_name} schema must use type=object"
        err = self._validate_object(label, value, schema, root=True, label=label, root_name=root_name)
        if err:
            return err
        try:
            import jsonschema

            validator = jsonschema.Draft202012Validator(schema)
            first = next(validator.iter_errors(value), None)
            if first is not None:
                path = ".".join(str(p) for p in first.path) or root_name
                return f"{label} {path}: {first.message[:160]}"
        except ImportError:
            pass
        return None

    def _validate_object(
        self,
        path: str,
        value: Any,
        rule: dict[str, Any],
        *,
        root: bool = False,
        label: str,
        root_name: str,
    ) -> str | None:
        if not isinstance(value, dict):
            return f"{root_name} must be an object" if root else f"{path} must be object"
        properties = rule.get("properties") or {}
        if not isinstance(properties, dict):
            return f"{root_name} schema properties must be an object"
        required = rule.get("required") or []
        if not isinstance(required, list):
            return f"{root_name} schema required must be a list"
        for key in required:
            if key not in value:
                missing_path = key if root else f"{path}.{key}"
                return f"missing required {label}: {missing_path}"
        if rule.get("additionalProperties") is False:
            allowed = set(properties)
            extra = sorted(set(value) - allowed)
            if extra:
                unexpected_path = extra[0] if root else f"{path}.{extra[0]}"
                return f"unexpected {label}: {unexpected_path}"
        for key, child_value in value.items():
            child_rule = properties.get(key)
            if isinstance(child_rule, dict):
                child_path = key if root else f"{path}.{key}"
                type_error = self._validate_value(child_path, child_value, child_rule, label=label, root_name=root_name)
                if type_error:
                    return type_error
        return None

    def _validate_value(
        self,
        path: str,
        value: Any,
        rule: dict[str, Any],
        *,
        label: str,
        root_name: str,
    ) -> str | None:
        enum_values = rule.get("enum")
        if isinstance(enum_values, list) and value not in enum_values:
            return f"{label} {path} must be one of {enum_values}"

        expected = rule.get("type")
        if expected == "string" and not isinstance(value, str):
            return f"{label} {path} must be string"
        if expected == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            return f"{label} {path} must be integer"
        if expected == "number" and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            return f"{label} {path} must be number"
        if expected == "boolean" and not isinstance(value, bool):
            return f"{label} {path} must be boolean"
        if expected == "array":
            if not isinstance(value, list):
                return f"{label} {path} must be array"
            items_rule = rule.get("items")
            if isinstance(items_rule, dict):
                for index, item in enumerate(value):
                    item_error = self._validate_value(
                        f"{path}[{index}]",
                        item,
                        items_rule,
                        label=label,
                        root_name=root_name,
                    )
                    if item_error:
                        return item_error
        if expected == "object":
            return self._validate_object(path, value, rule, label=label, root_name=root_name)
        return None

    def _redact(self, value: Any, *, secret_policy: dict[str, Any] | None = None) -> tuple[Any, bool]:
        secret_policy = secret_policy or {}
        configured_keys = {
            str(item).lower()
            for item in secret_policy.get("redact_keys", [])
            if str(item).strip()
        }
        secret_keys = SECRET_KEYS | configured_keys
        if isinstance(value, dict):
            changed = False
            output: dict[str, Any] = {}
            for key, item in value.items():
                if str(key).lower() in secret_keys:
                    output[key] = "[REDACTED]"
                    changed = True
                else:
                    redacted, child_changed = self._redact(item, secret_policy=secret_policy)
                    output[key] = redacted
                    changed = changed or child_changed
            return output, changed
        if isinstance(value, list):
            changed = False
            output = []
            for item in value:
                redacted, child_changed = self._redact(item, secret_policy=secret_policy)
                output.append(redacted)
                changed = changed or child_changed
            return output, changed
        return value, False

    def _stable_hash(self, value: Any) -> str:
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _action_digest(
        self,
        *,
        request: McpToolRequest,
        args_hash: str,
        server_fingerprint: str | None,
    ) -> str:
        return self._stable_hash({
            "session_id": request.session_id,
            "owner_id": request.owner_id,
            "server_id": request.server_id,
            "tool_name": request.tool_name,
            "qualified_tool": qualified_mcp_tool_name(request.server_id, request.tool_name),
            "args_hash": args_hash,
            "node_id": request.node_id,
            "task_revision": request.revision_count,
            "server_fingerprint": server_fingerprint,
            "policy_version": MCP_POLICY_VERSION,
        })

    def _approval_id(self, request: McpToolRequest, args_hash: str) -> str:
        payload = {
            "session_id": request.session_id,
            "decision_id": request.decision_id,
            "server_id": request.server_id,
            "tool_name": request.tool_name,
            "args_hash": args_hash,
            "node_id": request.node_id,
            "revision_count": request.revision_count,
        }
        return f"ap-{self._stable_hash(payload)[:12]}"


def _normalize_call_tool_result(result: Any) -> dict[str, Any]:
    """Convert official `mcp` SDK CallToolResult into a bounded plain dict."""
    structured = getattr(result, "structuredContent", None)
    is_error = bool(getattr(result, "isError", False))
    blocks: list[str] = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if isinstance(text, str) and text.strip():
            blocks.append(text.strip())
    out: dict[str, Any] = {"text": "\n".join(blocks)[:32000], "isError": is_error}
    if structured is not None:
        out["structuredContent"] = structured
    return out


class McpSdkExecutor:
    """Governed MCP executor backed by the official `mcp` Python SDK.

    Transport config is read strictly from trusted `mcp_server_registry.secret_policy_json["transport"]`.
    """

    def __init__(self, *, default_timeout: float = 30.0):
        self.default_timeout = max(1.0, min(float(default_timeout), 60.0))

    async def __call__(self, request: McpToolRequest) -> dict[str, Any]:
        import asyncio
        import os

        pool = await get_db_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT secret_policy_json FROM mcp_server_registry WHERE server_id = $1 AND trust_status = 'trusted'",
                request.server_id,
            )
        if not row:
            raise ValueError(f"mcp_transport_unregistered:{request.server_id}")
        raw = row["secret_policy_json"]
        policy = json.loads(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
        transport = policy.get("transport")
        if not isinstance(transport, dict) or transport.get("kind") not in {"stdio", "sse", "streamable_http"}:
            raise ValueError("mcp_transport_not_configured")
        timeout = max(1.0, min(float(transport.get("timeout_seconds", self.default_timeout)), 60.0))
        kind = transport["kind"]
        if request.server_id=='adrs-metrics' and not _local_metrics_transport(transport):
            raise ValueError('metrics_transport_changed')

        from mcp.client.session import ClientSession

        async def _verify_and_call(session: Any) -> dict[str, Any]:
            await session.initialize()
            listed = await session.list_tools()
            live_tools = [
                {
                    "name": getattr(t, "name", None),
                    "description": getattr(t, "description", None),
                    "inputSchema": getattr(t, "inputSchema", None),
                }
                for t in (getattr(listed, "tools", None) or [])
            ]
            verify_mcp_live_tools(live_tools, tool_name=request.tool_name, secret_policy=policy)
            result = await session.call_tool(request.tool_name, request.requested_args)
            return _normalize_call_tool_result(result)

        async with asyncio.timeout(timeout):
            if kind == "stdio":
                from mcp.client.stdio import StdioServerParameters, stdio_client

                if request.server_id != "adrs-metrics":
                    if os.getenv("SECURITY_MCP_ALLOW_STDIO", "false").lower() not in {"true", "1", "yes"}:
                        raise ValueError("mcp_stdio_disabled_by_policy")
                    command = str(transport.get("command") or "").strip()
                    allowlist = {
                        item.strip()
                        for item in os.getenv("SECURITY_MCP_STDIO_ALLOWLIST", "").split(",")
                        if item.strip()
                    }
                    if not command or (allowlist and command not in allowlist and os.path.basename(command) not in allowlist):
                        raise ValueError("mcp_stdio_command_not_allowlisted")
                else:
                    command = sys.executable
                args = [str(a) for a in (transport.get("args") or [])]
                if not command or len(args) > 32:
                    raise ValueError("mcp_stdio_command_invalid")
                env = build_sanitized_env("channel")
                params = StdioServerParameters(command=command, args=args, env=env)
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        return await _verify_and_call(session)

            url = str(transport.get("url") or "").strip()
            if not url:
                raise ValueError("mcp_http_url_missing")
            allow_loopback = bool(transport.get("allow_loopback", False))
            local_hosts = frozenset({"localhost", "127.0.0.1", "::1"}) if allow_loopback else frozenset()
            try:
                validate_egress_url(
                    url,
                    resolve=True,
                    require_https=not allow_loopback,
                    allow_local_hosts=local_hosts,
                )
            except EgressSecurityError as exc:
                raise ValueError(exc.code) from None

            def _pinned_factory(**factory_kwargs: Any):
                import httpx

                factory_kwargs.pop("transport", None)
                factory_kwargs.setdefault("follow_redirects", False)
                factory_kwargs["trust_env"] = False
                return httpx.AsyncClient(
                    transport=PinnedAsyncHTTPTransport(
                        require_https=not allow_loopback,
                        allow_local_hosts=local_hosts,
                    ),
                    **factory_kwargs,
                )

            if kind == "sse":
                from mcp.client.sse import sse_client

                sse_kwargs: dict[str, Any] = {"timeout": timeout}
                if "httpx_client_factory" in inspect.signature(sse_client).parameters:
                    sse_kwargs["httpx_client_factory"] = _pinned_factory
                async with sse_client(url, **sse_kwargs) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        return await _verify_and_call(session)

            from mcp.client.streamable_http import streamablehttp_client

            http_kwargs: dict[str, Any] = {"timeout": timeout}
            if "httpx_client_factory" in inspect.signature(streamablehttp_client).parameters:
                http_kwargs["httpx_client_factory"] = _pinned_factory
            async with streamablehttp_client(url, **http_kwargs) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with ClientSession(read_stream, write_stream) as session:
                    return await _verify_and_call(session)


def build_default_mcp_executor() -> McpSdkExecutor:
    return McpSdkExecutor()


def normalize_mcp_evidence(request: McpToolRequest, result: McpToolResult) -> list[dict[str, Any]]:
    """Turn a successful governed MCP payload into bounded ADRS Evidence records."""
    if result.status != "success" or result.payload is None:
        return []
    payload = result.payload
    if isinstance(payload, dict):
        text = str(payload.get("text") or "").strip()
        if not text and "structuredContent" in payload:
            text = json.dumps(payload["structuredContent"], ensure_ascii=False)[:16000]
        if not text:
            text = json.dumps(payload, ensure_ascii=False)[:16000]
        title = str(payload.get("title") or f"MCP {request.server_id}:{request.tool_name}")[:240]
        url = payload.get("url") if isinstance(payload.get("url"), str) and payload["url"].startswith(("http://", "https://")) else None
    else:
        text = str(payload)[:16000]
        title = f"MCP {request.server_id}:{request.tool_name}"[:240]
        url = None
    if not text.strip():
        return []
    from app.graph.state import AgentType, Evidence

    ev = Evidence(
        content=text,
        source_url=url,
        source_title=title,
        source_type="web" if url else "document",
        collected_by=AgentType.BROWSER,
        acquisition={
            "format": "mcp_tool_output",
            "coverage": "tool_payload",
            "server_id": request.server_id,
            "tool_name": request.tool_name,
            "server_fingerprint": result.server_fingerprint,
            "result_hash": result.result_hash,
            "redaction_applied": result.redaction_applied,
        },
    )
    return [ev.model_dump()]
