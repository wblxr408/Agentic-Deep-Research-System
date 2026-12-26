"""Unified control-plane signals and domain error taxonomy for ADRS workflows.

Control-plane signals subclass BaseException (never RuntimeError) so generic tool
or agent `except (OSError, RuntimeError, ...)` blocks cannot accidentally swallow
user cancellation, authorization revocation, superseding, kill-switch triggers,
or hard budget exhaustion.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from enum import Enum
from typing import Any


class ErrorClass(str, Enum):
    CONTROL_ABORT = "control_abort"
    BUDGET_STOP = "budget_stop"
    TRANSIENT_RETRYABLE = "transient_retryable"
    OUTPUT_REPAIRABLE = "output_repairable"
    TERMINAL_POLICY = "terminal_policy"


class ExecutionControlSignal(BaseException):
    """Non-swallowable control-plane signal interrupting workflow execution."""

    def __init__(
        self,
        reason: str = "execution_stopped",
        *,
        category: str | None = None,
        resumable: bool = False,
        details: dict[str, Any] | None = None,
    ):
        self.reason = str(reason or "execution_stopped")
        self.category = str(category or self.reason)
        self.resumable = bool(resumable)
        self.details = dict(details or {})
        super().__init__(self.reason)


class ExecutionCanceled(ExecutionControlSignal):
    """Owner explicitly canceled the running research execution."""

    def __init__(self, reason: str = "execution_canceled", **kwargs: Any):
        super().__init__(reason, category=kwargs.pop("category", "execution_canceled"), resumable=False, **kwargs)


class ExecutionSuperseded(ExecutionControlSignal):
    """A newer execution_id superseded this execution segment."""

    def __init__(self, reason: str = "execution_superseded", **kwargs: Any):
        super().__init__(reason, category=kwargs.pop("category", "execution_superseded"), resumable=False, **kwargs)


class ExecutionAuthRevoked(ExecutionControlSignal):
    """Owner credentials/principal became inactive or authorization check failed."""

    def __init__(self, reason: str = "execution_authorization_revoked", **kwargs: Any):
        super().__init__(reason, category=kwargs.pop("category", reason), resumable=False, **kwargs)


class KillSwitchTriggeredError(ExecutionControlSignal):
    """Global or tenant kill switch halted active execution immediately (A2AB-10)."""

    def __init__(self, reason: str = "kill_switch_triggered", **kwargs: Any):
        super().__init__(reason, category=kwargs.pop("category", "kill_switch_triggered"), resumable=False, **kwargs)


class ExecutionBudgetExceeded(ExecutionControlSignal):
    """Root token, cost, tool-call, wall-clock, or stage reservation boundary hit."""

    def __init__(self, reason: str = "token_budget_exhausted", **kwargs: Any):
        super().__init__(
            reason,
            category=kwargs.pop("category", reason),
            resumable=kwargs.pop("resumable", True),
            **kwargs,
        )


def signal_for_stop_reason(reason: str) -> ExecutionControlSignal:
    """Map an ExecutionControl stop reason to its exact typed control signal."""
    normalized = str(reason or "execution_stopped")
    if normalized == "execution_canceled":
        return ExecutionCanceled(normalized)
    if normalized == "execution_superseded":
        return ExecutionSuperseded(normalized)
    if normalized in {"execution_authorization_revoked", "execution_authorization_unavailable"}:
        return ExecutionAuthRevoked(normalized)
    if normalized in {"kill_switch_triggered", "global_kill_switch", "tenant_kill_switch"}:
        return KillSwitchTriggeredError(normalized)
    if normalized == "execution_interrupted":
        return ExecutionControlSignal(normalized, category="execution_interrupted", resumable=True)
    return ExecutionBudgetExceeded(normalized)


# A2AB-10/11: one process view of the versioned system_config record, shared with admin.
KILL_SWITCH_CONFIG_KEY = "security:kill_switches"
KILL_SWITCH_CHANNEL = "adrs_cancel"  # Existing DbWakeupBus LISTEN channel.
_kill_switch_lock = threading.Lock()
_switch_version = -1
_switches: dict[str, dict] = {}


def install_kill_switches(snapshot: dict) -> None:
    """Replace, never merge, durable entries so a deletion reaches every worker."""
    global _switch_version
    version = int(snapshot.get("version", 0))
    entries = {item["id"]: dict(item) for item in snapshot.get("switches", [])}
    with _kill_switch_lock:
        if version < _switch_version:
            return
        entries.update((key, item) for key, item in _switches.items() if key.startswith("local:"))
        _switches.clear()
        _switches.update(entries)
        _switch_version = version


async def read_kill_switches(db, *, for_update=False) -> dict:
    if for_update:
        await db.execute(
            "INSERT INTO system_config(config_key) VALUES($1) ON CONFLICT(config_key) DO NOTHING",
            KILL_SWITCH_CONFIG_KEY,
        )
    raw = await db.fetchval(
        "SELECT config_data FROM system_config WHERE config_key=$1" + (" FOR UPDATE" if for_update else ""),
        KILL_SWITCH_CONFIG_KEY,
    )
    data = json.loads(raw) if isinstance(raw, str) else raw or {}
    snapshot = {"version": int(data.get("version", 0)), "switches": data.get("switches", [])}
    if not for_update:
        install_kill_switches(snapshot)
    return snapshot


async def change_kill_switch(conn, principal_id, *, add=None, remove=None):
    """Call inside a transaction and install the returned snapshot only after commit."""
    snapshot = await read_kill_switches(conn, for_update=True)
    entries = {entry["id"]: entry for entry in snapshot["switches"]}
    if remove is not None and entries.pop(remove, None) is None:
        return None
    if add is not None:
        entries[add["id"]] = add
    updated = {"version": snapshot["version"] + 1, "switches": list(entries.values())}
    await conn.execute(
        """UPDATE system_config SET config_data=$2::jsonb, owner_id=$3::uuid, updated_at=NOW()
           WHERE config_key=$1""", KILL_SWITCH_CONFIG_KEY, json.dumps(updated), principal_id,
    )
    await conn.execute("SELECT pg_notify($1,$2)", KILL_SWITCH_CHANNEL,
                       json.dumps({"kill_switch_version": updated["version"]}))
    return updated


def set_kill_switch(enabled: bool = True, *, owner_id: str | None = None) -> None:
    """Synchronous emergency override. Clearing it cannot undo an administrator's durable switch."""
    key = "local:" + ("global" if owner_id is None else "owner:" + str(owner_id))
    with _kill_switch_lock:
        if enabled:
            _switches[key] = {"id": key, "scope_type": "global" if owner_id is None else "owner",
                              "scope_value": str(owner_id), "reason": "local_override"}
        else:
            _switches.pop(key, None)


