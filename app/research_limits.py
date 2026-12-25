"""User-selected root limits and model-free advice; no execution authority."""
from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from math import ceil
import re
from uuid import UUID
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from app.query_targets import mask_affiliations, organization_question, university_subject


REVISION_LIMITS = {'max_total_tokens': 20_000_000, 'max_tool_calls': 256, 'max_wall_clock_seconds': 604800}
_LONG_RESEARCH = re.compile(
    r'(?:长程|长时间|长期|深度|深入)(?:的)?(?:调研|研究|调查)|长程任务|'
    r'\b(?:long[- ](?:running|horizon|term)|deep|in[- ]depth)\s+research\b', re.I)
_NOT_REQUESTED = re.compile(r'不要|无需|不用|不必|不需要|不进行|什么是|如何进行|例如|举例|'
                            r'\b(?:what is|without|do not|no|avoid)\b', re.I)
_ORGANIZATION_WORK = re.compile(
    r'调研|研究(?!院|所|生)|调查|技术路线|论文|成果|课题|团队|梳理|科研|进展|分析|'
    r'\b(?:research|publications?|projects?|investigate|analy[sz]e)\b', re.I)


def _extended_request(text):
    for clause in re.split(r'[，。！？；,;!?\n]', text):
        match = _LONG_RESEARCH.search(clause)
        if match and not _NOT_REQUESTED.search(clause[:match.start()]):
            return True
    return False


class ResearchLimits(BaseModel):
    model_config = ConfigDict(extra='forbid')
    max_total_tokens: int = Field(ge=4000, le=2_000_000, strict=True)
    max_tool_calls: int = Field(ge=1, le=256, strict=True)
    max_wall_clock_seconds: int = Field(ge=60, le=21600, strict=True)


class ContinuedResearchLimits(ResearchLimits):
    """Explicit owner grants may extend a retained task beyond initial presets."""
    max_total_tokens: int = Field(ge=4000, le=REVISION_LIMITS['max_total_tokens'], strict=True)
    max_wall_clock_seconds: int = Field(ge=60, le=REVISION_LIMITS['max_wall_clock_seconds'], strict=True)


class BudgetRevision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # Omission is invalid. Only an explicit null may remove a frozen ceiling.
    limits: ContinuedResearchLimits | None
    expected_revision: int = Field(ge=0, strict=True)
    execution_id: UUID
    request_id: UUID
    target_policy_version: Literal[4] | None = None


def limits_view(budget):
    if budget.get('unlimited') is True:
        return {key:None for key in ResearchLimits.model_fields}
    return {key:int(budget.get(key) or 0) for key in ResearchLimits.model_fields}


