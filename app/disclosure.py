"""Disclosure projections leave original owner-bound evidence identities intact."""
from __future__ import annotations

import logging
from functools import lru_cache
import re
import traceback

from app.data_governance import SECRET_PATTERN,scrub_urls,sensitive_url

VERSION='adrs-disclosure-v1'
REDACTED='[access credential redacted]'
SECRET_FIELDS={'api_key','apikey','access_token','refresh_token','id_token','session_token','client_secret','password','passwd','authorization',
    'private_key','fallback_api_key','secret','x-amz-signature','x-amz-security-token','x-goog-signature'}
NORMALIZED_SECRET_FIELDS={name.replace('-','_') for name in SECRET_FIELDS}
PRIVATE_KEY=re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\Z)')
ASSIGNMENT=re.compile(r'''(?ix)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|session[_-]?token|client_secret|password|passwd|authorization)["']?\s*[:=]\s*)
    (["'])([^"'\r\n]+)\2''')


def redact_text(value, *, redact_pii: bool = False):
    if not isinstance(value,str):return value
    from app.security.dlp import check_masleak, redact_text as dlp_redact_text
    leak = check_masleak(value)
    if leak["leaked"]:
        return "[internal_prompt_disclosure_blocked]"
    value=PRIVATE_KEY.sub(REDACTED,value)
    value=SECRET_PATTERN.sub(REDACTED,scrub_urls(value))
    value=dlp_redact_text(value, redact_pii=redact_pii, check_prompt_leak=False) or ""
    def assignment(match):
        sample=match[3].strip()
        if sample.startswith(('<','${','[redacted]','[access credential redacted]','[REDACTED_')) or sample.upper().startswith('YOUR_'):
            return match[0]
        return match[1]+match[2]+REDACTED+match[2]
    return ASSIGNMENT.sub(assignment,value)


def projection(value,*,depth=0):
    return _project(value,depth,redact_text)


def _project(value,depth,redact):
    if depth>60:return '[disclosure nesting limit]'
    if isinstance(value,str):return redact(value)
    if isinstance(value,(list,tuple)):return [_project(item,depth+1,redact) for item in value]
    if not isinstance(value,dict):return value
    result={}
    for key,item in value.items():
        normalized=str(key).casefold().replace('-','_')
        if normalized in NORMALIZED_SECRET_FIELDS and isinstance(item,str) and item:
            result[key]=REDACTED
        elif normalized in {'token','signature','sig','session_token'} and isinstance(item,str) and len(item)>12:
            result[key]=REDACTED
        elif normalized in {'source_url','url'} and isinstance(item,str) and item.startswith(('https://','http://')) and sensitive_url(item):
            # Do not make a redacted capability URL appear to be a working public citation.
            result[key]=''
        else:result[key]=_project(item,depth+1,redact)
    return result


def ensure_report_disclosure(report):
    from app.llm_budget import TokenBudgetExceeded
    if redact_text(report)!=report:raise TokenBudgetExceeded('report_disclosure_requires_revision')


def research_result_projection(result):
    """Apply disclosure before granting delivery of the exact report and surfaces."""
    # A section, citation and audit may repeat identical excerpts many times.
    # Share immutable text results only within this projection. Field-specific
    # rules still run for every key, and every output container is independent.
    cached = lru_cache(maxsize=8192, typed=True)(redact_text)
    try:
        safe = _project(result, 0, cached)
    finally:
        cached.cache_clear()
    body_changed=safe.get('report')!=result.get('report')
    view=safe.get('delivery_view')
    organization=safe.get('organization_result') or {}
    disclosure={'version':VERSION,'report_redacted':body_changed,'requires_reaudit':body_changed}
    safe['disclosure']=disclosure
    surface_changed=False
    if view is not None and (organization.get('module_report') or {}).get('surface_review_policy'):
        from app.report_surface_review import POLICY,surface_binding
        if organization['module_report']['surface_review_policy']==POLICY:
            def displayed_binding(delivery):
                return surface_binding(delivery['charts'],delivery.get('source_media'),delivery.get('visual_requirements'))
            surface_changed=displayed_binding(result['delivery_view'])!=displayed_binding(view)
            disclosure['surface_redacted']=surface_changed
    if not body_changed and not surface_changed:
        return safe
    disclosure['requires_reaudit']=True
    audit={**(safe.get('report_audit') or {}),'needs_review':True,'disclosure_requires_revision':True}
    if surface_changed:
        def invalidate(review):
            return {**(review or {}),'passed':False,'status':'disclosure_requires_revision'}
        audit['surface_review']=invalidate(audit.get('surface_review'))
        if organization.get('surface_review'):
            organization['surface_review']=invalidate(organization['surface_review'])
        # Existing image renditions contain the old chart labels; the draft
        # can still render the redacted descriptor and unaffected assets.
        changed_charts=set()
        for old,chart in zip(result['delivery_view']['charts'],view['charts']):
            if surface_binding([old],None)!=surface_binding([chart],None):
                changed_charts.add(chart['chart_id'])
                chart.pop('rendered_assets',None)
        rendering=organization.get('chart_rendering') or {}
        if changed_charts and 'assets' in rendering:
            rendering['assets']=[asset for asset in rendering['assets']
                                 if asset.get('source_chart_id') not in changed_charts]
    safe['report_audit']=audit
    if view is None:
        safe['delivery_view']={'delivery_complete':False}
    else:
        view.update(delivery_complete=False,review_status='draft_needs_review',audit=audit)
        from app.query_understanding import identity
        view.pop('artifact_id',None)
        view['artifact_id']=identity({'view':view,'report':safe.get('report')})
    return safe


def report_history_projection(payload):
    safe=projection(payload)
    changed=safe.get('report')!=payload.get('report')
    if changed and safe.get('kind')=='report':
        safe['status']='saved_draft'
        safe['audit']={**(safe.get('audit') or {}),'needs_review':True,'disclosure_requires_revision':True}
    safe['disclosure']={**(safe.get('disclosure') or {}),'version':VERSION,
        'redacted':changed or bool((safe.get('disclosure') or {}).get('redacted')),
        'requires_reaudit':changed or bool((safe.get('disclosure') or {}).get('requires_reaudit'))}
    return safe


def install_log_redaction():
    previous=logging.getLogRecordFactory()
    if getattr(previous,'adrs_disclosure',False):return
    def factory(*args,**kwargs):
        record=previous(*args,**kwargs)
        try:
            if isinstance(record.msg,dict):record.msg=projection(record.msg)
            if record.name=='uvicorn.access' and isinstance(record.args,tuple) and len(record.args)==5:
                # Uvicorn's AccessFormatter unpacks these five typed arguments.
                # Redact their content without destroying its formatting contract.
                record.msg=redact_text(str(record.msg))
                record.args=tuple(projection(value) for value in record.args)
            else:
                record.msg=redact_text(record.getMessage());record.args=()
            if record.exc_info:
                record.exc_text=redact_text(''.join(traceback.format_exception(*record.exc_info)))
                record.exc_info=None
            elif record.exc_text:record.exc_text=redact_text(record.exc_text)
        except (TypeError,ValueError):
            record.msg='[log formatting unavailable]';record.args=();record.exc_info=None;record.exc_text=None
        return record
    factory.adrs_disclosure=True
    logging.setLogRecordFactory(factory)


def structured_log_projection(logger,method,event):
    return projection(event)
