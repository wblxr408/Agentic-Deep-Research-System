"""Server-owned approval bindings with 3-tuple actionDigest verification (A2AB-06)."""
from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime

from app.graph.state import StepStatus, deserialize_dag, serialize_dag
from app.tools.contracts import build_approval_payload, compute_action_digest, render_approval_summary


def action_payload(node, tool_name, *, request_payload=None):
    """Build expected canonical payload matching `compiler.py` tool nodes.

    Preserves `source_ids` on `knowledge_base_search` (fixing WFL-03 deadlock)
    and honors bounded `max_chars` on `browse_webpage`.
    """
    max_chars = None
    if tool_name == "browse_webpage" and isinstance(request_payload, dict):
        raw_chars = request_payload.get("max_chars")
        if isinstance(raw_chars, int) and 200 <= raw_chars <= 160000:
            max_chars = raw_chars
    return build_approval_payload(node, tool_name, max_chars=max_chars)


def approval_digest(state, node, tool_name, payload, *, auth_version: int = 1, policy_version: str = "v1") -> str:
    return compute_action_digest(
        session_id=str(state.get("task_id") or ""),
        node_id=str(node.node_id),
        tool_name=str(tool_name),
        request_payload=payload,
        task_revision=int(state.get("revision_count", 0) or 0),
        auth_version=int(auth_version),
        policy_version=str(policy_version),
    )


def approval_summary(node, tool_name, payload, *, reason: str, risk_level: str = "high") -> dict:
    return render_approval_summary(
        node_id=node.node_id,
        tool_name=tool_name,
        request_payload=payload,
        reason=reason,
        risk_level=risk_level,
    )


def approved_action(state, node, tool_name, payload):
    current_revision = int(state.get("revision_count", 0) or 0)
    expected_digest = approval_digest(
        state,
        node,
        tool_name,
        payload,
        auth_version=int((state.get("session") or {}).get("auth_version", 1) or 1),
        policy_version=str((state.get("plan_manifest") or {}).get("plan_version") or "v1"),
    )
    for decision in state.get("approval_decisions", []):
        if (
            decision.get("status") == "approved"
            and decision.get("node_id") == node.node_id
            and decision.get("tool_name") == tool_name
            and decision.get("request_payload") == payload
            and int(decision.get("revision_count", 0) or 0) == current_revision
        ):
            recorded_digest = decision.get("action_digest")
            if recorded_digest and recorded_digest != expected_digest:
                # Re-check against policy_version="v1" for checkpoints without plan_version binding.
                legacy_digest = approval_digest(
                    state,
                    node,
                    tool_name,
                    payload,
                    auth_version=int(decision.get("auth_version", 1) or 1),
                    policy_version=str(decision.get("policy_version", "v1")),
                )
                if recorded_digest != legacy_digest:
                    continue
            return decision
    return None


def resume_approved_state(snapshot, resolutions, *, owner_id, session_id):
    state = deepcopy(snapshot)
    if (
        state.get("task_id") != session_id
        or not state.get("user_query")
        or state.get("runtime_status") != "awaiting_approval"
        or state.get("session", {}).get("owner_id") != owner_id
        or not isinstance(state.get("budget_state"), dict)
        or not isinstance(state.get("skill_context"), dict)
    ):
        raise ValueError("invalid_approval_checkpoint")
    dag = deserialize_dag(state["dag"])
    completed = set(state.get("completed_nodes", []))
    decisions = list(state.get("approval_decisions", []))
    already_consumed = {
        item.get("approval_id") for item in decisions if isinstance(item, dict) and item.get("consumed_at")
    }
    resolved_nodes = set()
    now_iso = datetime.now(UTC).isoformat()
    current_revision = int(state.get("revision_count", 0) or 0)
    current_auth_version = int((state.get("session") or {}).get("auth_version", 1) or 1)
    for approval in state.get("pending_approvals", []):
        approval_id = approval["approval_id"]
        if approval_id in already_consumed:
            raise ValueError("approval_already_consumed")
        resolved = resolutions.get(approval_id)
        if not resolved or resolved.get("status") not in {"approved", "rejected"}:
            raise ValueError("approval_decisions_incomplete")
        if resolved.get("request_payload") != approval.get("request_payload"):
            raise ValueError("approval_payload_changed")
        node = next((n for n in dag.nodes if n.node_id == approval.get("node_id")), None)
        if node is None or not node.waiting_approval or node.node_id in resolved_nodes:
            raise ValueError("approval_node_changed")
        expected = action_payload(node, approval["tool_name"], request_payload=approval.get("request_payload"))
        if expected is not None and expected != approval.get("request_payload"):
            raise ValueError("approval_payload_changed")
        if expected is None and (node.node_type != "mcp" or approval.get("bound_query") != node.query):
            raise ValueError("approval_node_changed")
        # Verify 3-tuple actionDigest when issued on the approval record (A2AB-06).
        recorded_digest = approval.get("action_digest")
        if recorded_digest:
            policy_ver = str(approval.get("policy_version") or (state.get("plan_manifest") or {}).get("plan_version") or "v1")
            auth_ver = int(approval.get("auth_version", current_auth_version) or 1)
            recomputed = compute_action_digest(
                session_id=str(session_id),
                node_id=node.node_id,
                tool_name=approval["tool_name"],
                request_payload=approval.get("request_payload") or {},
                task_revision=current_revision,
                auth_version=auth_ver,
                policy_version=policy_ver,
            )
            if recorded_digest != recomputed:
                raise ValueError("approval_digest_mismatch")
            if resolved.get("action_digest") and resolved["action_digest"] != recorded_digest:
                raise ValueError("approval_digest_mismatch")
        decisions.append({
            **approval,
            **resolved,
            "node_id": node.node_id,
            "revision_count": current_revision,
            "auth_version": int(approval.get("auth_version", current_auth_version) or 1),
            "policy_version": str(approval.get("policy_version") or (state.get("plan_manifest") or {}).get("plan_version") or "v1"),
            "consumed_at": now_iso,
        })
        node.waiting_approval = False
        node.last_error = None
        node.last_error_category = None
        if resolved["status"] == "rejected":
            node.status = StepStatus.SKIPPED
            completed.add(node.node_id)
        else:
            node.status = StepStatus.PENDING
            completed.discard(node.node_id)
        resolved_nodes.add(node.node_id)
    if not resolved_nodes:
        raise ValueError("approval_decisions_incomplete")
    state["dag"] = serialize_dag(dag)
    state["completed_nodes"] = list(completed)
    state["pending_approvals"] = []
    state["approval_decisions"] = decisions
    state["current_executing_nodes"] = []
    state["status"] = "running"
    state["runtime_status"] = "running"
    return state