def recommend_limits(payload):
    """Initial configuration estimate; not a usage forecast or price quote."""
    from app.guardrails import get_research_budget
    from app.organization_purpose import DEFAULTS
    from app.query_scale import resolve_scope_contract
    from app.query_understanding import query_classification

    options = payload.get('query_options') or {}
    organization = payload.get('organization_research') or {}
    scope = organization.get('scope') or {}
    delivery = payload.get('delivery') or {}
    question = mask_affiliations(payload.get('query') or '')
    names, _ = university_subject(question)
    entities = max(1, len(scope.get('entities') or options.get('entities') or names))
    modules = organization.get('modules') or options.get('modules') or (
        DEFAULTS.get(organization.get('purpose') or options.get('purpose'), ())
        if organization or options.get('purpose') else ()
    )
    query_type, _ = query_classification(question, options.get('query_type'))
    scope_contract = resolve_scope_contract(payload)
    tier = scope_contract.tier
    depth = options.get('depth', 'auto')
    if depth == 'auto':
        depth = scope_contract.effective_depth
    is_pilot = tier == 'pilot'
    is_deep_web = tier == 'deep_web'
    selected_deep = (not is_pilot) and (depth == 'deep' or 'deep_dive' in modules or tier in ('comprehensive', 'deep_web'))
    organization_task = bool(organization or options.get('entities') or organization_question(question))
    research_text = question + '\n' + (options.get('additional_constraints') or '')
    extended = (not is_pilot) and depth != 'brief' and (_extended_request(research_text) or tier in ('comprehensive', 'deep_web'))
    organization_work = (not is_pilot) and depth != 'brief' and organization_task and bool(
        organization or _ORGANIZATION_WORK.search(research_text)
    )
    deep = selected_deep or extended or organization_work
    complex_task = (not is_pilot) and (deep or query_type == 'multi_hop' or entities > 1 or len(modules) >= 4)
    level = 'simple' if is_pilot else ('complex' if complex_task else 'simple' if depth == 'brief' else 'moderate')
    margin = {'simple': 35, 'moderate': 50, 'complex': 75}[level]
    illustrated = delivery.get('template', 'markdown-v1') != 'markdown-v1' or delivery.get('drawing_mode', 'builtin') != 'builtin'
    effective_length = payload.get('output_length') or scope_contract.effective_output_length
    if is_pilot and not payload.get('output_length'):
        effective_length = 'short'
    base = get_research_budget(effective_length)
    if is_pilot:
        work_cap = (
            scope_contract.target_works.max_works
            if scope_contract.target_works and scope_contract.target_works.max_works
            else scope_contract.max_sources
        )
        read_slots = max(2, min(8, int(work_cap or scope_contract.max_sources)))
        tokens = 14000 + read_slots * 5000 + len(modules) * 6000 + (12000 if illustrated else 0) + 12000
        calls = max(6, min(20, scope_contract.initial_search_limit * 2 + read_slots + 2))
        seconds = max(180, min(900, 150 + read_slots * 45 + (120 if illustrated else 0)))
        workload = {
            'scope_tier': 'pilot',
            'source_read_capacity': read_slots,
            'representative_reading_capacity': read_slots,
            'basis': 'pilot_bounded_scope_contract',
        }
    elif is_deep_web:
        target_discovered = max(120, min(400, int(getattr(scope_contract, 'target_discovered_urls', 260) or 260)))
        fetched_slots = max(45, min(140, int(getattr(scope_contract, 'target_fetched_pages', 85) or 85)))
        waves = max(3, min(5, int(getattr(scope_contract, 'crawl_waves', 4) or 4)))
        queries_per_wave = max(8, min(16, int(getattr(scope_contract, 'queries_per_wave', 14) or 14)))
        tokens = 240_000 + fetched_slots * 3_500 + len(modules) * 18_000 + (24_000 if illustrated else 0) + 90_000
        calls = max(96, min(220, waves * queries_per_wave + fetched_slots + 24))
        seconds = max(1800, min(5400, 360 + waves * 240 + fetched_slots * 18 + (240 if illustrated else 0)))
        workload = {
            'scope_tier': 'deep_web',
            'target_discovered_urls': target_discovered,
            'target_fetched_pages': fetched_slots,
            'crawl_waves': waves,
            'queries_per_wave': queries_per_wave,
            'source_read_capacity': fetched_slots,
            'basis': 'deep_web_multi_wave_scope_contract',
        }
    else:
        tokens = (12000 if depth == 'brief' else 28000) + 16000 * entities + 14000 * len(modules)
        if deep:
            tokens += 85000 + 18000 * entities
        if illustrated:
            tokens += 16000
        audit = 12000 if depth == 'brief' else 45000 if not modules else 18000 * len(modules)
        tokens += audit
        calls = 4 + entities * 4 + len(modules) * 2 + (12 if deep else 0)
        if tier == 'comprehensive':
            comp_waves = int(getattr(scope_contract, 'crawl_waves', 3) or 3)
            comp_qpw = int(getattr(scope_contract, 'queries_per_wave', 10) or 10)
            comp_fetched = int(getattr(scope_contract, 'target_fetched_pages', 45) or 45)
            calls = max(calls, min(120, comp_waves * comp_qpw + comp_fetched // 2))
        seconds = 180 + entities * 120 + len(modules) * 180 + (900 if deep else 0) + (180 if illustrated else 0)
        workload = None
        corpus = organization.get('corpus') or {}
        if deep and organization_task and corpus.get('collection_mode') != 'seeds_only':
            read_slots = min(24 if selected_deep else 12, max(4, scope_contract.max_sources))
            representative_count = max(4, min(20, entities))
            extraction_batches = ceil(read_slots / 4)
            analysis_calls = extraction_batches + max(0, len(modules) - 1) + 2 * ceil(representative_count / 2)
            collection_seconds = read_slots * 75 + 90
            analysis_seconds = analysis_calls * 75
            delivery_seconds = max(300, len(modules) * 90 + 180) + (60 if illustrated else 0)
            calls = max(calls, (read_slots + 3) * 3)
            seconds = max(seconds, 180 + collection_seconds + analysis_seconds + delivery_seconds)
            workload = {
                'source_read_capacity': read_slots,
                'representative_reading_capacity': representative_count,
                'estimated_analysis_calls': analysis_calls,
                'collection_seconds': collection_seconds,
                'analysis_seconds': analysis_seconds,
                'delivery_seconds': delivery_seconds,
                'basis': 'bounded_read_paths_stage_outputs_and_final_audit_not_a_service_latency_guarantee',
            }
    max_est_tokens = 1_400_000 if is_deep_web else 1_100_000
    max_est_calls = 220 if is_deep_web else 140
    estimated = {
        'max_total_tokens': min(max_est_tokens, ceil(tokens / 1000) * 1000),
        'max_tool_calls': min(max_est_calls, calls),
        'max_wall_clock_seconds': min(12000, ceil(seconds / 60) * 60),
    }
    ceilings = {'max_total_tokens': 2_000_000, 'max_tool_calls': 256, 'max_wall_clock_seconds': 21600}
    recommended = {
        key: min(ceilings[key], max(int(base[key]), ceil(value * (1 + margin / 100) / unit) * unit))
        for key, value, unit in [
            (key, value, 10000 if key == 'max_total_tokens' else 60 if key == 'max_wall_clock_seconds' else 1)
            for key, value in estimated.items()
        ]
    }
    recommended = ResearchLimits.model_validate(recommended).model_dump()
    defaults = recommended.copy() if (deep or is_pilot or is_deep_web) else limits_view(base)
    long_form = {key: max(value, recommended[key]) for key, value in limits_view(get_research_budget('long')).items()}
    return {
        'version': 'adrs-limit-advice-v2',
        'complexity': level,
        'headroom_percent': margin,
        'unlimited': payload.get('budget_limits') is None,
        'estimated': estimated,
        'recommended': recommended,
        'defaults': defaults,
        'long_form': long_form,
        'default_basis': 'scope_contract' if (is_pilot or is_deep_web) else ('workload' if deep else 'output_length'),
        'basis': {
            'entity_count': entities,
            'module_count': len(modules),
            'depth': depth,
            'scope_tier': tier,
            'max_sources': scope_contract.max_sources,
            'target_discovered_urls': getattr(scope_contract, 'target_discovered_urls', None),
            'target_fetched_pages': getattr(scope_contract, 'target_fetched_pages', None),
            'crawl_waves': getattr(scope_contract, 'crawl_waves', None),
            'illustrated': illustrated,
            'query_type': query_type,
            **({'workload': workload} if workload else {}),
        },
        'method': 'configuration_rules_no_model_call',
        'cost_usd': None,
    }


def selected_budget(base, limits, *, usage=None):
    budget=deepcopy(base)
    if limits is None:
        if budget.get('max_cost_usd') is not None:
            budget['manual_cost_limit_usd'] = budget['max_cost_usd']
        budget.update(unlimited=True, max_total_tokens=None, max_tool_calls=None,
                      max_wall_clock_seconds=None, max_cost_usd=None, budget_selection='unlimited')
        return budget
    if base.get('unlimited') is True:
        from app.guardrails import get_research_budget
        cost = budget.pop('manual_cost_limit_usd', None)
        if cost is None:
            cost = get_research_budget(base.get('budget_profile'))['max_cost_usd']
        budget['max_cost_usd'] = cost
    values=limits.model_dump() if isinstance(limits,ResearchLimits) else ResearchLimits.model_validate(limits).model_dump()
    # An owner revision sets cumulative ceilings. Reserving a percentage of
    # already-consumed work again can strand the entire new grant on v2/v3.
    usage = usage or {}
    tokens = max(0, values['max_total_tokens'] - usage.get('tokens', 0))
    seconds = max(0, values['max_wall_clock_seconds'] - usage.get('elapsed_seconds', 0))
    budget.update(values,unlimited=False,budget_policy_version=base.get('budget_policy_version',3),
        audit_token_reserve=int(tokens*.30),
        report_token_reserve=int(tokens*.10),
        audit_seconds_reserve=min(1200,int(seconds*.20)),
        budget_selection='explicit_user_limits')
    return budget


def _to_utc_naive(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def active_elapsed_seconds(state, budget, *, now=None) -> float | None:
    """Return active running seconds excluding queued/paused idle windows (WFL-06).

    Returns None for legacy budgets that do not yet track `active_elapsed_seconds`.
    """
    if not isinstance(budget, dict) or budget.get('active_elapsed_seconds') is None:
        return None
    now_dt = _to_utc_naive(now or datetime.now(UTC))
    base = max(0.0, float(budget.get('active_elapsed_seconds') or 0.0))
    status = (state or {}).get('status')
    segment_start = budget.get('segment_started_at')
    if status == 'running' and segment_start:
        try:
            started = _to_utc_naive(segment_start)
            if started <= now_dt:
                base += (now_dt - started).total_seconds()
        except (TypeError, ValueError):
            pass
    return base


def effective_research_start(created_at, state, budget, *, now, original_created_at=None):
    """Return a UTC-naive anchor for active wall-clock budget accounting (WFL-06).

    When `active_elapsed_seconds` is tracked on `budget`, pause and queue wait
    intervals do NOT burn `max_wall_clock_seconds`; the returned anchor equals
    `now - active_elapsed_seconds`. Legacy tasks fall back to earliest created_at.
    """
    try:
        now_dt = _to_utc_naive(now)
        active = active_elapsed_seconds(state, budget, now=now_dt)
        if active is not None:
            return now_dt - timedelta(seconds=active)
        elapsed = max(0, float((budget or {}).get('elapsed_wall_clock_seconds') or 0))
        start = now_dt - timedelta(seconds=elapsed)
        for value in (created_at, original_created_at, (state or {}).get('created_at'),
                      ((state or {}).get('session') or {}).get('created_at')):
            if value is None:
                continue
            candidate = _to_utc_naive(value)
            if candidate > now_dt:
                raise ValueError
            start = min(start, candidate)
        return start
    except (TypeError, ValueError, OverflowError):
        raise ValueError('budget_original_deadline_unavailable') from None


def _elapsed_seconds(created_at, state, budget):
    if not isinstance(created_at, datetime):
        raise ValueError('budget_original_deadline_unavailable')
    now = datetime.now(UTC).replace(tzinfo=None)
    return int((now - effective_research_start(created_at, state, budget, now=now)).total_seconds())


def dispatch_clock(created_at, payload, review):
    """Use the frozen execution's allowance, including an owner's revision."""
    state = payload.get('resume_state') or {}
    budget = (state.get('budget_state') or review.get('budget_state') or
              payload.get('initial_budget') or review.get('initial_budget') or {})
    now = datetime.now(UTC).replace(tzinfo=None)
    start = effective_research_start(created_at, state, budget, now=now,
                                     original_created_at=payload.get('original_created_at'))
    if budget.get('unlimited') is True:
        return start.isoformat(), None
    return start.isoformat(), int(budget.get('max_wall_clock_seconds') or 2700) - (now-start).total_seconds()


def _recoverable_timeout(row, state, budget, owner_id, session_id):
    if row['status'] != 'failed' or state.get('status') != 'failed' or row.get('durable_execution_active'):
        return False
    from app.db.execution_control import decoded
    session = state.get('session') or {}
    review = decoded(row['review_status'])
    failure = review.get('workflow_failure') or {}
    if (not row['execution_id'] or failure.get('category') != 'execution_deadline_expired'
            or failure.get('execution_id') != str(row['execution_id'])
            or str(session.get('execution_id')) != str(row['execution_id'])
            or str(session.get('owner_id')) != str(owner_id)
            or str(session.get('session_id')) != str(session_id) or str(state.get('task_id')) != str(session_id)
            or any(budget.get(key) for key in ('inflight_model_requests', 'reserved_inflight_tokens',
                                               'reserved_inflight_tool_calls'))):
        return False
    from app.research_interruption import budget_checkpoint_node
    return bool(budget_checkpoint_node({**state, 'budget_state': budget, 'review_status': review}))


async def read_budget(conn, session_id, owner_id, *, locked=False):
    from app.db.execution_control import decoded,task_budget,receipt_budget
    row=await conn.fetchrow('''SELECT s.status,s.execution_id,s.created_at,s.request_payload,
        s.review_status,s.total_tokens,s.total_cost_usd,r.state_snapshot_json,r.checkpoint_seq,
        EXISTS(SELECT 1 FROM research_execution_jobs j WHERE j.execution_id=s.execution_id
            AND j.session_id=s.id AND j.owner_id=s.owner_id
            AND j.status='running' AND j.lease_until>NOW()) AS durable_execution_active
        FROM research_sessions s JOIN session_runtime_state r ON r.session_id=s.id
        WHERE s.id=$1::uuid AND s.owner_id=$2::uuid'''+(' FOR UPDATE OF s,r' if locked else ''),str(session_id),str(owner_id))
    if not row:raise ValueError('budget_task_not_found')
    state=deepcopy(decoded(row['state_snapshot_json']))
    budget=await receipt_budget(conn,session_id,owner_id,task_budget(row))
    advice=recommend_limits(decoded(row['request_payload']))
    # Stored tasks predate the new default. Only a frozen flag can uncap them.
    unlimited = advice['unlimited'] = budget.get('unlimited') is True
    elapsed = _elapsed_seconds(row['created_at'], state, budget)
    # A continuation is a cumulative allowance. Account for already settled
    # work before estimating the room for additional collection and review.
    used = {'max_total_tokens': int(budget.get('used_total_tokens') or 0),
            'max_tool_calls': int(budget.get('used_tool_calls') or 0),
            'max_wall_clock_seconds': elapsed}
    for key, value in used.items():
        room = advice['recommended'][key]
        if key == 'max_wall_clock_seconds':
            # Leave a usable window for renewed collection and final review.
            room = max(1800, room)
        total = max(int(budget.get(key) or 0), value + room)
        unit = 60 if key == 'max_wall_clock_seconds' else 1000 if key == 'max_total_tokens' else 1
        advice['recommended'][key] = min(REVISION_LIMITS[key], ceil(total / unit) * unit)
    view={'session_id':str(session_id),'execution_id':str(row['execution_id']),
          'status':row['status'],'revision':int(budget.get('budget_revision') or 0),'unlimited':unlimited,
          'limits':advice['recommended'].copy() if unlimited else limits_view(budget),
          'revision_limits':REVISION_LIMITS.copy(),
          'budget_recovery_available':_recoverable_timeout(row,state,budget,owner_id,session_id),
          'budget_policy_version':budget.get('budget_policy_version',1),
          'usage':{'tokens':int(budget.get('used_total_tokens') or 0),'tool_calls':int(budget.get('used_tool_calls') or 0),
                   'elapsed_seconds':elapsed},'advice':advice,
          'adjustments':budget.get('budget_adjustments') or []}
    return row,state,budget,view


async def revise_budget(conn,session_id,owner_id,request):
    from app.db.execution_control import decoded,persist_receipt_budget
    from app.db.json import dumps_json
    await conn.execute("SELECT set_config('lock_timeout','3000',true)")
    row,state,budget,view=await read_budget(conn,session_id,owner_id,locked=True)
    history=list(budget.get('budget_adjustments') or [])
    values=request.limits.model_dump() if request.limits is not None else None
    unlimited = values is None
    for event in history:
        if event['request_id']==str(request.request_id):
            if (event['limits']!=values or event['execution_id']!=str(request.execution_id)
                    or event['previous_revision']!=request.expected_revision
                    or event.get('requested_policy_version')!=request.target_policy_version):
                raise ValueError('budget_request_conflict')
            return {**view,'replayed':True}
    review=deepcopy(decoded(row['review_status']))
    failure=review.get('workflow_failure') or {}
    storage_recovery=bool(row['status']=='failed' and state.get('status')=='failed'
        and failure.get('execution_id')==str(row['execution_id'])
        and failure.get('error_type')=='ValueError'
        and failure.get('message') in {'report_history_payload_limit','report_history_version_limit_64'}
        and state.get('final_report') and (state.get('analysis_workflow') or {}).get('status')=='completed')
    completed_revision=row['status']=='completed' and state.get('status')=='completed'
    expired_revision = view['budget_recovery_available']
    if not completed_revision and not expired_revision and (row['status']!='paused' or state.get('status')!='paused'):
        if not storage_recovery:raise ValueError('budget_pause_required')
        saved=await conn.fetchrow('''SELECT report_id,payload FROM research_report_versions
            WHERE session_id=$1::uuid AND owner_id=$2::uuid AND payload->>'kind'='report'
            AND payload->>'report'=$3 ORDER BY sequence DESC LIMIT 1''',str(session_id),str(owner_id),state['final_report'])
        if not saved:raise ValueError('budget_storage_checkpoint_unavailable')
        from app.db.report_delivery import report_binding
        # Recover the last actually saved draft, not the lost paid revision.
        review.update(reason='final_report_needs_revision',runtime_status='report_paused',
            report_binding=report_binding(state),output_stage='report',report_payload_kind='report',
            storage_recovery={'report_id':saved['report_id'],'lost_revision_recovered':False,
                'failure':failure,'usage_refunded':False})
        state.update(status='paused',runtime_status='report_paused')
        state.setdefault('session',{})['status']='paused'
    session=state.get('session') or {}
    if (str(row['execution_id'])!=str(request.execution_id) or
            str(session.get('execution_id'))!=str(request.execution_id) or
            str(session.get('owner_id'))!=str(owner_id) or str(state.get('task_id'))!=str(session_id) or
            str(session.get('session_id'))!=str(session_id)):
        raise ValueError('budget_execution_changed')
    if view['revision']!=request.expected_revision:raise ValueError('budget_revision_changed')
    if (budget.get('inflight_model_requests') or budget.get('reserved_inflight_tokens') or
            budget.get('reserved_inflight_tool_calls')):raise ValueError('budget_requests_inflight')
    if not unlimited and (view['usage']['tokens'] >= REVISION_LIMITS['max_total_tokens'] or
            view['usage']['tool_calls'] > REVISION_LIMITS['max_tool_calls'] or
            view['usage']['elapsed_seconds'] >= REVISION_LIMITS['max_wall_clock_seconds']):
        raise ValueError('budget_new_research_required')
    if not unlimited and (values['max_total_tokens']<=view['usage']['tokens'] or values['max_tool_calls']<view['usage']['tool_calls'] or
            values['max_wall_clock_seconds']<=view['usage']['elapsed_seconds']):
        raise ValueError('budget_below_used_allowance')
    event={'revision':view['revision']+1,'previous_revision':view['revision'],'request_id':str(request.request_id),
           'execution_id':str(request.execution_id),'owner_id':str(owner_id),'at':datetime.now(UTC).isoformat(),
           'previous_unlimited':view['unlimited'],'unlimited':unlimited,
           'previous_limits':None if view['unlimited'] else view['limits'],'limits':values,'usage_at_revision':view['usage'],
           'previous_policy_version':budget.get('budget_policy_version',1),
           'requested_policy_version':request.target_policy_version,
           'previous_stop_reason':failure.get('category') if expired_revision else review.get('reason'),
           'authority':'explicit_owner_budget_revision'}
    budget=selected_budget(budget,request.limits,usage=view['usage'])
    if (view['unlimited'] and not unlimited and budget.get('max_cost_usd') is not None
            and float(budget.get('used_cost_usd') or 0) >= float(budget['max_cost_usd'])):
        raise ValueError('budget_below_used_allowance')
    if request.target_policy_version is not None:
        budget['budget_policy_version']=request.target_policy_version
    budget.update(budget_revision=event['revision'],budget_adjustments=[*history,event],
                  elapsed_wall_clock_seconds=view['usage']['elapsed_seconds'])
    # Clearing an explicit root ceiling cannot clear a provider or receipt guard.
    resettable={'token_limit','tool_call_limit','wall_clock_limit','final_audit_budget_exhausted','model_time_reservation_exhausted',
        'token_budget_exhausted','tool_budget_exhausted','time_budget_exhausted',
        'model_token_budget_exhausted','model_time_budget_exhausted','execution_deadline_expired'}
    if unlimited:
        resettable.add('cost_limit')
    for field in ('hard_stop_reason','model_stop_reason'):
        if budget.get(field) in resettable:budget[field]=None
    # A budget change can expose the existing unfinished-audit continuation;
    # it never approves claims or resets that continuation's attempt counter.
    if (not expired_revision and review.get('reason')=='final_audit_budget_exhausted' and
            (review.get('final_report_audit') or {}).get('audit_incomplete')):
        review.update(reason='final_audit_incomplete',runtime_status='report_paused')
        state['runtime_status']='report_paused'
    state.update(budget_state=budget,review_status={**review,'budget_state':budget})
    retained_status = row['status'] if completed_revision or expired_revision else 'paused'
    await conn.execute('''UPDATE research_sessions SET review_status=$3::jsonb,status=$4,updated_at=NOW()
        WHERE id=$1::uuid AND owner_id=$2::uuid''',str(session_id),str(owner_id),dumps_json(state['review_status']),retained_status)
    await conn.execute('''UPDATE session_runtime_state SET state_snapshot_json=$2::jsonb,
        runtime_status=$3,public_status=$4,checkpoint_seq=checkpoint_seq+1 WHERE session_id=$1::uuid''',
        str(session_id),dumps_json(state),state.get('runtime_status','analysis_paused'),retained_status)
    await persist_receipt_budget(conn,session_id,owner_id,budget)
    await conn.execute('''UPDATE session_budget_state SET max_total_tokens=$2,max_tool_calls=$3,
        max_wall_clock_seconds=$4,max_cost_usd=$5 WHERE session_id=$1::uuid''',str(session_id),budget['max_total_tokens'],
        budget['max_tool_calls'],budget['max_wall_clock_seconds'],budget.get('max_cost_usd'))
    view['advice']['unlimited'] = unlimited
    return {**view,'status':retained_status,'revision':event['revision'],'unlimited':unlimited,
        'limits':view['advice']['recommended'].copy() if unlimited else values,'adjustments':[*history,event],'replayed':False,
        'budget_policy_version':budget['budget_policy_version']}
