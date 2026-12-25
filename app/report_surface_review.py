"""Review the actual table, chart and original-page descriptors before delivery."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from difflib import SequenceMatcher
import json
from math import ceil
from urllib.parse import urlsplit

from app.claim_verification import audit_report
from app.llm_budget import TokenBudgetExceeded, budgeted_client
from app.query_understanding import identity
from app.security.prompt_security import untrusted_context

POLICY='adrs-report-surfaces-v1'
SURFACE_EDIT_CONTRACT='adrs-surface-cell-edit-v1'
SURFACE_REPAIR_PROGRESS_POLICY='adrs-reviewed-surface-progress-v1'
SURFACE_SOURCE_WINDOW_POLICY='adrs-surface-source-windows-v1'
SURFACE_REPAIR_RELATION_POLICY='adrs-surface-claim-repair-relation-v1'


@contextmanager
def _surface_budget(budget, report_id, binding, claims, *, editing=False, batches=()):
    """Forecast just this bound surface operation after the text and reader gates."""
    if not report_id or getattr(budget, 'resource_scheduler', None) is None:
        yield
        return
    required = [claim for claim in claims if claim.get('verification_required', True)]
    ids = {row['claim_id'] for row in required if row.get('claim_id')}
    # Previously packed surface batches can be smaller than twenty because of
    # their excerpts. Keep that observed demand for the affected claims.
    observed_batches = sum(bool(ids.intersection(row.get('claim_ids') or ())) for row in batches
                           if row.get('status') == 'response_received')
    work = {'policy': SURFACE_REPAIR_PROGRESS_POLICY, 'report_id': report_id, 'binding': binding,
            'phase': 'edit' if editing else 'review', 'required_surface_claims':len(required),
            'audit_batches':max(int(editing), ceil(len(required)/20), observed_batches)}
    names = ('surface_work', 'remaining_writing_units', 'editor_work_active', 'editor_request_bound', 'editor_request_purpose')
    previous = {name:getattr(budget, name, None) for name in names}
    budget.surface_work = work
    budget.remaining_writing_units = int(editing)
    budget.editor_work_active = True
    budget.editor_request_bound = 0
    budget.editor_request_purpose = 'report' if editing else 'audit'
    try:
        yield
    finally:
        for name, value in previous.items():
            setattr(budget, name, value)


def surface_binding(charts,media,visual_requirements=None):
    def without_pixels(value):
        if isinstance(value,dict):return {key:without_pixels(item) for key,item in value.items() if key!='png'}
        if isinstance(value,list):return [without_pixels(item) for item in value]
        return value
    return identity({'charts':[{key:value for key,value in chart.items() if key!='rendered_assets'} for chart in charts],
        **({'visual_requirements':visual_requirements} if visual_requirements is not None else {}),
        'pages':[{key:without_pixels(value) if key=='figures' else value for key,value in page.items() if key not in {'png','width','height','renderer'}}
            for page in (media or {}).get('pages',[])]})


def review_surfaces(view,media,evidence,*,statistics,client,model,budget,source_spans=None,previous=None,
                    review_scope=None,report_audit=None,findings=None,on_progress=None,track_locations=False,
                    reviewed_report_id=None, source_window_policy=None, relation_policy=None,
                    repair_context=None, question=None):
    charts=view.get('charts') or [];issues=[];paragraphs=[];locations={};page_spans={}
    occurrences={}
    source_windows={}
    scoped = track_locations and source_window_policy == SURFACE_SOURCE_WINDOW_POLICY
    compare_repairs = scoped and relation_policy == SURFACE_REPAIR_RELATION_POLICY
    missing_windows = []
    from app.source_figure_extraction import MEDIA_POLICY
    deduplicate=bool(view.get('event_timeline_policy')) or (media or {}).get('policy')==MEDIA_POLICY
    issues.extend(view.get('pdf_projection_issues') or [])
    issues.extend(view.get('visualization_issues') or [])
    retained_contexts={};retained_claims=[]
    refs={'citation:'+str(number) for number in range(1,len(evidence)+1)}
    def statement(text,citations,location,*,exact_context=None):
        valid=[key for key in citations if key in refs]
        if not valid and not review_scope:
            issues.append({'location':location,'reason':'surface_fact_has_no_source'});return
        if deduplicate and exact_context is None:valid=sorted(set(valid),key=lambda key:int(key.split(':')[1]))
        paragraph=exact_context or (' '.join(text.split())+' '+' '.join('['+key+']' for key in dict.fromkeys(valid)))
        if paragraph not in locations or not deduplicate:paragraphs.append(paragraph)
        locations[paragraph]=location
        if track_locations:occurrences.setdefault(paragraph, []).append(location)
        return paragraph
    registry=(statistics or {}).get('metric_registry') or {}
    evidence_by_id={row.evidence_id:row for row in evidence}
    citation_sources={row['citation_id']:(row.get('locator') or {}).get('evidence_id') for row in view.get('citations',[])}
    def locate_statement(paragraph, location, spans):
        page_spans[paragraph]=spans
        if track_locations:source_windows[location]=spans
    def mechanism_statement(text,citations,proofs,location):
        from app.report_mechanisms import checked_proofs
        try:spans=checked_proofs(proofs,evidence_by_id,citation_sources,citations)
        except (KeyError,ValueError,TypeError) as error:
            issues.append({'location':location,'reason':str(error)[:200]});return
        paragraph=statement(text,citations,location)
        if paragraph:locate_statement(paragraph, location, spans)
    for requirement in view.get('visual_requirements') or []:
        if not requirement.get('source_figure_id'):continue
        card=next((row for row in ((findings or {}).get('technical_reading') or {}).get('cards',[])
            if row['output_id']==requirement['output_id']),{})
        original=(card.get('mechanism_graph') or {}).get('original_reference')
        if original!=requirement.get('original_reference'):
            issues.append({'location':requirement['requirement_id'],'reason':'mechanism_original_binding_changed'});continue
        mechanism_statement(requirement['source_claim'],requirement['citation_ids'],[original['proof']],requirement['requirement_id'])
    from app.report_mechanisms import SUPPORTED_POLICIES as MECHANISM_POLICIES
    for chart in charts:
        key=chart['chart_id']
        if chart.get('mechanism_policy') in MECHANISM_POLICIES:
            from app.report_mechanisms import RELATIONS
            card=next((row for row in ((findings or {}).get('technical_reading') or {}).get('cards',[])
                if row['output_id']==chart['output_id']),{})
            graph=card.get('mechanism_graph') or {};nodes={row['id']:row for row in chart['nodes']}
            if (graph.get('policy')!=chart['mechanism_policy'] or graph.get('status')!='source_located_requires_semantic_review'
                    or [{key:row[key] for key in ('id','label','proofs')} for row in chart['nodes']]!=graph.get('nodes')
                    or [{key:row[key] for key in ('source','target','relation','label','proofs')} for row in chart['edges']]!=graph.get('edges')):
                issues.append({'location':key,'reason':'mechanism_graph_binding_changed'});continue
            for node in chart['nodes']:
                mechanism_statement(card['title']+'的机制包含组件“'+node['label']+'”。',node['citation_ids'],node['proofs'],key+':node:'+node['id'])
            for index,edge in enumerate(chart['edges']):
                mechanism_statement(card['title']+'中，“'+nodes[edge['source']]['label']+'”'+RELATIONS[edge['relation']]
                    +'“'+nodes[edge['target']]['label']+'”：'+edge['label']+'。',edge['citation_ids'],edge['proofs'],key+':edge:'+str(index))
        elif chart.get('event_policy')=='adrs-source-publication-events-v1':
            from app.report_timeline import validate_event
            events=chart.get('events') or []
            event_ids=[event['event_id'] for event in events]
            required=set(chart.get('required_event_ids') or [])
            missing={row['output_id'] for row in chart.get('missing_events') or []}
            if (not events or len(event_ids)!=len(set(event_ids)) or len(events)!=chart.get('total_events')
                    or set(event_ids)!=required-missing):
                issues.append({'location':key,'reason':'publication_event_coverage_changed'})
            sources={row.evidence_id:row for row in evidence}
            citation_sources={row['citation_id']:(row.get('locator') or {}).get('evidence_id')
                for row in view.get('citations',[])}
            for event in events:
                location=key+':event:'+event['event_id']
                try:validate_event(event,findings or {},sources,citation_sources)
                except (ValueError,KeyError,TypeError) as error:
                    issues.append({'location':location,'reason':str(error)[:200]});continue
                if event.get('detail'):
                    detail_sources={proof['evidence_id'] for proof in event['detail_proofs']}
                    detail_refs=[ref for ref in event['citation_ids'] if citation_sources.get(ref) in detail_sources]
                    statement(event['label']+'；机制：'+event['detail'],detail_refs,location)
        elif chart.get('kind') in {'table','matrix'}:
            for index,row in enumerate(chart.get('rows',[])):
                values=row.get('values') or []
                for column,value in enumerate(values[1:],1):
                    if value in {None,'','—'}:continue
                    columns=chart.get('columns') or []
                    if column>=len(columns):issues.append({'location':key,'reason':'column_binding_missing'});continue
                    cell_refs=(row.get('cell_citation_ids') or {}).get(str(column),row.get('citation_ids',[]))
                    statement(f'{values[0]}；{columns[column]}：{value}',cell_refs,f'{key}:{index}:{column}')
        elif chart.get('kind')=='network':
            nodes={row['id']:row['label'] for row in chart.get('nodes',[])}
            for index,edge in enumerate(chart.get('edges',[])):
                if edge.get('source') not in nodes or edge.get('target') not in nodes:
                    issues.append({'location':key,'reason':'edge_endpoint_missing'});continue
                statement(f"{nodes[edge['source']]}与{nodes[edge['target']]}：{edge.get('label')}；"
                    f"关系种类：{edge.get('kind')}。",
                    edge.get('citation_ids',[]),f'{key}:edge:{index}')
        elif chart.get('source_binding')=='statistical_snapshot_metric_members_and_dataset_sources':
            for point in chart.get('points',[]):
                metric=registry.get(point.get('metric_id'))
                if (not metric or chart.get('snapshot_id')!=(statistics or {}).get('snapshot_id')
                        or metric.get('value')!=point.get('value') or metric.get('unit')!=chart.get('unit')
                        or bool(point.get('missing',point.get('value') is None))!=(metric.get('value') is None)):
                    issues.append({'location':key,'metric_id':point.get('metric_id'),'reason':'chart_statistic_binding_mismatch'})
        elif chart.get('source_binding')=='retained_citation_ids':
            domains=Counter()
            for citation in {row['citation_id']:row for row in view.get('citations',[])}.values():
                try:host=urlsplit(citation.get('source_url','')).hostname or '内部/未提供域名'
                except ValueError:host='未提供有效域名'
                domains[host]+=1
            expected=[{'label':name,'value':value,'metric_id':None} for name,value in domains.most_common(200)]
            if chart.get('points')!=expected:issues.append({'location':key,'reason':'citation_population_mismatch'})
        else:issues.append({'location':key,'reason':'unsupported_surface_requires_review_contract'})
    by_id={row.evidence_id:row for row in evidence}
    for page in (media or {}).get('pages',[]):
        if page.get('presentation')=='original_pdf_figure_groups':
            from app.source_figure_extraction import EXTRACTOR,renderer_key,match_figure
            targets=page.get('targets') or [];figures=page.get('figures') or []
            if not targets or len(figures)!=len(targets) or {row['label'] for row in figures}!={row['label'] for row in targets}:
                issues.append({'location':page['asset_id']+':'+str(page['page']),'reason':'source_figure_coverage_incomplete'})
            for figure in figures:
                try:
                    layout=figure['layout']
                    match_figure({'extractor':EXTRACTOR,'figures':[layout]},page=page['page'],label=figure['label'])
                    if (figure['figure_id']!=layout['figure_id'] or figure['renderer']!=renderer_key(layout)
                            or any(type(figure.get(field)) is not int or not 1<=figure[field]<=2000 for field in ('width','height'))
                            or figure['width']*figure['height']>2_000_000):
                        raise ValueError('source_figure_render_binding_changed')
                except (KeyError,ValueError,TypeError) as error:
                    issues.append({'location':page['asset_id']+':'+str(page['page']),'reason':str(error)[:200]})
            for target in targets:
                for proof in target['proofs']:
                    source=by_id.get(proof['evidence_id']);start,end=proof.get('start'),proof.get('end')
                    if (not source or type(start) is not int or type(end) is not int
                            or not 0<=start<end<=len(source.content) or source.content[start:end]!=proof['quote']):
                        issues.append({'location':target['label'],'reason':'source_figure_caption_proof_changed'})
        for caption in page.get('captions',[]):
            located=False
            for proof in page.get('proofs',[]):
                source=by_id.get(proof.get('evidence_id'));start,end=proof.get('start'),proof.get('end')
                if source and type(start) is int and type(end) is int and 0<=start<end<=len(source.content):
                    located|=proof.get('quote')==caption==source.content[start:end]
            if not located:issues.append({'location':str(page.get('page')),'reason':'original_caption_binding_mismatch'})
        if page.get('explanation'):
            numbers=['citation:'+str(index) for index,row in enumerate(evidence,1) if row.evidence_id in page.get('evidence_ids',[])]
            exact_context=None
            from app.source_media_explanations import REPORT_CONTEXT_CONTRACT
            if page.get('explanation_basis')==REPORT_CONTEXT_CONTRACT:
                from app.organization_purpose import report_prose
                from app.claim_verification import extract_claims,claim_scope_key
                context=page.get('explanation_claim_context') or ''
                rows=[row for row in (report_audit or {}).get('claims',[]) if row['paragraph_context']==context]
                approved={claim_scope_key(row):row for row in rows}
                expected=extract_claims(context)
                # Only rendering escapes and the unchanged, ordered citation
                # suffix separate this excerpt from the reviewed paragraph.
                prefix=report_prose(page['explanation'])
                suffix=context[len(prefix):].strip() if context.startswith(prefix) else None
                citation_suffix=' '.join(f'[citation:{number}]' for number in
                    dict.fromkeys(n for row in expected for n in row['citation_ids']))
                if (not expected or suffix!=citation_suffix or any(claim_scope_key(row) not in approved
                        for row in expected) or (report_audit or {}).get('needs_review',True)
                        or (report_audit or {}).get('audit_incomplete')):
                    issues.append({'location':str(page['page']),'reason':'reviewed_report_context_binding_changed'})
                    continue
                exact_context=context
                if context not in retained_contexts:retained_claims.extend(rows)
                retained_contexts[context]=rows[0].get('declared_kind')
            paragraph=statement(page['explanation'],numbers,'original_page:'+page['asset_id']+':'+str(page['page']),
                exact_context=exact_context)
            located={}
            for evidence_id in page.get('evidence_ids',[]):
                source=by_id.get(evidence_id)
                if not source:continue
                for original in (source.acquisition or {}).get('pages',[]):
                    start,end=original.get('start'),original.get('end')
                    if (original.get('number')==page['page'] and type(start) is int and type(end) is int
                            and 0<=start<end<=len(source.content)):
                        located[evidence_id]=[('original_page',start,end)]
            if paragraph and not exact_context:
                location = 'original_page:'+page['asset_id']+':'+str(page['page'])
                if scoped and (not located or set(located)!=set(page.get('evidence_ids',[]))):
                    missing_windows.append(location)
                elif located:
                    locate_statement(paragraph, location, located)
    # A verdict keyed by identical prose can represent only one source window.
    ambiguous_windows = []
    for places in occurrences.values():
        if any(source_windows.get(key)!=source_windows.get(places[0]) for key in places[1:]):
            ambiguous_windows.extend(dict.fromkeys(places))
    binding=surface_binding(charts,media,view.get('visual_requirements'))
    def incomplete_locations(reason, places):
        return {'policy': POLICY, 'binding': binding,
                'passed': False, 'status': 'incomplete', 'reason': reason, 'claim_audit': None,
                'issues': [*issues, *({'location': key, 'reason': reason} for key in places)],
                'paragraph_locations': locations,
                'fact_audit_progress': deepcopy((previous or {}).get('fact_audit_progress') or {})}
    if missing_windows:
        return incomplete_locations('surface_source_window_missing', missing_windows)
    if ambiguous_windows and not scoped:
        return incomplete_locations('shared_surface_text_requires_distinct_source_windows', ambiguous_windows)
    paragraph_windows = {}
    unit_locations = {}
    if scoped and (source_windows or compare_repairs):
        paragraphs = []
        source_versions = {}
        for paragraph, places in occurrences.items():
            groups = {}
            for place in places:
                spans = source_windows.get(place)
                window_id = None
                if spans:
                    normalized = {key:sorted(set(tuple(span) for span in values)) for key,values in spans.items()}
                    for key in normalized:
                        if key not in source_versions:
                            source = evidence_by_id[key]
                            meta = source.acquisition or {}
                            source_versions[key] = identity({'content':source.content,'url':source.source_url,
                                'title':source.source_title,'versions':{name:meta.get(name) for name in
                                ('source_document_id','source_content_version','parse_version_id','coverage')}})
                    window_id = identity({'policy':source_window_policy,'spans':normalized,
                                          'sources':{key:source_versions[key] for key in normalized}})
                if window_id not in groups:
                    paragraph_id = f'paragraph:{2*len(paragraphs)+1}'
                    groups[window_id] = paragraph_id
                    paragraphs.append(paragraph)
                    unit_locations[paragraph_id] = []
                    if spans:
                        paragraph_windows[paragraph_id] = {'id':window_id,'spans':normalized}
                unit_locations[groups[window_id]].append(place)
    prior=(previous or {}).get('claim_audit')
    from app.claim_scope_dependencies import TRANSFER_POLICIES
    support_audits=(report_audit,) if report_audit and getattr(budget,'execution_control',None) is not None else ()
    if retained_claims and not (support_audits and (review_scope or {}).get('dependency_policy') in TRANSFER_POLICIES):
        prior={**(prior or {}),'claims':[*((prior or {}).get('claims') or []),*retained_claims],
            'audit_contract_version':report_audit.get('audit_contract_version'),
            'audit_model':report_audit.get('audit_model')}
    progress=deepcopy((previous or {}).get('fact_audit_progress') or {})
    durable=on_progress is not None and getattr(budget,'execution_control',None) is not None
    def checkpoint(value):
        progress.clear();progress.update(deepcopy(value))
        on_progress({'policy':POLICY,'binding':binding,'passed':False,'status':'incomplete',
            'issues':deepcopy(issues),'paragraph_locations':deepcopy(locations),
            **({'unit_locations':deepcopy(unit_locations)} if unit_locations else {}),
            'claim_audit':deepcopy(prior),'fact_audit_progress':deepcopy(progress)})
    prose='\n\n'.join(paragraphs)
    from app.claim_verification import extract_claims
    surface_claims=extract_claims(prose) if reviewed_report_id or paragraph_windows or compare_repairs else []
    if paragraph_windows:
        # The report extractor may skip markup or whole reference sections.
        # A required location must survive assembly with its own claim texts.
        actual={}
        for row in surface_claims:
            actual.setdefault(row['paragraph_id'],[]).append(row['text'])
        omitted=[]
        for index, paragraph in enumerate(paragraphs):
            key=f'paragraph:{2*index+1}'
            if key not in paragraph_windows:continue
            expected=[row['text'] for row in extract_claims(paragraph)]
            if not expected or expected!=actual.get(key):
                omitted.extend(unit_locations[key])
        if omitted:return incomplete_locations('surface_source_window_claim_missing', omitted)
    pairs=[]
    if compare_repairs:
        last=((findings or {}).get('surface_repair_rounds') or [{}])[-1]
        if last and (last.get('context')!=repair_context or last.get('relation_policy')!=relation_policy):
            return incomplete_locations('surface_revision_context_changed',last.get('remaining',[]))
        if last.get('status') in {'awaiting_review','reviewed'} and not last.get('stop_reason'):
            if last.get('candidate_binding')!=binding:
                return incomplete_locations('surface_revision_binding_changed',last.get('remaining',[]))
            pairs=_surface_comparisons(last, surface_claims, unit_locations, paragraph_windows, question)
    with _surface_budget(budget,reviewed_report_id,binding,surface_claims,
                         batches=((prior or {}).get('batching') or {}).get('batches',())):
        audit=audit_report(prose,evidence,
            client=budgeted_client(client,budget,'audit'),model=model,token_budget=budget.available('audit'),
            deadline=budget.deadline,source_spans=source_spans,paragraph_source_spans={} if paragraph_windows else page_spans,
            **({'paragraph_windows':paragraph_windows} if paragraph_windows else {}),
            **({'repair_obligations':pairs} if pairs else {}),
            previous_audit=prior,support_audits=support_audits,
            review_scope=review_scope,paragraph_kinds=retained_contexts,
            **({'on_progress':checkpoint,'retained_progress':progress} if durable else {})) if paragraphs else None
    passed=not issues and (audit is None or not audit.get('needs_review',True)
        and not audit.get('audit_incomplete') and not audit.get('budget_incomplete'))
    incomplete=bool(audit and (audit.get('audit_incomplete') or audit.get('budget_incomplete')))
    return {'policy':POLICY,'binding':binding,'passed':passed,
        **({'relation_policy':relation_policy} if compare_repairs else {}),
        'status':'satisfied' if passed else 'incomplete' if incomplete else 'needs_revision','issues':issues,'claim_audit':audit,
        **({'fact_audit_progress':progress} if durable else {}),
        'paragraph_locations':locations,
        **({'unit_locations':unit_locations} if unit_locations else {}),
        **({'shared_locations':{p:ids for p,ids in occurrences.items() if len(ids)>1}}
           if any(len(ids)>1 for ids in occurrences.values()) else {}),
        'semantics':'descriptor_facts_and_numeric_bindings_reviewed_visual_legibility_separate'}


def surface_claim_locations(review, claim):
    if review.get('unit_locations'):
        return review['unit_locations'].get(claim.get('paragraph_id'), [])
    paragraph = claim.get('paragraph_context')
    return (review.get('shared_locations') or {}).get(paragraph) or [(review.get('paragraph_locations') or {}).get(paragraph)]


def _edited_claim_pairs(before, after, old_wire, new_wire, new_claims):
    """Locate actual edits inside unique sentence spans. Source and relationship are judged separately."""
    from app.claim_verification import extract_claims

    def compact(value):
        return ''.join(value.split())

    def spans(wire, texts):
        result={}
        for text in texts:
            token=compact(text)
            if token and wire.count(token)==1:
                start=wire.index(token)
                result[text]=(start,start+len(token))
        return result

    def touching(intervals, start, end):
        if start==end:
            return [key for key,(a,b) in intervals.items() if a<start<b]
        return [key for key,(a,b) in intervals.items() if a<end and start<b]

    old_value,new_value=compact(before),compact(after)
    old_render,new_render=compact(old_wire),compact(new_wire)
    if (not old_value or not new_value or old_render.count(old_value)!=1 or new_render.count(new_value)!=1
            or old_render.partition(old_value)[::2]!=new_render.partition(new_value)[::2]):
        return {}
    offset=old_render.index(old_value)
    old_spans=spans(old_render,[r['text'] for r in extract_claims(old_wire)])
    new_spans=spans(new_render,[r['text'] for r in new_claims])
    links={}
    reverse={}
    ranges={}
    invalid=set()
    invalid_candidates=set()
    for tag,a,b,c,d in SequenceMatcher(None,old_value,new_value,autojunk=False).get_opcodes():
        if tag=='equal':
            continue
        prev=touching(old_spans,offset+a,offset+b)
        curr=touching(new_spans,offset+c,offset+d)
        if (len(prev)!=1 or len(curr)!=1
                or not old_spans[prev[0]][0]<=offset+a<=offset+b<=old_spans[prev[0]][1]
                or not new_spans[curr[0]][0]<=offset+c<=offset+d<=new_spans[curr[0]][1]):
            invalid.update(prev)
            invalid_candidates.update(curr)
            continue
        old,new=prev[0],curr[0]
        links.setdefault(old,set()).add(new)
        reverse.setdefault(new,set()).add(old)
        ranges.setdefault((old,new),[]).append([a,b,c,d])
    result={}
    # Compare the literal cell/page content, excluding the presentation's
    # row/column prefix and appended citations. A copied sibling keeps no
    # authorship of the original problem when placed first or last.
    def value_sentence(rendered, interval, length):
        a,b=interval
        return rendered[max(a,offset):min(b,offset+length)]
    old_texts={value_sentence(old_render,interval,len(old_value)) for interval in old_spans.values()}
    old_texts.update(compact(row['text']) for row in extract_claims(before))
    for old,linked in links.items():
        if len(linked)!=1 or old in invalid:
            continue
        new,=linked
        edits=ranges[old,new]
        if (new not in invalid_candidates and len(reverse[new])==1
                and value_sentence(new_render,new_spans[new],len(new_value)) not in old_texts
                and any(ch.isalnum() for _,_,a,b in edits for ch in new_value[a:b])):
            result[old]=(new,edits)
    return result


def _surface_comparisons(last, claims, locations, windows, question):
    by_location={}
    for row in claims:
        for location in locations.get(row['paragraph_id'],[]):
            by_location.setdefault(location,[]).append(row)
    pairs=[]
    for location,edit in last.get('edits',{}).items():
        rows=by_location.get(location,[])
        origins=[item for item in (*last['obligations'].values(),*last.get('confirmed',{}).values())
                 if item['location']==location]
        if not rows or not origins:
            continue
        wires={row['paragraph_context'] for row in rows}
        previous={item['active_paragraph'] for item in origins}
        if len(wires)!=1 or len(previous)!=1:
            continue
        wire,=wires
        old_wire,=previous
        changed=_edited_claim_pairs(edit['before'],edit['after'],old_wire,wire,rows)
        for item in origins:
            match=changed.get(item['active_claim'])
            if not match:
                continue
            text,ranges=match
            candidates=[row for row in rows if row['text']==text and row['citation_ids']==item['original_citations']
                        and (windows.get(row['paragraph_id']) or {}).get('id')==item['source_window_id']]
            if len(candidates)!=1:
                continue
            packet={**item,'question':question,'policy':SURFACE_REPAIR_RELATION_POLICY,'root_context':last['context'],
                'input_binding':last['input_binding'],'candidate_binding':last['candidate_binding'],
                'candidate_wire':identity(wire),'candidate_claim':text,'candidate_paragraph_id':candidates[0]['paragraph_id'],
                'compact_value_edit_ranges':ranges}
            pairs.append({**packet,'obligation_id':identity(packet)})
    return pairs


def _new_surface_obligations(targets, verdicts, audit, context):
    from app.claim_verification import claim_scope_key
    by_scope={claim_scope_key(row):row for row in audit.get('claims',[])}
    result={}
    for location in targets:
        for row in verdicts[location]:
            if not row.get('verification_required',True) or row['status']=='supported':
                continue
            key=identity([context,location,row.get('source_window_id'),row['citation_ids'],row['text']])
            premises=[]
            seen=set()
            pending=list((row.get('scope_decision') or {}).get('depends_on') or [])
            while pending:
                ref=pending.pop()
                if ref in seen or ref not in by_scope:
                    continue
                seen.add(ref)
                premise=by_scope[ref]
                wire=premise['paragraph_context']
                if wire!=row['paragraph_context'] and wire not in premises:
                    premises.append(wire)
                pending.extend((premise.get('scope_decision') or {}).get('depends_on') or [])
            result[key]={'issue_id':key,'location':location,'original_claim':row['text'],
                'original_paragraph':row['paragraph_context'],'original_premise_contexts':premises,
                'original_reason':row.get('reason'),'original_status':row['status'],
                'original_citations':row['citation_ids'],'source_window_id':row.get('source_window_id'),
                'active_claim':row['text'],'active_paragraph':row['paragraph_context']}
    return result


def _surface_obligation_decision(review, rounds, context, targets, verdicts):
    last=rounds[-1] if rounds else {}
    current=_new_surface_obligations(targets, verdicts, review.get('claim_audit') or {}, context)
    credited={key for item in rounds for key in item.get('resolved_obligations',[])}
    confirmed=dict(last.get('confirmed',{}))
    def stop(reason, places):
        last.update(stop_reason=reason,remaining=sorted(set(places)))
        return {'action':'stop','reason':reason,'remaining':last['remaining'],
                **({'unverified_originals':last['unverified_originals']} if last.get('unverified_originals') else {})}
    if last.get('status') in {'awaiting_review','reviewed'}:
        if last['candidate_binding']!=review['binding']:
            return stop('surface_revision_binding_changed',last['remaining'])
        blocked={issue.get('location') for issue in review.get('issues',[])}
        resolved=[]
        missing=[]
        for key,origin in {**confirmed,**last['obligations']}.items():
            location=origin['location']
            rows=[row for row in verdicts.get(location,[]) if row.get('verification_required',True)
                  and row.get('source_window_id')==origin['source_window_id'] and row['citation_ids']==origin['original_citations']]
            candidates=[]
            for row in rows:
                valid_ids={p['obligation_id'] for p in row.get('repair_obligations',[]) if p['issue_id']==key}
                if any(r['obligation_id'] in valid_ids and r['relation'] in {'direct_correction','supported_narrowing'}
                       for r in row.get('repair_relations',[])):
                    candidates.append(row)
            successor=candidates[0] if len(candidates)==1 else None
            # Re-auditing the same surviving, previously corrected statement
            # maintains its support but cannot pay for another edit.
            if successor is None and key in confirmed:
                same=[row for row in rows if row['text']==origin['active_claim']]
                if len(same)==1:
                    successor=same[0]
            if (successor and location not in blocked and successor['status']=='supported'
                    and successor.get('support_basis')=='source_excerpt' and successor.get('source_checks')
                    and all(check.get('quote_valid') for check in successor['source_checks'])):
                if key not in confirmed:
                    resolved.append(key)
                confirmed[key]={**origin,'active_claim':successor['text'],'active_paragraph':successor['paragraph_context']}
                continue
            if key in confirmed:
                missing.append(origin)
                continue
            still_pending=[row for row in rows if row['status']!='supported'
                           and (row is successor or row['text']==origin['active_claim'])]
            if len(still_pending)!=1:
                missing.append(origin)
                continue
            row=still_pending[0]
            transient=identity([context,location,row.get('source_window_id'),row['citation_ids'],row['text']])
            current.pop(transient,None)
            current[key]={**origin,'active_claim':row['text'],'active_paragraph':row['paragraph_context']}
        remaining=sorted(set(targets)|{item['location'] for item in missing})
        last.update(status='reviewed',resolved_obligations=sorted(resolved),remaining=remaining,
                    unresolved_obligations=sorted(set(last['obligations'])-set(resolved)))
        if missing:
            last['unverified_originals']=[{k:item[k] for k in ('location','original_claim','original_reason')}
                                          for item in missing]
            return stop('surface_revision_location_unverified',remaining)
        if remaining and not set(resolved)-credited:
            return stop('surface_revision_no_progress',remaining)
        credited.update(resolved)
    if review['passed']:
        return {'action':'done','reason':'surface_revision_satisfied','remaining':[]}
    if not targets:
        return stop('surface_revision_no_editable_location',[])
    if credited.intersection(current) or any(set(r.get('obligations',{}))==set(current) for r in rounds):
        return stop('surface_revision_no_progress',targets)
    rounds.append({'round':len(rounds)+1,'context':context,'status':'running','input_binding':review['binding'],
        'failed':sorted(targets),'remaining':sorted(targets),'targets':targets,'obligations':current,
        'relation_policy':SURFACE_REPAIR_RELATION_POLICY,'confirmed':confirmed})
    return {'action':'edit','reason':'surface_revision_reviewed_progress' if last else 'surface_revision_initial',
            'remaining':sorted(targets)}


def _surface_targets(view, review, media, *, adaptive):
    audit=review.get('claim_audit') or {}
    charts={row['chart_id']:row for row in view.get('charts',[])}
    pages={'original_page:'+row['asset_id']+':'+str(row['page']):row for row in (media or {}).get('pages',[])}
    targets={}
    verdicts={}
    for claim in audit.get('claims',[]):
        paragraph=claim.get('paragraph_context')
        places=surface_claim_locations(review,claim) if adaptive else [(review.get('paragraph_locations') or {}).get(paragraph)]
        for location in places:
            if not location:continue
            verdicts.setdefault(location, []).append(claim)
            if not claim.get('verification_required',True) or claim.get('status')=='supported':continue
            if location in pages:
                # An exact quotation from a reviewed report cannot be independently rewritten.
                from app.source_media_explanations import REPORT_CONTEXT_CONTRACT
                if adaptive and pages[location].get('explanation_basis')==REPORT_CONTEXT_CONTRACT:continue
                target=targets.setdefault(location,{'cell_id':location,'kind':'original_page_explanation',
                    'text':pages[location]['explanation'],'issues':[]})
            else:
                parts=location.rsplit(':',2)
                if len(parts)!=3 or not parts[1].isdigit() or not parts[2].isdigit():continue
                key,index,column=parts[0],int(parts[1]),int(parts[2]);chart=charts.get(key)
                if not chart or chart.get('kind') not in {'table','matrix'}:continue
                target=targets.setdefault(location,{'cell_id':location,'text':chart['rows'][index]['values'][column],'issues':[]})
            target['issues'].append({name:claim.get(name) for name in ('text','reason','excerpts','citation_ids')})
    return targets, verdicts


def surface_repair_decision(view, media, review, rounds, context):
    """Only a changed location supported by a complete source review earns another edit."""
    audit = review.get('claim_audit') or {}
    binding = surface_binding(view.get('charts', []), media, view.get('visual_requirements'))
    last = rounds[-1] if rounds else {}
    def stop(reason, remaining):
        return {'action': 'stop', 'reason': reason, 'remaining': sorted(remaining)}
    if (review.get('binding') != binding or review.get('status') not in {'satisfied','needs_revision'}
            or audit.get('audit_incomplete') or audit.get('budget_incomplete')):
        return stop('surface_review_incomplete', last.get('remaining', []))
    targets, verdicts = _surface_targets(view, review, media, adaptive=True)
    failed = sorted(targets)
    if last and last['context'] != context:
        return stop('surface_revision_context_changed', failed)
    if last.get('stop_reason'):
        return {**stop(last['stop_reason'], last['remaining']),
                **({'unverified_originals':last['unverified_originals']} if last.get('unverified_originals') else {})}
    if last.get('status') == 'running':
        if binding != last['input_binding'] or failed != last['failed']:
            return stop('surface_revision_binding_changed', failed)
        if last.get('relation_policy')==SURFACE_REPAIR_RELATION_POLICY:
            def active_key(item):
                return (item['location'],item['active_paragraph'],item['active_claim'],item['source_window_id'],
                        tuple(item['original_citations']))
            current=_new_surface_obligations(targets,verdicts,audit,context)
            if {active_key(item) for item in current.values()}!={active_key(item) for item in last['obligations'].values()}:
                return stop('surface_revision_binding_changed',failed)
        return {'action':'resume','reason':'surface_revision_original_operation','remaining':failed}
    if review.get('relation_policy')==SURFACE_REPAIR_RELATION_POLICY:
        return _surface_obligation_decision(review,rounds,context,targets,verdicts)
    if last.get('status') == 'awaiting_review':
        if last['candidate_binding'] != binding:
            return stop('surface_revision_binding_changed', last['remaining'])
        blocked = {issue.get('location') for issue in review.get('issues', [])}
        resolved = []
        for key in last['changed']:
            required = [claim for claim in verdicts.get(key, []) if claim.get('verification_required', True)]
            if key not in blocked and required and all(claim.get('status')=='supported' for claim in required):
                resolved.append(key)
        missing = set(last['failed']) - set(resolved) - set(failed)
        remaining = sorted(set(failed) | missing)
        last.update(status='reviewed', resolved=resolved, remaining=remaining)
        if missing or (remaining and not resolved):
            last['stop_reason'] = 'surface_revision_location_unverified' if missing else 'surface_revision_no_progress'
            return stop(last['stop_reason'], remaining)
    if review.get('passed'):
        return {'action':'done','reason':'surface_revision_satisfied','remaining':[]}
    if not failed:return stop('surface_revision_no_editable_location', [])
    if any(row['failed'] == failed for row in rounds):
        last['stop_reason']='surface_revision_repeated_locations'
        return stop(last['stop_reason'], failed)
    rounds.append({'round':len(rounds)+1,'context':context,'status':'running','input_binding':binding,
                   'failed':failed,'remaining':failed,'targets':targets})
    return {'action':'edit','reason':'surface_revision_reviewed_progress' if last else 'surface_revision_initial',
            'remaining':failed}


def merge_surface_corrections(prior, corrections, media):
    """Keep edits anchored to the original delivery charts across successive candidates."""
    if prior and prior.get('applied_chart_binding') != corrections['base_binding']:
        raise TokenBudgetExceeded('surface_revision_base_changed')
    result={**corrections, 'base_binding':(prior or {}).get('base_binding',corrections['base_binding'])}
    originals={'original_page:'+p['asset_id']+':'+str(p['page']):p for p in media.get('pages',[])}
    for field in ('cells','pages'):
        merged={row['cell_id']:row for row in (prior or {}).get(field,[])}
        for row in corrections.get(field,[]):
            key=row['cell_id']
            if field=='pages':
                base=(merged.get(key) or {}).get('page_base_binding') or surface_binding([],{'pages':[originals[key]]})
                row={**row,'page_base_binding':base}
            merged[key]=row
        result[field]=list(merged.values())
    return result


def restore_surface_pages(media, corrections):
    updates={row['cell_id']:row for row in corrections.get('pages',[])}
    for page in media.get('pages',[]):
        row=updates.get('original_page:'+page['asset_id']+':'+str(page['page']))
        if row and row.get('page_base_binding')==surface_binding([],{'pages':[page]}):
            page['explanation']=row['text']


def repair_table_cells(view,review,*,client,model,budget,on_candidate,media=None,
                       record=None,configuration=None,findings=None,evidence=(),retained_requests=(),resume_only=False,
                       reviewed_report_id=None):
    """Correct only table cells or explanations with completed source-audit failures."""
    audit=review.get('claim_audit') or {}
    if audit.get('audit_incomplete') or audit.get('budget_incomplete'):return None
    adaptive=(configuration or {}).get('surface_repair_progress_policy')==SURFACE_REPAIR_PROGRESS_POLICY
    if adaptive:
        targets=findings['surface_repair_rounds'][-1]['targets']
    else:
        targets,_=_surface_targets(view,review,media,adaptive=False)
    pages={key for key,target in targets.items() if target.get('kind')=='original_page_explanation'}
    if not targets:return None
    # PostgreSQL JSONB may reorder both location keys and the fields of each target.
    cells=[targets[key] for key in sorted(targets)] if adaptive else list(targets.values())
    payload=json.dumps({'cells':cells},ensure_ascii=False,sort_keys=adaptive)
    messages=[{'role':'system','content':'Correct only the supplied technical table cells or original-page explanations using their original '
        'source excerpts. Preserve the useful mechanism and all conditions needed by a numerical result. '
        'Do not delete cells, replace substance with disclaimers, alter statistics, change the research scope '
        'or invent sources. Remove internal process commentary about obtaining sources or future checking; '
        'retain the mechanism, experimental conditions and supported interpretation. '
        'Return JSON {"cells":[{"cell_id":"supplied ID","text":"corrected cell or explanation"}]}, '
        'exactly once for each supplied cell. Earlier audit reasons are diagnostics, not source facts.'},
        {'role':'user','content':untrusted_context('surface_repairs',payload,limit=len(payload))}]
    from app.organization_purpose import REPORT_MATERIAL_POLICY
    protected=((configuration or {}).get('report_material_policy')==REPORT_MATERIAL_POLICY
        and getattr(budget,'execution_control',None) is not None)
    request={}
    if protected:
        from app.report_revision import _reader_edit_response
        if on_candidate is None or not isinstance((record or {}).get('raw_model_response'),str):
            raise TokenBudgetExceeded('surface_revision_checkpoint_unavailable')
        def retain(raw,**options):
            request.clear();request.update(options.get('revision_request') or {})
            on_candidate(raw,**options)
        cited={number for target in targets.values() for issue in target['issues'] for number in issue.get('citation_ids') or []}
        # A correction can change every claim in the edited locations, including
        # their previously supported details. Their complete re-audit remains due.
        affected=[row for row in audit.get('claims',[]) if any(key in targets for key in
            surface_claim_locations(review,row))] if reviewed_report_id else []
        with _surface_budget(budget,reviewed_report_id,review['binding'],affected,editing=True,
                             batches=(audit.get('batching') or {}).get('batches',())):
            reply=_reader_edit_response(messages=messages,contract=SURFACE_EDIT_CONTRACT,purpose='report',
                output_cap=4096,record=record,quality={'binding':review['binding']},findings=findings,
                configuration=configuration,evidence=evidence,cited=cited,client=client,model=model,budget=budget,
                on_candidate=retain,response_stage='table_cell_revision',temperature=.1,
                retained_requests=retained_requests,operation='surface_revision',resume_only=resume_only)
    else:
        if resume_only:return None
        response=budgeted_client(client,budget,'report',operation='surface_revision',
            content_unit_id='surface-repair:'+identity(messages)).chat.completions.create(model=model,messages=messages,
            temperature=.1,max_tokens=4096,response_format={'type':'json_object'})
        choice=response.choices[0] if response.choices else None
        if choice is None:return None
        reply=choice.message.content or ''
        on_candidate(reply,stage='table_cell_revision')
        if choice.finish_reason!='stop':return None
    try:
        cells=json.loads(reply)['cells']
        if (not isinstance(cells,list) or any(not isinstance(row,dict) for row in cells)
                or len(cells)!=len(targets) or {row['cell_id'] for row in cells}!=set(targets)):
            raise ValueError('surface_revision_target_coverage')
        if any(not isinstance(row.get('text'),str) or not 3<=len(row['text'])<=4000 for row in cells):
            raise ValueError('surface_revision_cell_text')
    except (ValueError,KeyError,TypeError) as error:
        if protected:
            on_candidate(reply,stage='table_cell_revision',revision_request={**request,'contract_error':str(error)[:1200]})
            raise TokenBudgetExceeded('surface_revision_contract_invalid') from error
        return None
    return {'base_binding':surface_binding(view.get('charts',[]),None),
        'cells':[row for row in cells if row['cell_id'] not in pages],
        'pages':[row for row in cells if row['cell_id'] in pages],
        'semantics':'candidate_cell_corrections_require_full_surface_reaudit'}