def clear_kill_switch(*, owner_id: str | None = None) -> None:
    set_kill_switch(False, owner_id=owner_id)


# The sweep invokes both tools. A sweep-only stop must not disable unrelated searches.
_SEARCH_TOOLS = {"search", "web_search", "duckduckgo_search"}
_FETCH_TOOLS = {"web_fetch", "browser", "browse_webpage"}
_SWEEP_TOOLS = {"wide_web_search", "wide_web_crawl", "wide_web_sweep"}


def _tool_matches(switch: str, tool: str) -> bool:
    if switch == tool:
        return True
    if tool in _SWEEP_TOOLS:
        return switch in _SWEEP_TOOLS or switch in _SEARCH_TOOLS or switch in _FETCH_TOOLS
    return (switch in _SEARCH_TOOLS and tool in _SEARCH_TOOLS
            or switch in _FETCH_TOOLS and tool in _FETCH_TOOLS)


async def refresh_kill_switches() -> None:
    """Detached workers have an initialized pool but no API notification listener."""
    from app.db import connection

    pool = connection._db_pool
    if pool is None:  # In-memory/offline callers have no shared state.
        return
    try:
        async with asyncio.timeout(5):
            await read_kill_switches(pool)
    except Exception as exc:
        raise KillSwitchTriggeredError("kill_switch_state_unavailable") from exc


