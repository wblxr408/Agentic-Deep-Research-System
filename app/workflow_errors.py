"""Unified control-plane signals and domain error taxonomy for ADRS workflows.

Control-plane signals subclass BaseException (never RuntimeError) so generic tool
or agent `except (OSError, RuntimeError, ...)` blocks cannot accidentally swallow
user cancellation, authorization revocation, superseding, kill-switch triggers,
or hard budget exhaustion.
"""
from __future__ import annotations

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


# In-process kill-switch state paired with env flag ADRS_GLOBAL_KILL_SWITCH.
_kill_switch_lock = threading.Lock()
_global_kill_switch = False
_tenant_kill_switches: set[str] = set()


def set_kill_switch(enabled: bool = True, *, owner_id: str | None = None) -> None:
    """Activate or deactivate the global or per-owner kill switch."""
    global _global_kill_switch
    with _kill_switch_lock:
        if owner_id is None:
            _global_kill_switch = bool(enabled)
        elif enabled:
            _tenant_kill_switches.add(str(owner_id))
        else:
            _tenant_kill_switches.discard(str(owner_id))


def clear_kill_switch(*, owner_id: str | None = None) -> None:
    set_kill_switch(False, owner_id=owner_id)


def is_kill_switch_active(*, owner_id: str | None = None) -> bool:
    if os.environ.get("ADRS_GLOBAL_KILL_SWITCH", "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    with _kill_switch_lock:
        if _global_kill_switch:
            return True
        if owner_id is not None and str(owner_id) in _tenant_kill_switches:
            return True
    return False


def check_kill_switch(*, owner_id: str | None = None) -> None:
    if is_kill_switch_active(owner_id=owner_id):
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
