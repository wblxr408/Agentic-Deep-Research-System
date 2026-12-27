"""Owner questions after an ordinary long report exhausts evidence-bound editing."""
from app.db.report_delivery import bound_long_report_revision
from app.disclosure import redact_text
from app.query_understanding import identity


def _passages(row, evidence):
    """Offer short literal context, never a verifier's reconstruction."""
    result = []
    seen = set()
    for excerpt in row.get('excerpts') or []:
        n = excerpt.get('citation_id')
        a, b = excerpt.get('start'), excerpt.get('end')
        if (type(n) is not int or n in seen or not 1 <= n <= len(evidence)
                or n not in row.get('citation_ids', []) or type(a) is not int or type(b) is not int):
            continue
        source = evidence[n - 1]
        content = source.get('content') or ''
        if (source.get('evidence_id') != excerpt.get('evidence_id') or not 0 <= a < b <= len(content)
                or content[a:b] != excerpt.get('quote') or redact_text(content[a:b]) != content[a:b]
                or (source.get('acquisition') or {}).get('coverage') == 'discovery_only'):
            continue
        result.append({'citation_id': n, 'quote': content[a:b][:360]})
        seen.add(n)
        if len(result) == 3:
            break
    return result


def evidence_question(state):
    review = state.get('review_status') or {}
    audit = review.get('final_report_audit') or {}
    root = state.get('session') or {}
    if (review.get('reason') != 'final_report_needs_revision' or audit.get('binding_error')
            or not bound_long_report_revision(state, review, audit, root, state.get('analysis_workflow') or {},
                                               owner_discussion=True)):
        return None
    numbers = {x['claim_id']: [str(i['claim_tuple']['raw']) for i in x['issues']]
               for x in (audit.get('numeric_audit') or {}).get('mismatched_claims', [])}
    items = []
    for row in audit.get('claims') or []:
        cid = row['claim_id']
        if not row.get('verification_required', True):
            continue
        if cid in numbers:
            reason = '引用的原文无法确认这些数值或年份，' + '、'.join(numbers[cid])
        elif row.get('status') in {'unsupported', 'unverifiable', 'contradicted', 'missing_citation', 'invalid_citation'}:
            reason = row.get('reason') or '缺少能直接支持这项表述的原文。'
        else:
            continue
        items.append({'claim_id': cid, 'text': redact_text(row['text'])[:800],
                      'reason': redact_text(reason)[:480],
                      'passages': _passages(row, state.get('collected_evidence') or [])})
    if not items:
        return None
    key = identity({'task': state.get('task_id'), 'execution': root['execution_id'],
                    'report': audit['report_sha256'], 'binding': review['report_binding'], 'items': items})
    return {'id': key, 'items': items,
            'question': f'现有原文还不足以支持以下 {len(items)} 项表述。你最想确认哪些条件或比较，想怎样继续？'}


def validate_discussion(state, discussion_id, execution_id):
    review = state.get('review_status') or {}
    saved = review.get('evidence_discussion') or {}
    if (not discussion_id or saved.get('id') != discussion_id
            or str(execution_id) != (state.get('session') or {}).get('execution_id')):
        raise ValueError('evidence_question_changed')
    current = evidence_question(state)
    if not current or current['id'] != discussion_id:
        raise ValueError('evidence_question_changed')
    return current
