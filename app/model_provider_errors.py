"""Classify provider billing rejections from authenticated SDK responses."""
from __future__ import annotations

from ast import literal_eval

from openai import APIStatusError


BILLING_CODES = frozenset({'insufficient_user_quota', 'insufficient_quota', 'insufficient_balance_error',
                          'billing_hard_limit_reached'})
BILLING_STOP = 'model_provider_billing_blocked'


def provider_error_details(error):
    if not isinstance(error, APIStatusError):
        return {}
    from app.disclosure import redact_text

    body = error.body
    fields = body.get('error', body) if isinstance(body, dict) else {}
    details = {'http_status': error.status_code}
    if isinstance(fields, dict):
        for field, limit in (('code', 160), ('type', 160), ('message', 1200)):
            value = fields.get(field)
            if isinstance(value, (str, int)):
                details[field] = redact_text(str(value))[:limit]
    return details


def billing_rejected(details):
    status = details.get('http_status')
    return status == 402 or (status in (403, 429) and isinstance(details.get('code'), str)
                             and details['code'] in BILLING_CODES)


def retained_billing_rejection(failure):
    details = failure.get('provider_error_details') or {'http_status': failure.get('provider_http_status')}
    if billing_rejected(details):
        return details
    # Older records held only the SDK's bounded serialized response. Interpret
    # the typed envelope, never a substring in a provider's human message.
    status = details.get('http_status')
    error_types = {403: 'PermissionDeniedError', 429: 'RateLimitError'}
    if status not in error_types or failure.get('error_type') != error_types[status]:
        return None
    message = failure.get('message') or ''
    prefix = f'Error code: {status} - '
    if not message.startswith(prefix) or len(message) > 1500:
        return None
    try:
        payload = literal_eval(message[len(prefix):])
    except (SyntaxError, ValueError, RecursionError):
        return None
    fields = payload.get('error', payload) if isinstance(payload, dict) else {}
    candidate = {'http_status': status, 'code': fields.get('code') if isinstance(fields, dict) else None}
    return candidate if billing_rejected(candidate) else None


def analysis_billing_rejection(workflow):
    if workflow.get('status') != 'paused' or workflow.get('stop_reason') != 'analysis_provider_unavailable':
        return None
    failures = (workflow.get('failed_attempts') or {}).get(workflow.get('active_phase')) or []
    details = (failures[-1].get('provider_error_details') or {}) if failures else {}
    return details if billing_rejected(details) else None
