"""Publication events from accepted records, retaining date precision and proofs."""
from __future__ import annotations

from copy import deepcopy
from datetime import date

POLICY='adrs-source-publication-events-v1'
MULTI_EVENT_POLICY='adrs-source-multi-events-v1'
PANEL_SIZE=8
EVENT_CATEGORIES={
    'publication':'发表',
    'preprint_version':'预印本版本',
    'release':'版本发布',
    'deployment':'系统部署',
    'collaboration':'正式合作',
    'open_source_release':'开源/数据发布',
}


def date_label(lower,upper,precision):
    start,end=date.fromisoformat(lower),date.fromisoformat(upper)
    if start>end:raise ValueError('event_date_bounds_reversed')
    if precision=='year' and start.year==end.year:return str(start.year)+'（年精度）'
    if precision=='month' and (start.year,start.month)==(end.year,end.month):return start.isoformat()[:7]+'（月精度）'
    if precision=='day' and start==end:return start.isoformat()
    raise ValueError('event_date_precision_invalid')


def build_timeline(findings,citations,used):
    """Select cited works; date-only sources become explicit chart citations."""
    refs={row.get('locator',{}).get('evidence_id'):row['citation_id'] for row in citations
        if isinstance(row.get('locator'),dict) and row.get('citation_id')}
    metadata=findings.get('publication_metadata') or {}
    cards={row['output_id']:row for row in (findings.get('technical_reading') or {}).get('cards',[])}
    events=[];missing=[];required=[]
    for output in (findings.get('scope_result') or {}).get('outputs',[]):
        meta=metadata.get(output['output_id']) or {};binding=meta.get('publication_event') or {}
        # A catalog record is not a request to illustrate uncited material.
        if not any(refs.get(key) in used for key in meta.get('evidence_ids',[])):continue
        required.append(output['output_id'])
        if binding.get('policy')!=POLICY:
            missing.append({'output_id':output['output_id'],'reason':'publication_event_proof_unavailable'});continue
        proofs=[binding['title_proof'],*binding['date_proofs']]
        if not all(refs.get(proof['evidence_id']) for proof in proofs):
            missing.append({'output_id':output['output_id'],'reason':'publication_event_citation_unavailable'});continue
        lower,upper=output['published_on'],output.get('published_until') or output['published_on']
        if (binding['title']!=output['title'] or binding['lower']!=lower or binding['upper']!=upper
                or binding['precision']!=output['date_precision']):
            missing.append({'output_id':output['output_id'],'reason':'publication_event_record_changed'});continue
        detail=(cards.get(output['output_id'],{}).get('fields') or {}).get('mechanism') or {}
        detail_proofs=detail.get('proofs') or []
        detail_text=detail.get('text') if detail_proofs and all(refs.get(p['evidence_id']) for p in detail_proofs) else ''
        event={'event_id':output['output_id'],'label':output['title'],'lower':lower,'upper':upper,
            'precision':output['date_precision'],'date_label':date_label(lower,upper,output['date_precision']),
            'date_basis':binding['basis'],'date_kind':'preprint_version' if 'preprint_version' in binding['basis'] else 'publication',
            'date_binding':deepcopy(binding),'detail':detail_text or '',
            'detail_proofs':deepcopy(detail_proofs) if detail_text else [],
            'citation_ids':list(dict.fromkeys(refs[p['evidence_id']] for p in
                [*proofs,*(detail_proofs if detail_text else [])]))}
        events.append(event)
    events.sort(key=lambda row:(row['lower'],row['upper'],row['event_id']))
    if not events:return None,missing
    return {'chart_id':'publication_events','title':('已引用成果的发表与机制时间轴'
            if any(event['detail'] for event in events) else '已引用成果的发表时间轴'),'module':'evolution',
        'kind':'timeline','unit_label':'发表事件（保留原日期精度）','events':events,'event_policy':POLICY,
        'total_events':len(events),'missing_events':missing,'required_event_ids':required,
        'citation_ids':list(dict.fromkeys(ref for row in events for ref in row['citation_ids'])),
        'note':'按日期区间排列已引用成果，重叠区间不确定先后；预印本版本日期不作为首次发布。'
            '横线表示日期精度范围，未连接事件；先后不证明继承、因果或技术成熟度。'},missing


