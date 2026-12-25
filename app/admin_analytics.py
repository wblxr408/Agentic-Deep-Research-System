"""Read-only, content-free administrator metric projection.

Root counters, observed request receipts and source operations remain separate.
No provider calls, quota writes or private-content projection happen here.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
import math
from zoneinfo import ZoneInfo

from app.runtime_accounting import observed_latency

ZONE=ZoneInfo('Asia/Shanghai')


def metric_number(value):
    return float(value) if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0 else 0


def window_bounds(start:date|None,end:date|None,days:int=7):
    end=end or datetime.now(ZONE).date()
    start=start or end-timedelta(days=days-1)
    if start>end or (end-start).days>365:
        raise ValueError('invalid_analytics_date_range')
    return datetime.combine(start,time.min,ZONE).astimezone(UTC),datetime.combine(end+timedelta(days=1),time.min,ZONE).astimezone(UTC)


def unique(rows):
    result={}
    for index,row in enumerate(rows):
        key=row.get('id') or f'legacy:{index}'
        # A settled receipt is more informative than its admission snapshot.
        old=result.get(key)
        if old is None or old.get('status')=='inflight' or row.get('status') in {'settled','completed','success'}:
            result[key]=row
    return list(result.values())


def ratio(numerator,denominator):
    return round(numerator/denominator*100,2) if denominator else None


def distribution(rows,key):
    return dict(Counter(str(row.get(key) or 'unrecorded') for row in rows))


def request_groups(rows,key):
    groups=defaultdict(list)
    for row in rows:groups[str(row.get(key) or 'unrecorded')].append(row)
    result=[]
    for name,values in groups.items():
        closed=[r for r in values if r.get('status')!='inflight']
        success=sum(r.get('status') in {'settled','completed','success','done'} for r in closed)
        known=[r for r in closed if r.get('cost_known') is True]
        result.append({'name':name,'calls':len(values),'success':success,'closed_calls':len(closed),
            'success_rate':ratio(success,len(closed)),'tokens':int(sum(metric_number(r.get('tokens')) for r in closed)),
            'known_cost_usd':round(sum(metric_number(r.get('cost_usd')) for r in known),6),
            'unknown_cost_calls':len(closed)-len(known),'latency':observed_latency(values)})
    return sorted(result,key=lambda r:(-r['calls'],r['name']))


def summarize(roots,models,tools,users=(),documents=(),methods=None,window=None):
    roots=unique(roots);models=unique(models);tools=unique(tools)
    statuses=distribution(roots,'status');finished=statuses.get('completed',0)
    closed_models=[r for r in models if r.get('status')!='inflight']
    closed_tools=[r for r in tools if r.get('status')!='inflight']
    known=[r for r in closed_models+closed_tools if r.get('cost_known') is True]
    active_owners={r.get('owner_id') for r in roots+models+tools if r.get('owner_id')}
    usage={'model_calls':len(models),'tool_calls':len(tools),
        'settled_tokens':int(sum(metric_number(r.get('tokens')) for r in closed_models)),
        'provider_reported_tokens':int(sum(metric_number(r.get('reported_tokens')) for r in closed_models)),
        'estimated_calls':sum(r.get('estimated') is True for r in closed_models),
        'reserved_tokens':int(sum(metric_number(r.get('reserved_tokens')) for r in models if r.get('status')=='inflight')),
        'inflight_calls':sum(r.get('status')=='inflight' for r in models),
        'known_cost_usd':round(sum(metric_number(r.get('cost_usd')) for r in known),6),
        'unknown_cost_calls':len(closed_models)+len(closed_tools)-len(known),
        'costed_calls':len(known),'observed_closed_calls':len(closed_models)+len(closed_tools),
        'model_latency':observed_latency(models),'tool_latency':observed_latency(tools),
        'cache_read_tokens':int(sum(metric_number(r.get('cache_read_tokens')) for r in closed_models)),
        'cache_write_tokens':int(sum(metric_number(r.get('cache_write_tokens')) for r in closed_models)),
        'cache_observed_calls':sum(r.get('cache_breakdown_complete') is True for r in closed_models)}
    quality={key:distribution(roots,f'{key}_status') for key in ('audit','reader','surface')}
    quality.update(required_claims=int(sum(metric_number(r.get('required_claims')) for r in roots)),
        supported_claims=int(sum(metric_number(r.get('supported_claims')) for r in roots)),
        exempt_claims=int(sum(metric_number(r.get('exempt_claims')) for r in roots)),
        audited_tasks=sum(r.get('audit_status') not in {None,'unrecorded'} for r in roots),
        repeated_revision_tasks=sum(metric_number(r.get('revision_events'))>1 for r in roots),
        revision_events=int(sum(metric_number(r.get('revision_events')) for r in roots)),
        replan_events=int(sum(metric_number(r.get('replan_events')) for r in roots)),
        evidence_events=int(sum(metric_number(r.get('evidence_events')) for r in roots)),
        recovery_events=int(sum(metric_number(r.get('recovery_events')) for r in roots)),
        structure_retry_events=int(sum(metric_number(r.get('structure_retry_events')) for r in roots)),
        first_pass_rate=None,new_issue_count=None,resolved_issue_count=None,
        contracts=distribution([r for r in roots if r.get('audit_contract')],'audit_contract'))
    quality['support_rate']=ratio(quality['supported_claims'],quality['required_claims'])
    timeline=defaultdict(lambda:{'tasks':0,'completed':0,'tokens':0,'model_calls':0,'tool_calls':0,'known_cost_usd':0.})
    for rows,kind in ((roots,'root'),(models,'model'),(tools,'tool')):
        for row in rows:
            stamp=row.get('created_at') if kind=='root' else row.get('at')
            if not stamp:continue
            if isinstance(stamp,str):
                try:stamp=datetime.fromisoformat(stamp.replace('Z','+00:00'))
                except ValueError:continue
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=UTC)
            day=stamp.astimezone(ZONE).date().isoformat();point=timeline[day]
            if kind=='root':
                point['tasks']+=1;point['completed']+=row.get('status')=='completed'
            else:
                point[f'{kind}_calls']+=1
                if row.get('status')!='inflight':
                    point['tokens']+=int(metric_number(row.get('tokens'))) if kind=='model' else 0
                    if row.get('cost_known') is True:point['known_cost_usd']+=metric_number(row.get('cost_usd'))
    if window:
        day=date.fromisoformat(window['start']);end=date.fromisoformat(window['end'])
        while day<=end:
            timeline[day.isoformat()];day+=timedelta(days=1)
    user_rows=[];new_users=0
    for user in users:
        registered=user.get('created_at')
        if window and registered:
            if isinstance(registered,str):registered=datetime.fromisoformat(registered.replace('Z','+00:00'))
            if registered.tzinfo is None:registered=registered.replace(tzinfo=UTC)
            new_users+=window['start']<=registered.astimezone(ZONE).date().isoformat()<=window['end']
        owner=user['id'];owned=[r for r in roots if r.get('owner_id')==owner]
        calls=[r for r in models if r.get('owner_id')==owner]
        user_rows.append({'id':owner,'username':user.get('username',''),'role':user.get('role','user'),
            'is_active':user.get('is_active',True),'created_at':user.get('created_at'),
            'tasks':len(owned),'completed':sum(r.get('status')=='completed' for r in owned),
            'used_tokens':int(sum(metric_number(r.get('used_tokens')) for r in owned)),
            'model_calls':len(calls),'research_active':owner in active_owners})
    sources=list(documents)
    return {'schema_version':'adrs-admin-analytics-v1','window':window,
        'overview':{'tasks':len(roots),'completed':finished,'running':statuses.get('running',0),
            'paused':statuses.get('paused',0),'failed':statuses.get('failed',0),'canceled':statuses.get('canceled',0),
            'completion_rate':ratio(finished,len(roots)),'users':len(users),'new_users':new_users,'research_active_users':len(active_owners),
            'used_tokens':int(sum(metric_number(r.get('used_tokens')) for r in roots)),
            'unlimited_tasks':sum(r.get('unlimited') is True for r in roots),
            'token_allowance':int(sum(metric_number(r.get('max_tokens')) for r in roots)),
            'tool_requests':int(sum(metric_number(r.get('used_tools')) for r in roots)),
            'elapsed_seconds':int(sum(metric_number(r.get('elapsed_seconds')) for r in roots)),
            'stalled_tasks':sum(r.get('status')=='running' and metric_number(r.get('stale_seconds'))>900 for r in roots)},
        'statuses':statuses,'stages':distribution(roots,'current_stage'),
        'stop_reasons':distribution([r for r in roots if r.get('stop_reason')],'stop_reason'),
        'usage':usage,'models':request_groups(models,'model'),'providers':request_groups(models,'provider'),
        'model_stages':request_groups(models,'stage'),'tools':request_groups(tools,'tool_name'),
        'model_statuses':distribution(models,'status'),'tool_errors':distribution([r for r in tools if r.get('error_category')],'error_category'),
        'quality':quality,'users':sorted(user_rows,key=lambda r:(-r['tasks'],-r['used_tokens'],r['username'])),
        'trend':[{'date':day,**values,'known_cost_usd':round(values['known_cost_usd'],6)} for day,values in sorted(timeline.items())],
        'documents':{'total':len(sources),'statuses':distribution(sources,'status'),'types':distribution(sources,'source_type'),
            'chunks':int(sum(metric_number(r.get('chunks')) for r in sources)),
            'referenced':sum(metric_number(r.get('references'))>0 for r in sources)},
        'methods':methods or {},'coverage':{'model_receipts':len(models),'tool_receipts':len(tools),
            'cost_known_rate':ratio(len(known),len(closed_models)+len(closed_tools)),
            'audit_coverage_rate':ratio(quality['audited_tasks'],len(roots)),
            'receipt_time_semantics':'last_durable_receipt_update','task_time_semantics':'root_creation_cohort',
            'issue_change_history':'not_recorded','online_users':'not_measured'}}