def check_worker_tool(tool_name: str, *, owner_id=None, session_id=None) -> None:
    """Synchronous DAG tools run in a thread. Read the pool on its owning loop."""
    from app.execution_control import current_control

    control = current_control()
    if control is not None:
        owner_id = owner_id or control.binding["owner_id"]
        session_id = session_id or control.binding["session_id"]
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not control.loop:
            future = asyncio.run_coroutine_threadsafe(refresh_kill_switches(), control.loop)
            try:
                future.result(timeout=6)
            except Exception as exc:
                future.cancel()
                raise KillSwitchTriggeredError("kill_switch_state_unavailable") from exc
    check_kill_switch(tool_name=tool_name, owner_id=owner_id, session_id=session_id)


def kill_switch_decision(*, owner_id=None, session_id=None, tool_name=None, mcp_server=None):
    if os.environ.get("ADRS_GLOBAL_KILL_SWITCH", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True, "kill_switch:global:environment"
    targets = {"owner": owner_id, "session": session_id, "tool": tool_name, "mcp_server": mcp_server}
    with _kill_switch_lock:
        for item in _switches.values():
            if not item.get("active", True):
                continue
            scope = item["scope_type"]
            target = targets.get(scope)
            if scope == "tool" and tool_name is not None:
                if not _tool_matches(item["scope_value"], tool_name):
                    continue
                return True, f"kill_switch:tool:{item.get('reason', '')}"
            if scope == "global" or (target is not None and str(target) == item["scope_value"]):
                return True, f"kill_switch:{scope}:{item.get('reason', '')}"
    return False, None


def is_kill_switch_active(*, owner_id: str | None = None, **targets) -> bool:
    return kill_switch_decision(owner_id=owner_id, **targets)[0]


def check_kill_switch(*, owner_id: str | None = None, **targets) -> None:
    if is_kill_switch_active(owner_id=owner_id, **targets):
        raise KillSwitchTriggeredError("kill_switch_triggered")


CONTROL_ABORT_CATEGORIES = frozenset({
    "execution_canceled",
    "execution_superseded",
    "execution_authorization_revoked",
    "execution_authorization_unavailable",
    "kill_switch_triggered",
})

BUDGET_STOP_CATEGORIES = frozenset({
    "token_limit",
    "tool_call_limit",
    "cost_limit",
    "wall_clock_limit",
    "budget_exceeded",
    "time_budget_exhausted",
    "token_budget_exhausted",
    "tool_budget_exhausted",
    "model_time_budget_exhausted",
    "model_token_budget_exhausted",
    "model_time_reservation_exhausted",
    "provider_usage_exceeded_reservation",
    "final_audit_budget_exhausted",
    "root_model_admission_denied",
    "execution_deadline_expired",
})

RETRYABLE_ERROR_CATEGORIES = frozenset({
    "timeout",
    "tool_result_timeout_unknown",
    "upstream_429",
    "rate_limited",
    "upstream_5xx",
    "upstream_error",
    "network",
    "temporary_db",
    "provider_connection",
    "provider_timeout",
    "provider_5xx",
})

OUTPUT_REPAIRABLE_CATEGORIES = frozenset({
    "analysis_output_incomplete",
    "model_output_limit",
    "insufficient_context_budget",
    "analysis_checkpoint_unavailable",
    "reflection_parse_error",
})

TERMINAL_ERROR_CATEGORIES = frozenset({
    "unknown_error",
    "access_denied",
    "not_found",
    "irrelevant_results",
    "tls_validation_failed",
    "administrator_required",
    "data_governance",
    "source_out_of_scope",
    "unsupported_source_transport",
    "discovery_only",
    "schema_validation",
    "permission_denied",
    "approval_denied",
    "untrusted_mcp_server",
    "tool_not_allowed",
    "domain_blocked",
    "unsupported_input",
    "auth_required",
    "account_risk",
    "disabled",
    "configuration_required",
    "dependency_missing",
    "unsupported_operation",
    "budget_exceeded",
    "output_limit",
    "invalid_output",
    "billing_rejected",
    "stale_plan_result",
    "result_binding_conflict",
    "invalid_result_lease",
    "result_lease_expired",
    "unrequested_tool_result",
    "tool_call_allowance_exceeded",
    "tool_budget_not_reserved",
    "tool_operation_already_started_or_budget_unavailable",
    "execution_no_longer_current",
    "public_work_pdf_identity_or_fulltext_unavailable",
    "tool_evidence_identity_missing",
    "evidence_identity_changed_content_or_source",
    "tool_query_context_binding_conflict",
})


def classify_error_category(error: str | BaseException | None) -> str:
    """Map runtime failures into canonical retryable/terminal governance buckets."""
    if isinstance(error, ExecutionControlSignal):
        return error.category
    raw_category = getattr(error, "category", None)
    if isinstance(raw_category, str) and raw_category.strip():
        message = raw_category.strip().lower()
    else:
        message = str(error or "").strip().lower()
    if any(
        value in message
        for value in (
            "data_class",
            "access_credentials",
            "credential_url_requires",
            "private_context_network_query",
            "data_governance",
        )
    ):
        return "data_governance"
    if message in CONTROL_ABORT_CATEGORIES | BUDGET_STOP_CATEGORIES | RETRYABLE_ERROR_CATEGORIES | OUTPUT_REPAIRABLE_CATEGORIES | TERMINAL_ERROR_CATEGORIES:
        return message
    if message in {"empty_content"}:
        return "empty_content"
    if message.startswith("tool_result_unknown:"):
        exc_name = message.split(":", 1)[1]
        if any(tok in exc_name for tok in ("timeout", "connection", "network", "protocol", "oserror")):
            return "network"
        return "unknown_error"
    if any(token in message for token in ("timeout", "timed out")):
        return "timeout"
    if any(token in message for token in ("429", "rate limit", "too many requests")):
        return "upstream_429"
    if any(token in message for token in ("503", "502", "500", "504", "service unavailable", "bad gateway")):
        return "upstream_5xx"
    if any(token in message for token in ("connection", "network", "dns", "reset by peer", "eof")):
        return "network"
    if any(token in message for token in ("database", "postgres", "asyncpg", "deadlock", "lock_timeout")):
        return "temporary_db"
    return "unknown_error"


def classify_error_class(category: str | None) -> ErrorClass:
    cat = (category or "").strip().lower()
    if cat in CONTROL_ABORT_CATEGORIES:
        return ErrorClass.CONTROL_ABORT
    if cat in BUDGET_STOP_CATEGORIES:
        return ErrorClass.BUDGET_STOP
    if cat in RETRYABLE_ERROR_CATEGORIES:
        return ErrorClass.TRANSIENT_RETRYABLE
    if cat in OUTPUT_REPAIRABLE_CATEGORIES:
        return ErrorClass.OUTPUT_REPAIRABLE
    return ErrorClass.TERMINAL_POLICY


def is_retryable_error_category(category: str | None) -> bool:
    return (category or "").strip().lower() in RETRYABLE_ERROR_CATEGORIES


def is_terminal_error_category(category: str | None) -> bool:
    cat = (category or "").strip().lower()
    if cat in RETRYABLE_ERROR_CATEGORIES:
        return False
    return cat in TERMINAL_ERROR_CATEGORIES or cat in CONTROL_ABORT_CATEGORIES or cat in BUDGET_STOP_CATEGORIES


__all__ = [
    "BUDGET_STOP_CATEGORIES",
    "CONTROL_ABORT_CATEGORIES",
    "ErrorClass",
    "ExecutionAuthRevoked",
    "ExecutionBudgetExceeded",
    "ExecutionCanceled",
    "ExecutionControlSignal",
    "ExecutionSuperseded",
    "KillSwitchTriggeredError",
    "OUTPUT_REPAIRABLE_CATEGORIES",
    "RETRYABLE_ERROR_CATEGORIES",
    "TERMINAL_ERROR_CATEGORIES",
    "check_kill_switch",
    "classify_error_category",
    "classify_error_class",
    "clear_kill_switch",
    "is_kill_switch_active",
    "is_retryable_error_category",
    "is_terminal_error_category",
    "set_kill_switch",
    "signal_for_stop_reason",
]
