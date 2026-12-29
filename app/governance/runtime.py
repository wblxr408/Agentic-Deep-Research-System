from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from app.core.time import utc_now_naive
from app.db.connection import get_db_pool
from app.db.json import dumps_json
from app.graph.state import RuntimeStatus
from app.security.dlp import redact_payload, redact_text

GENESIS_AUDIT_HASH = "0" * 64


def compute_causal_event_hash(prev_hash: str, record: dict[str, Any]) -> str:
    """Compute tamper-evident SHA-256 hash-chain link over canonical audit event fields (A2AB-18-T1)."""
    canonical = json.dumps(
        {"prev_hash": prev_hash, "record": record},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_causal_hash_chain(events: list[dict[str, Any]]) -> tuple[bool, int | None]:
    """Verify an ordered sequence of hash-chained causal audit events; returns (valid, first_bad_index)."""
    expected_prev = GENESIS_AUDIT_HASH
    for idx, item in enumerate(events):
        if item.get("prev_hash") != expected_prev:
            return False, idx
        body = {k: v for k, v in item.items() if k not in {"prev_hash", "event_hash"}}
        computed = compute_causal_event_hash(expected_prev, body)
        if item.get("event_hash") != computed:
            return False, idx
        expected_prev = computed
    return True, None


async def verify_resume_invariants(
    conn: Any,
    session_id: str,
    owner_id: str,
    *,
    expected_auth_version: int | None = None,
    expected_policy_version: str | None = None,
    expected_skill_digests: dict[str, str] | None = None,
    expected_mcp_digests: dict[str, str] | None = None,
    referenced_source_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Four-point stale-state & policy-drift gate prior to resuming paused/suspended tasks (A2AB-11-T4)."""
    drifts: list[str] = []

    # 1. Auth & principal activity / session_version drift
    principal_row = await conn.fetchrow(
        "SELECT is_active, session_version FROM auth_principals WHERE id = $1::uuid",
        owner_id,
    )
    if not principal_row or not principal_row["is_active"]:
        drifts.append("principal_inactive_or_missing")
    elif expected_auth_version is not None and int(principal_row["session_version"]) != int(expected_auth_version):
        drifts.append("auth_version_drift")

    # 2. Policy version drift
    from app.guardrails.policy import POLICY_VERSION

    if expected_policy_version and expected_policy_version != POLICY_VERSION:
        drifts.append("policy_version_drift")

    # 3. MCP server manifest & skill digest drift
    if expected_mcp_digests:
        for server_id, expected_digest in expected_mcp_digests.items():
            row = await conn.fetchrow(
                "SELECT trust_status, fingerprint, secret_policy_json FROM mcp_server_registry WHERE server_id = $1",
                server_id,
            )
            if not row or row["trust_status"] != "trusted":
                drifts.append(f"mcp_server_untrusted:{server_id}")
                continue
            pol = json.loads(row["secret_policy_json"]) if isinstance(row["secret_policy_json"], str) else (row["secret_policy_json"] or {})
            actual = pol.get("pinned_manifest_sha256") or row["fingerprint"]
            if actual != expected_digest:
                drifts.append(f"mcp_manifest_drift:{server_id}")

    if expected_skill_digests:
        for slug, expected_hash in expected_skill_digests.items():
            row = await conn.fetchrow(
                """SELECT m.is_deleted, m.enabled, c.content_hash
                   FROM skill_meta m
                   LEFT JOIN skill_content c ON c.skill_id = m.id AND c.version = m.current_version
                   WHERE m.owner_id = $1::uuid AND m.slug = $2""",
                owner_id,
                slug,
            )
            if not row or row["is_deleted"] or not row["enabled"] or (row["content_hash"] and row["content_hash"] != expected_hash):
                drifts.append(f"skill_digest_drift:{slug}")

    # 4. Source document lifecycle / tombstone drift
    if referenced_source_ids:
        bad_sources = await conn.fetch(
            """SELECT s.id FROM document_sources s
               LEFT JOIN document_source_lifecycle l ON l.source_id = s.id AND l.owner_id = s.owner_id
               WHERE s.owner_id = $1::uuid AND s.id = ANY($2::uuid[])
                 AND (s.status <> 'active' OR l.state = 'tombstone')""",
            owner_id,
            referenced_source_ids,
        )
        if bad_sources:
            drifts.append("referenced_source_tombstoned_or_inactive")

    return {"ok": len(drifts) == 0, "drifts": drifts}


def _stable_json_hash(value: Any) -> str | None:
    if value is None:
        return None
    payload = dumps_json(value)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def public_status_from_runtime(runtime_status: str | None) -> str:
    if runtime_status in (RuntimeStatus.AWAITING_APPROVAL.value,RuntimeStatus.BUDGET_EXHAUSTED.value,
                          RuntimeStatus.ANALYSIS_PAUSED.value,RuntimeStatus.REPORT_PAUSED.value):
        return "paused"
    if runtime_status in (
        RuntimeStatus.PENDING.value,
        RuntimeStatus.APPROVED.value,
    ):
        return "pending"
    if runtime_status in (
        RuntimeStatus.RUNNING.value,
        RuntimeStatus.RETRYABLE_FAILED.value,
    ):
        return "running"
    if runtime_status in (
        RuntimeStatus.TERMINAL_FAILED.value,
    ):
        return "failed"
    if runtime_status==RuntimeStatus.CANCELED.value:return 'canceled'
    if runtime_status == RuntimeStatus.COMPLETED.value:
        return "completed"
    return "running"


def _timestamp(value):
    if value is None:
        return None
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    if result.tzinfo is not None:
        result = result.astimezone(UTC).replace(tzinfo=None)
    return result


def build_runtime_review_status(
    *,
    review_status: dict[str, Any] | None,
    runtime_status: str,
    pending_approval_count: int,
    budget_state: dict[str, Any] | None,
    last_error_category: str | None = None,
    tool_audit_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged = dict(review_status or {})
    merged["runtime_status"] = runtime_status
    merged["pending_approval_count"] = pending_approval_count
    if budget_state is not None:
        merged["budget_state"] = budget_state
    if last_error_category and not merged.get('last_error_category'):
        merged["last_error_category"] = last_error_category
    if tool_audit_summary is not None:
        merged["tool_audit_summary"] = tool_audit_summary
    return merged


def normalize_tool_audit_rows(
    *,
    session_id: str,
    tool_histories: list[dict[str, Any]],
    node_outcomes: list[dict[str, Any]],
) -> list[tuple[Any, ...]]:
    outcomes_by_call_id: dict[str, dict[str, Any]] = {}
    for outcome in node_outcomes:
        if not isinstance(outcome, dict):
            continue
        call_id = outcome.get("tool_call_id")
        if call_id:
            outcomes_by_call_id[str(call_id)] = outcome

    rows: list[tuple[Any, ...]] = []
    for history in tool_histories:
        if not isinstance(history, dict):
            continue
        agent_type = history.get("agent_type")
        for call in history.get("tool_calls", []):
            if not isinstance(call, dict):
                continue
            call_id = str(call.get("call_id"))
            if not call_id:
                continue
            outcome = outcomes_by_call_id.get(call_id, {})
            args_json = redact_payload(call.get("args") or {}, redact_pii=True)
            raw_summary = call.get("result_summary")
            result_summary = redact_text(raw_summary, redact_pii=True) if isinstance(raw_summary, str) else raw_summary
            raw_error = outcome.get("error_message") or call.get("error")
            safe_error = redact_text(raw_error, redact_pii=True) if isinstance(raw_error, str) else raw_error
            safety_json = redact_payload(dict(call.get("safety_json") or {}), redact_pii=True)
            usage_source = "provider"
            estimated = False
            if call.get("usage_estimated") or outcome.get("usage_estimated"):
                usage_source = "estimated"
                estimated = True
            prev_hash = rows[-1][18] if False else GENESIS_AUDIT_HASH
            if rows:
                try:
                    prev_safety = json.loads(rows[-1][18])
                    prev_hash = prev_safety.get("causal_event_hash") or GENESIS_AUDIT_HASH
                except Exception:
                    prev_hash = GENESIS_AUDIT_HASH
            causal_body = {
                "call_id": call_id,
                "session_id": str(session_id),
                "node_id": outcome.get("node_id"),
                "agent_type": agent_type,
                "tool_name": call.get("tool_name"),
                "args_hash": _stable_json_hash(args_json),
                "status": call.get("status") or "pending",
                "result_hash": _stable_json_hash(result_summary),
            }
            safety_json["causal_prev_hash"] = prev_hash
            safety_json["causal_event_hash"] = compute_causal_event_hash(prev_hash, causal_body)
            rows.append((
                call_id,
                session_id,
                outcome.get("node_id"),
                agent_type,
                call.get("tool_name"),
                dumps_json(args_json),
                _stable_json_hash(args_json),
                call.get("status") or "pending",
                outcome.get("error_category"),
                safe_error,
                int(outcome.get("retry_count") or 0),
                result_summary,
                _stable_json_hash(result_summary),
                int(call.get("tokens_used") or outcome.get("tokens_used") or 0),
                float(call.get("cost_usd") or outcome.get("cost_usd") or 0.0),
                call.get("decision_id"),
                call.get("approved_by"),
                call.get("server_fingerprint"),
                dumps_json(safety_json),
                usage_source,
                estimated,
                _timestamp(call.get("started_at")),
                _timestamp(call.get("completed_at")),
            ))
    return rows


class RuntimePersistence:
    """Crash-safe persistence for runtime state, audits, approvals, and budgets."""
    async def persist_analysis_checkpoint(self, session_id: str, state: dict[str, Any]) -> int | None:
        return await self.persist_model_checkpoint(session_id,state)

    async def persist_model_checkpoint(self, session_id: str, state: dict[str, Any], *, include_analysis: bool = True) -> int | None:
        """Save model progress before dispatch without replacing the evidence ledger."""
        session=state.get('session') or {}
        owner,execution=session.get('owner_id'),session.get('execution_id')
        if (not owner or not execution or str(state.get('task_id'))!=str(session_id)
                or str(session.get('session_id'))!=str(session_id)):return None
        # Serialize research payloads before acquiring the root lock. Report
        # checkpoints do not replace the unchanged, large analysis history.
        research_patch={'organization_result':state.get('organization_result')}
        if state.get('method_workflow') is not None:
            research_patch['method_workflow']=state['method_workflow']
            research_patch['research_method_status']=state.get('research_method_status')
        if include_analysis:research_patch['analysis_workflow']=state.get('analysis_workflow') or {}
        encoded_research=dumps_json(research_patch)
        pool=await get_db_pool()
        async with asyncio.timeout(20),pool.acquire() as conn,conn.transaction():
            await conn.execute("SELECT set_config('lock_timeout','3000',true)")
            binding=await conn.fetchrow('''SELECT owner_id,execution_id,status FROM research_sessions
                WHERE id=$1::uuid FOR UPDATE''',session_id)
            if (not binding or str(binding['owner_id'])!=str(owner) or str(binding['execution_id'])!=str(execution)
                    or binding['status']!='running'):return None
            from app.db.execution_control import receipt_budget
            budget=await receipt_budget(conn,session_id,owner,dict(state.get('budget_state') or {}))
            state['budget_state']=budget
            session.update(total_tokens=int(budget.get('used_total_tokens') or 0),
                total_cost_usd=float(budget.get('used_cost_usd') or 0))
            sequence=await conn.fetchval('''UPDATE session_runtime_state SET
                state_snapshot_json=state_snapshot_json||($2::jsonb||jsonb_build_object(
                    'budget_state',$3::jsonb,'session',$4::jsonb||jsonb_build_object('checkpoint_seq',checkpoint_seq+1),
                    'status','running','runtime_status','running')),
                runtime_status='running',public_status='running',
                checkpoint_seq=checkpoint_seq+1,last_heartbeat_at=NOW()
                WHERE session_id=$1::uuid AND state_snapshot_json->'session'->>'execution_id'=$5
                    AND COALESCE(state_snapshot_json->'plan_manifest'->>'plan_version','')=$6
                RETURNING checkpoint_seq''',session_id,encoded_research,
                dumps_json(state.get('budget_state') or {}),dumps_json(session),str(execution),
                str((state.get('plan_manifest') or {}).get('plan_version') or ''))
            if sequence is None:return None
            await conn.execute('''UPDATE research_sessions SET total_tokens=$2,
                review_status=jsonb_set(jsonb_set(COALESCE(review_status,'{}'::jsonb),'{budget_state}',$3::jsonb,true),
                    '{runtime_status}','"running"'::jsonb,true),
                updated_at=NOW() WHERE id=$1::uuid''',session_id,
                int((state.get('budget_state') or {}).get('used_total_tokens') or 0),dumps_json(state.get('budget_state') or {}))
            return sequence

    async def persist_runtime_snapshot(
        self,
        *,
        session_id: str,
        state: dict[str, Any],
        current_batch: list[str] | None = None,
        checkpoint_ref: str | None = None,
    ) -> bool:
        pool = await get_db_pool()
        runtime_status = state.get("runtime_status", RuntimeStatus.RUNNING.value)
        public_status = public_status_from_runtime(runtime_status)
        # A failed tool does not end the graph while it is still synthesizing.
        # Only the root workflow publishes its final failure/completion state.
        if state.get("status") in {"pending", "running", "completed", "failed", "paused"}:
            public_status = state["status"]
        budget_state = dict(state.get("budget_state") or {})
        pending_approvals = [
            approval for approval in state.get("pending_approvals", [])
            if isinstance(approval, dict)
        ]
        tool_histories = [
            history for history in state.get("tool_histories", [])
            if isinstance(history, dict)
        ]
        node_outcomes = [
            outcome for outcome in state.get("node_outcomes", [])
            if isinstance(outcome, dict)
        ]

        tool_audit_rows = normalize_tool_audit_rows(
            session_id=session_id,
            tool_histories=tool_histories,
            node_outcomes=node_outcomes,
        )
        tool_call_total = sum(
            len(history.get("tool_calls", []))
            for history in tool_histories
        )
        tool_call_errors = sum(
            sum(1 for call in history.get("tool_calls", []) if call.get("status") == "error")
            for history in tool_histories
        )
        last_error_category = None
        recovery = (state.get('review_status') or {}).get('execution_recovery') or {}
        previous_count = int(recovery.get('previous_outcome_count') or 0)
        for outcome in reversed(node_outcomes[previous_count:]):
            if outcome.get("error_category"):
                last_error_category = outcome.get("error_category")
                break

        review_status = build_runtime_review_status(
            review_status=state.get("review_status"),
            runtime_status=runtime_status,
            pending_approval_count=len(pending_approvals),
            budget_state=budget_state,
            last_error_category=last_error_category,
            tool_audit_summary={
                "total_calls": tool_call_total,
                "error_calls": tool_call_errors,
                "persisted_calls": len(tool_audit_rows),
            },
        )

        if state.get("organization_research") is not None:
            review_status["organization_research"] = state["organization_research"]
        if state.get('organization_result') is not None:
            review_status['organization_result']=state['organization_result']
        now = utc_now_naive()
        review_status['query_understanding'] = state.get('query_understanding')
        for key in ('plan_manifest', 'plan_history', 'iteration_control', 'planning_policy', 'research_method_status'):
            if state.get(key) is not None:
                review_status[key] = state[key]
        async with pool.acquire() as conn, conn.transaction():
                execution_id = state.get("session", {}).get("execution_id")
                binding = await conn.fetchrow(
                    """SELECT owner_id, execution_id, status, review_status, final_report
                       FROM research_sessions WHERE id=$1::uuid FOR UPDATE""", session_id
                )
                if not binding:
                    return False
                if binding['status']=='canceled' and public_status!='canceled':return False
                if binding['status']=='paused' and public_status=='running':return False
                retained_review=json.loads(binding['review_status']) if isinstance(binding['review_status'],str) else (binding['review_status'] or {})
                # The locked row is authoritative for owner changes made outside the graph.
                for key in ('user_control', 'user_meta'):
                    if key in retained_review:
                        review_status[key] = retained_review[key]
                owner_revision = binding['status'] == 'completed' and bool(
                    retained_review.get('manual_edits') or retained_review.get('original_report')
                    or retained_review.get('audit_status') == 'manually_edited_unaudited'
                )
                if owner_revision and public_status != 'completed':
                    return False
                actual_execution=str(binding['execution_id']) if binding['execution_id'] else None
                if actual_execution != (str(execution_id) if execution_id else None):return False
                actual_owner=str(binding['owner_id']) if binding['owner_id'] else None
                requested_owner=state.get('session',{}).get('owner_id')
                if requested_owner and str(requested_owner)!=actual_owner:
                    raise ValueError('runtime_owner_binding_conflict')
                if state.get('task_id') and str(state['task_id'])!=str(session_id):
                    raise ValueError('runtime_session_binding_conflict')
                if owner_revision:
                    # Edits and restores own the entire report and its audit. Only
                    # refresh runtime counters from the late graph checkpoint.
                    state['final_report'] = binding['final_report']
                    review_status = build_runtime_review_status(
                        review_status=retained_review,
                        runtime_status=runtime_status,
                        pending_approval_count=len(pending_approvals),
                        budget_state=budget_state,
                        last_error_category=last_error_category,
                        tool_audit_summary=review_status['tool_audit_summary'],
                    )
                stored=await conn.fetchrow('''SELECT state_snapshot_json,checkpoint_seq FROM session_runtime_state
                    WHERE session_id=$1::uuid FOR UPDATE''',session_id)
                previous=json.loads(stored['state_snapshot_json']) if stored and isinstance(stored['state_snapshot_json'],str) else (
                    stored['state_snapshot_json'] if stored else {})
                latest=(previous or {}).get('analysis_workflow') or {}
                incoming=state.get('analysis_workflow') or {}
                same_execution=(previous or {}).get('session',{}).get('execution_id')==execution_id
                missing_completed=not set(latest.get('completed') or {})<=set(incoming.get('completed') or {})
                newer_attempts=any(count>(incoming.get('attempts') or {}).get(key,0)
                    for key,count in (latest.get('attempts') or {}).items())
                newer_status=(latest.get('status') in {'paused','completed'} and incoming.get('status')=='running'
                    and latest.get('attempts')==incoming.get('attempts'))
                stale_phase=bool(latest and same_execution and (not incoming or (
                    latest.get('binding')==incoming.get('binding') and (missing_completed or newer_attempts or newer_status))))
                handoff=(state.get('organization_result') or {}).get('revision_handoff') or {}
                partial=handoff.get('partial_revision') or {}
                accepted_handoff=bool(same_execution and incoming.get('status')=='completed'
                    and handoff.get('version')=='adrs-retained-revision-handoff-v1'
                    and handoff.get('current_binding')==incoming.get('binding')==latest.get('binding')
                    and partial==latest and handoff.get('requires_current_source_audit') is True)
                prior_budget=(previous or {}).get('budget_state') or {}
                paid_progress=bool(same_execution and (
                    int(prior_budget.get('used_total_tokens') or 0)>int(budget_state.get('used_total_tokens') or 0)
                    or len(prior_budget.get('model_requests') or [])>len(budget_state.get('model_requests') or [])
                    or not {item.get('upgrade_id') for item in prior_budget.get('capability_upgrades') or []}
                        <={item.get('upgrade_id') for item in budget_state.get('capability_upgrades') or []}))
                if (stale_phase and not accepted_handoff) or paid_progress:
                    # An earlier graph value can arrive while the analyst is
                    # saving phases. Keep newer phase results and paid usage;
                    # final graph values with equal/newer phases still replace.
                    if not accepted_handoff:state['analysis_workflow']=latest
                    budget_state={**(previous.get('budget_state') or {}),
                        'elapsed_wall_clock_seconds':max(int(budget_state.get('elapsed_wall_clock_seconds') or 0),
                            int((previous.get('budget_state') or {}).get('elapsed_wall_clock_seconds') or 0))}
                    state['budget_state']=budget_state
                    state['session']={**state.get('session',{}),**previous.get('session',{})}
                    review_status['budget_state']=budget_state
                    if paid_progress and not accepted_handoff:
                        state['organization_result']=previous.get('organization_result')
                        review_status['organization_result']=previous.get('organization_result')
                if stored:
                    state.setdefault('session',{})['checkpoint_seq']=max(int(stored['checkpoint_seq'] or 0),
                        int(state.get('session',{}).get('checkpoint_seq') or 0))
                if actual_owner:
                    from app.db.execution_control import receipt_budget
                    budget_state=await receipt_budget(conn,session_id,actual_owner,budget_state)
                    state['budget_state']=budget_state
                    review_status['budget_state']=budget_state
                    state.setdefault('session',{}).update(total_tokens=int(budget_state.get('used_total_tokens') or 0),
                        total_cost_usd=float(budget_state.get('used_cost_usd') or 0))
                    from app.evidence_ingestion import reconcile_evidence_ledger
                    prior = (previous or {}).get("evidence_ledger")
                    state['evidence_ledger']=reconcile_evidence_ledger(state,prior,owner_id=actual_owner,session_id=str(session_id))
                    review_status['ingestion']=state['evidence_ledger']['summary']
                    if not owner_revision:
                        from app.db.report_delivery import retain_report_version
                        report_version = await retain_report_version(
                            conn, state, review_status, owner_id=actual_owner, session_id=str(session_id)
                        )
                        if report_version:
                            review_status['report_version_id'] = report_version
                from app.research_diagnostics import diagnose_stop
                review_status['pause_diagnosis']=diagnose_stop({**state,'status':public_status,'review_status':review_status})
                state['review_status']=review_status
                await conn.execute(
                    """
                    INSERT INTO session_runtime_state (
                        session_id,
                        runtime_status,
                        public_status,
                        current_batch_json,
                        retryable_failure_count,
                        terminal_failure_reason,
                        pending_approval_count,
                        checkpoint_seq,
                        last_checkpoint_ref,
                        last_heartbeat_at,
                        harness_state_version,
                        state_snapshot_json
                    )
                    VALUES (
                        $1::uuid, $2, $3, $4::jsonb, $5, $6, $7, $8, $9, $10, $11, $12::jsonb
                    )
                    ON CONFLICT (session_id) DO UPDATE SET
                        runtime_status = EXCLUDED.runtime_status,
                        public_status = EXCLUDED.public_status,
                        current_batch_json = EXCLUDED.current_batch_json,
                        retryable_failure_count = EXCLUDED.retryable_failure_count,
                        terminal_failure_reason = EXCLUDED.terminal_failure_reason,
                        pending_approval_count = EXCLUDED.pending_approval_count,
                        checkpoint_seq = GREATEST(session_runtime_state.checkpoint_seq, EXCLUDED.checkpoint_seq),
                        last_checkpoint_ref = EXCLUDED.last_checkpoint_ref,
                        last_heartbeat_at = EXCLUDED.last_heartbeat_at,
                        harness_state_version = EXCLUDED.harness_state_version,
                        -- The locked checkpoint was already merged above. Avoid expanding
                        -- every PDF block and its ledger version a second time on update.
                        state_snapshot_json = CASE
                            WHEN session_runtime_state.checkpoint_seq > EXCLUDED.checkpoint_seq
                            THEN jsonb_set(EXCLUDED.state_snapshot_json,'{session,checkpoint_seq}',
                                to_jsonb(session_runtime_state.checkpoint_seq),true)
                            ELSE EXCLUDED.state_snapshot_json
                        END
                    """,
                    session_id,
                    runtime_status,
                    public_status,
                    dumps_json(current_batch or state.get("current_executing_nodes", [])),
                    sum(1 for outcome in node_outcomes if outcome.get("status") == "retryable_error"),
                    budget_state.get("hard_stop_reason") or last_error_category,
                    len(pending_approvals),
                    int(state.get("session", {}).get("checkpoint_seq", 0) or 0),
                    checkpoint_ref,
                    now,
                    int(state.get("session", {}).get("harness_state_version", 1) or 1),
                    dumps_json(state),
                )
                await conn.execute(
                    """
                    INSERT INTO session_budget_state (
                        session_id,
                        max_total_tokens,
                        max_cost_usd,
                        max_tool_calls,
                        max_wall_clock_seconds,
                        max_retries_per_tool,
                        used_total_tokens,
                        used_cost_usd,
                        used_tool_calls,
                        elapsed_wall_clock_seconds,
                        hard_stop_reason,
                        estimated_usage_count,
                        updated_at
                    )
                    VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
                    ON CONFLICT (session_id) DO UPDATE SET
                        max_total_tokens = EXCLUDED.max_total_tokens,
                        max_cost_usd = EXCLUDED.max_cost_usd,
                        max_tool_calls = EXCLUDED.max_tool_calls,
                        max_wall_clock_seconds = EXCLUDED.max_wall_clock_seconds,
                        max_retries_per_tool = EXCLUDED.max_retries_per_tool,
                        used_total_tokens = EXCLUDED.used_total_tokens,
                        used_cost_usd = EXCLUDED.used_cost_usd,
                        used_tool_calls = EXCLUDED.used_tool_calls,
                        elapsed_wall_clock_seconds = EXCLUDED.elapsed_wall_clock_seconds,
                        hard_stop_reason = EXCLUDED.hard_stop_reason,
                        estimated_usage_count = EXCLUDED.estimated_usage_count,
                        updated_at = EXCLUDED.updated_at
                    """,
                    session_id,
                    budget_state.get("max_total_tokens"),
                    budget_state.get("max_cost_usd"),
                    budget_state.get("max_tool_calls"),
                    budget_state.get("max_wall_clock_seconds"),
                    int(budget_state.get("max_retries_per_tool", 0) or 0),
                    int(budget_state.get("used_total_tokens", 0) or 0),
                    float(budget_state.get("used_cost_usd", 0.0) or 0.0),
                    int(budget_state.get("used_tool_calls", 0) or 0),
                    int(budget_state.get("elapsed_wall_clock_seconds", 0) or 0),
                    budget_state.get("hard_stop_reason"),
                    int(sum(1 for usage in budget_state.get("llm_usage", []) if usage.get("estimated"))),
                    now,
                )
                retained_draft=state.get('final_report')
                save_paused_draft=bool(public_status=='paused' and review_status.get('output_stage')=='report'
                    and review_status.get('report_payload_kind')=='report'
                    and isinstance(retained_draft,str) and retained_draft.strip())
                await conn.execute(
                    """
                    UPDATE research_sessions
                    SET status = CASE WHEN $1 = 'completed' AND final_report IS NULL THEN status ELSE $1 END,
                        final_report=CASE WHEN $7::boolean THEN $8::text ELSE final_report END,
                        citations=CASE WHEN $7::boolean THEN $9::jsonb ELSE citations END,
                        review_status = $2::jsonb,
                        total_tokens = $3,
                        total_cost_usd = $4,
                        updated_at = $5
                    WHERE id = $6::uuid
                    """,
                    public_status,
                    dumps_json(review_status),
                    int(state.get("session", {}).get("total_tokens", budget_state.get("used_total_tokens", 0)) or 0),
                    float(state.get("session", {}).get("total_cost_usd", budget_state.get("used_cost_usd", 0.0)) or 0.0),
                    now,
                    session_id,
                    save_paused_draft,
                    retained_draft if save_paused_draft else None,
                    dumps_json(state.get('citations') or []),
                )
                if tool_audit_rows:
                    await conn.executemany(
                        """
                        INSERT INTO tool_call_audit (
                            call_id,
                            session_id,
                            node_id,
                            agent_type,
                            tool_name,
                            args_json,
                            args_hash,
                            status,
                            error_category,
                            error_message,
                            retry_count,
                            result_summary,
                            result_hash,
                            tokens_used,
                            cost_usd,
                            decision_id,
                            approved_by,
                            server_fingerprint,
                            safety_json,
                            usage_source,
                            estimated,
                            started_at,
                            completed_at
                        )
                        VALUES (
                            $1, $2::uuid, $3, $4, $5, $6::jsonb, $7, $8, $9, $10,
                            $11, $12, $13, $14, $15, $16, $17, $18, $19::jsonb, $20, $21, $22, $23
                        )
                        ON CONFLICT (call_id) DO UPDATE SET
                            node_id = EXCLUDED.node_id,
                            agent_type = EXCLUDED.agent_type,
                            tool_name = EXCLUDED.tool_name,
                            args_json = EXCLUDED.args_json,
                            args_hash = EXCLUDED.args_hash,
                            status = EXCLUDED.status,
                            error_category = EXCLUDED.error_category,
                            error_message = EXCLUDED.error_message,
                            retry_count = EXCLUDED.retry_count,
                            result_summary = EXCLUDED.result_summary,
                            result_hash = EXCLUDED.result_hash,
                            tokens_used = EXCLUDED.tokens_used,
                            cost_usd = EXCLUDED.cost_usd,
                            decision_id = EXCLUDED.decision_id,
                            approved_by = EXCLUDED.approved_by,
                            server_fingerprint = EXCLUDED.server_fingerprint,
                            safety_json = EXCLUDED.safety_json,
                            usage_source = EXCLUDED.usage_source,
                            estimated = EXCLUDED.estimated,
                            started_at = EXCLUDED.started_at,
                            completed_at = EXCLUDED.completed_at
                        WHERE tool_call_audit.status IN ('pending', 'running')
                        """,
                        tool_audit_rows,
                    )
                if pending_approvals:
                    await conn.executemany(
                        """
                        INSERT INTO approval_requests (
                            approval_id,
                            session_id,
                            node_id,
                            tool_name,
                            risk_level,
                            reason,
                            request_payload_json,
                            status,
                            requested_at,
                            resolved_at,
                            resolved_by,
                            comment
                        )
                        VALUES ($1, $2::uuid, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11, $12)
                        ON CONFLICT (approval_id) DO UPDATE SET
                            node_id = EXCLUDED.node_id,
                            tool_name = EXCLUDED.tool_name,
                            risk_level = EXCLUDED.risk_level,
                            reason = EXCLUDED.reason,
                            request_payload_json = EXCLUDED.request_payload_json,
                            status = EXCLUDED.status,
                            resolved_at = EXCLUDED.resolved_at,
                            resolved_by = EXCLUDED.resolved_by,
                            comment = EXCLUDED.comment
                        WHERE approval_requests.status IN ('pending', 'awaiting_approval')
                        """,
                        [
                            (
                                approval["approval_id"],
                                session_id,
                                approval.get("node_id"),
                                approval.get("tool_name"),
                                approval.get("risk_level", "high"),
                                approval.get("reason"),
                                dumps_json(approval.get("request_payload") or {}),
                                approval.get("status", "pending"),
                                _timestamp(approval.get("requested_at")) or now,
                                _timestamp(approval.get("resolved_at")),
                                approval.get("resolved_by"),
                                approval.get("comment"),
                            )
                            for approval in pending_approvals
                            if approval.get("approval_id")
                        ],
                    )
        return True