def validate_event(event,findings,evidence,citation_evidence):
    """Bind rendered dates to accepted work metadata and actual retained spans."""
    output=next((row for row in (findings.get('scope_result') or {}).get('outputs',[])
        if row['output_id']==event['event_id']),None)
    binding=((findings.get('publication_metadata') or {}).get(event['event_id']) or {}).get('publication_event')
    if not output or not binding or binding.get('policy')!=POLICY or event.get('date_binding')!=binding:
        raise ValueError('publication_event_binding_changed')
    if (event['label']!=output['title'] or event['lower']!=output['published_on']
            or event['upper']!=(output.get('published_until') or output['published_on'])
            or event['precision']!=output['date_precision'] or event['date_basis']!=binding['basis']
            or binding['lower']!=event['lower'] or binding['upper']!=event['upper']
            or binding['precision']!=event['precision'] or binding['title']!=event['label']
            or event['date_label']!=date_label(event['lower'],event['upper'],event['precision'])):
        raise ValueError('publication_event_record_changed')
    expected_kind='preprint_version' if 'preprint_version' in binding['basis'] else 'publication'
    if event['date_kind']!=expected_kind:raise ValueError('publication_event_date_kind_changed')
    proofs=[binding['title_proof'],*binding['date_proofs']]
    if not binding['date_proofs']:raise ValueError('publication_event_date_proof_missing')
    if event.get('detail'):
        card=next((row for row in (findings.get('technical_reading') or {}).get('cards',[])
            if row['output_id']==event['event_id']),{})
        field=(card.get('fields') or {}).get('mechanism') or {}
        if event['detail']!=field.get('text') or event.get('detail_proofs')!=field.get('proofs'):
            raise ValueError('publication_event_mechanism_changed')
        proofs+=event['detail_proofs']
    retained=set()
    for proof in proofs:
        source=evidence.get(proof['evidence_id']);start,end=proof.get('start'),proof.get('end')
        if (not source or type(start) is not int or type(end) is not int
                or not 0<=start<end<=len(source.content) or source.content[start:end]!=proof.get('quote')
                or source.source_url!=proof.get('source_url')
                or (source.acquisition or {}).get('coverage')=='discovery_only'):
            raise ValueError('publication_event_source_span_changed')
        retained.add(proof['evidence_id'])
    if {citation_evidence.get(ref) for ref in event['citation_ids']}!=retained:
        raise ValueError('publication_event_citations_changed')


def build_multi_event_timeline(findings, citations, used, extra_events=None):
    """Extend publication events with typed release/deployment/collaboration/open-source events."""
    base, missing = build_timeline(findings, citations, used)
    events = list((base or {}).get('events') or [])
    for ev in events:
        ev.setdefault('event_type', ev.get('date_kind') or 'publication')
    refs = {row.get('locator', {}).get('evidence_id'): row['citation_id'] for row in citations
            if isinstance(row.get('locator'), dict) and row.get('citation_id')}
    for raw in extra_events or []:
        ev_type = str(raw.get('event_type') or '').strip()
        if ev_type not in EVENT_CATEGORIES:
            missing.append({'event_id': raw.get('event_id'), 'reason': 'unsupported_event_category'})
            continue
        proofs = raw.get('proofs') or []
        if not proofs or not all(refs.get(p.get('evidence_id')) for p in proofs):
            missing.append({'event_id': raw.get('event_id'), 'reason': 'event_proof_citation_unavailable'})
            continue
        lower = str(raw.get('lower') or '')
        upper = str(raw.get('upper') or lower)
        precision = str(raw.get('precision') or 'day')
        try:
            dlabel = date_label(lower, upper, precision)
        except ValueError:
            missing.append({'event_id': raw.get('event_id'), 'reason': 'event_date_precision_invalid'})
            continue
        events.append({
            'event_id': str(raw.get('event_id') or f"{ev_type}:{lower}:{len(events)}"),
            'event_type': ev_type,
            'event_category_label': EVENT_CATEGORIES[ev_type],
            'label': str(raw.get('label') or '')[:160],
            'lower': lower,
            'upper': upper,
            'precision': precision,
            'date_label': dlabel,
            'date_basis': str(raw.get('date_basis') or 'source_stated_event_date'),
            'date_kind': ev_type,
            'detail': str(raw.get('detail') or '')[:400],
            'proofs': deepcopy(proofs),
            'citation_ids': list(dict.fromkeys(refs[p['evidence_id']] for p in proofs)),
        })
    events.sort(key=lambda row: (row['lower'], row['upper'], row['event_id']))
    if not events:
        return None, missing
    axis_lower = min(e['lower'] for e in events)
    axis_upper = max(e['upper'] for e in events)
    categories = list(dict.fromkeys(e['event_type'] for e in events))
    return {
        'chart_id': 'multi_event_timeline',
        'title': '多类别研究与技术演进时间轴' if len(categories) > 1 else (base['title'] if base else '已引用成果的发表时间轴'),
        'module': 'evolution',
        'kind': 'timeline',
        'unit_label': '事件类别与原日期精度',
        'axis_lower': axis_lower,
        'axis_upper': axis_upper,
        'events': events,
        'event_types': categories,
        'event_policy': MULTI_EVENT_POLICY,
        'total_events': len(events),
        'missing_events': missing,
        'citation_ids': list(dict.fromkeys(ref for row in events for ref in row['citation_ids'])),
        'note': '分别标注发表、版本发布、系统部署、正式合作与开源/数据发布等事件类别与原日期精度，重叠区间不确定先后。',
    }, missing
