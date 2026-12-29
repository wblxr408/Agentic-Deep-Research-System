"""One deterministic recovery step, within the existing research graph."""
from __future__ import annotations

from app.research_diagnostics import diagnose_stop
from app.recovery_policy import recovery_plan


def recovery_eligible(state):
    return bool((diagnose_stop(state,active_execution=True) or {}).get('automatic_recovery',{}).get('eligible'))


async def automatic_recovery_node(state):
    from copy import deepcopy
    import time
    import asyncio
    from app.graph.compiler import _build_budget_state,_stage_model_budget,_synthesis_question,_skill_prompt,_agent_skill_hints
    from app.research_context import analysis_input_matches
    from app.graph.state import deserialize_evidence
    from app.source_lifecycle import current_synthesis_state
    from app.db.connection import get_db_pool
    from app.db.execution_control import decoded,receipt_budget,task_budget
    from app.db.json import dumps_json
    from app.execution_control import current_control,check_execution
    from app.observability.sse_manager import get_sse_manager
    check_execution()
    if not recovery_eligible(state):return {}
    plan=recovery_plan(state)
    review=dict(state.get('review_status') or {})
    def blocked(message):
        review['automatic_recovery_blocked']=message
        review['pause_diagnosis']=diagnose_stop({**state,'review_status':review})
        return {'review_status':review}
    current=await current_synthesis_state(state)
    # The ledger retains previously rejected leads. Only the permitted subset
    # was visible to the analyst when it bound the checkpoint.
    gaps = state.get('evidence_access_gaps') or []
    excluded = {g['evidence_id'] for g in gaps}
    permitted = [e for e in state.get('collected_evidence', []) if e.get('evidence_id') not in excluded]
    if ((current.get('evidence_access_gaps') or []) != gaps
            or current.get('collected_evidence') != permitted
            or current.get('analysis_workflow') != state.get('analysis_workflow')):
        return blocked('当前资料访问已变化，系统没有继续派发')
    if not analysis_input_matches(current,_synthesis_question(current),_skill_prompt(current,'analyst') or None,
            _agent_skill_hints(current,'analyst'),[deserialize_evidence(item) for item in permitted]):
        return blocked('当前输入与保存的分析检查点不匹配')
    binding=current_control().binding;sid,owner,execution=(binding[k] for k in ('session_id','owner_id','execution_id'))
    pool=await get_db_pool()
    async with pool.acquire() as conn,conn.transaction():
        row=await conn.fetchrow('''SELECT s.status,s.execution_id,s.review_status,s.total_tokens,s.total_cost_usd,
            r.state_snapshot_json FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id
            WHERE s.id=$1::uuid AND s.owner_id=$2::uuid FOR UPDATE OF s,r''',sid,owner)
        if not row or str(row['execution_id'])!=execution or row['status']!='paused':return {}
        saved=decoded(row['state_snapshot_json']);review=decoded(row['review_status'])
        if ((saved.get('evidence_access_gaps') or []) != gaps
                or saved.get('collected_evidence') != state.get('collected_evidence')
                or (saved.get('analysis_workflow') or {}).get('binding') != (state.get('analysis_workflow') or {}).get('binding')):
            return blocked('当前输入与保存的分析检查点不匹配')
        if (review.get('user_control') or {}).get('state')=='requested':return blocked('已收到你的暂停请求，系统没有自动继续')
        if not recovery_eligible({**saved,'review_status':review}):return {}
        budget=await receipt_budget(conn,sid,owner,task_budget(row))
        restored={**deepcopy(saved),'budget_state':budget}
        plan=recovery_plan({**restored,'review_status':review})
        budget=_build_budget_state(restored)
        allowance=_stage_model_budget({**restored,'budget_state':budget},'analyst')
        workflow=restored.get('analysis_workflow') or {}
        failures=(workflow.get('failed_attempts') or {}).get(workflow.get('active_phase')) or []
        context=(failures[-1].get('context') if failures else None) or {}
        admission=(failures[-1].get('admission') if failures else None) or {}
        directive=plan['directive']
        # Context repair will repack before dispatch; no claim that a truncated
        # request already fits. The provider boundary performs exact admission.
        output=int(directive.get('output_tokens') or context.get('requested_output_tokens') or 8192)
        required=(output+1024 if plan['kind']=='context' else max(1024,
            int(context.get('prompt_bound') or admission.get('prompt_bound') or 0)+output+
            len(directive.get('instruction','').encode('utf-8'))))
        if allowance.available()<required:
            return blocked(f'自动恢复需要约 {required:,} Token，原分析份额只剩 {allowance.available():,} Token')
        if (budget.get('hard_stop_reason') not in {None,'tool_call_limit'}
                or (allowance.deadline is not None and time.monotonic()+plan['delay_seconds']+5>=allowance.deadline)
                or int(budget.get('inflight_model_requests') or 0)):
            return blocked('原分析份额、执行期限或在途用量尚不允许自动恢复')
        if plan['kind'] == 'discovery':
            from app.discovery_handoff import prepare_discovery_gap
            from app.graph.compiler import _channel_budget, _effective_tool_allowlist
            calls, seconds = _channel_budget(restored, [])
            try:
                restored = prepare_discovery_gap(restored, remaining_calls=calls, remaining_seconds=seconds,
                    allowed_tools=_effective_tool_allowlist(restored, restored.get('guardrail_decision') or {}))
            except ValueError as error:
                return blocked(str(error))
        workflow=deepcopy(workflow)
        phase=workflow['active_phase']
        counts=workflow.setdefault('recovery_counts',{}).setdefault(phase,{})
        counts[plan['kind']]=plan['attempts']+1
        prior=(workflow.setdefault('repairs',{}).get(phase) or {})
        workflow['repairs'][phase]={**prior,**directive}
        record={key:plan[key] for key in ('kind','action','delay_seconds','limit')}
        record.update(attempt=counts[plan['kind']],phase=phase,changes=directive)
        workflow.setdefault('recovery_history',[]).append(record)
        root={**restored['session'],'status':'running','automatic_recovery_attempts':plan['total_attempts']+1,
              'automatic_recovery_target':'dag_executor' if plan['kind']=='discovery' else 'analyst'}
        review.update(runtime_status='running',reason=None,
            automatic_recovery={'status':'running','attempts':root['automatic_recovery_attempts'],
                'limit':plan['total_limit'],'policy':plan['kind'],'policy_attempts':counts[plan['kind']],
                'policy_limit':plan['limit'],'action':plan['action']})
        review.pop('automatic_recovery_blocked',None)
        from app.graph.compiler import _clock_resume
        budget = _clock_resume({**restored, 'budget_state': budget})
        budget['model_stop_reason']=None
        restored.update(session=root,budget_state=budget,status='running',runtime_status='running',review_status=review,
            analysis_workflow=workflow)
        from app.graph.state import AgentEvent
        recovery={**review['automatic_recovery'],
            'message':f"{plan['action']} · 第 {plan['attempts']+1}/{plan['limit']} 次，等待 {plan['delay_seconds']} 秒"}
        event=AgentEvent(agent='analyst',event_type='state_update',content=recovery['message']).model_dump()
        event['recovery']=recovery
        restored.setdefault('agent_trace',[]).append(event)
        await conn.execute('''UPDATE research_sessions SET status='running',review_status=$3::jsonb,
            completed_at=NULL,updated_at=NOW() WHERE id=$1::uuid AND owner_id=$2::uuid''',sid,owner,dumps_json(review))
        await conn.execute('''UPDATE session_runtime_state SET state_snapshot_json=$2::jsonb,
            public_status='running',runtime_status='running',checkpoint_seq=checkpoint_seq+1,last_heartbeat_at=NOW()
            WHERE session_id=$1::uuid''',sid,dumps_json(restored))
    await get_sse_manager().publish(sid,'state_update',event)
    until=time.monotonic()+plan['delay_seconds']
    while time.monotonic()<until:
        check_execution()
        await asyncio.sleep(min(.25,max(0,until-time.monotonic())))
    check_execution()
    return {'session':root,'budget_state':budget,'status':'running','runtime_status':'running','review_status':review,
        'analysis_workflow':workflow,'agent_trace':[event],
        **({key:restored[key] for key in ('dag','plan_manifest','plan_history')} if plan['kind']=='discovery' else {})}
