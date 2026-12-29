"""Bounded source passages and reading context; no new tool or model authority."""
from __future__ import annotations

import json
import re
from copy import deepcopy

from app.claim_verification import select_excerpts
from app.llm_budget import TokenBudgetExceeded, request_token_bound
from app.research_documents import source_document_format

ROLES = {
    'method': r'method|design|architecture|mechanism|approach|方法|架构|机制',
    'evaluation': r'evaluation|experiment|setup|baseline|result|实验|评估|结果',
    'limitations': r'limitation|discussion|conclusion|局限|讨论|结论',
}
CONDITION_QUERIES = {
    'experimental_design': 'evaluation methodology experimental design study design protocol measurement setup dataset samples',
    'baselines': 'comparison baseline control group reference method competing approach experimental comparison',
    'conditions': 'experimental setup conditions configuration sample size hardware environment workload parameters inclusion criteria',
    'results': 'evaluation results measurements confidence interval effect size sensitivity performance analysis',
}

IDENTITY_CONTEXT_VERSION = 'adrs-publication-identity-v2'
QUESTION_SEED_VERSION = 'adrs-question-publication-seed-v10'
LEGACY_CONTEXT_PACKING_VERSION = 'adrs-context-packing-v1'
CONTEXT_PACKING_VERSION = 'adrs-context-packing-v2'


def analysis_binding(query, configuration, skills, hints, evidence, *, packing_version=CONTEXT_PACKING_VERSION,
                     research_strategy_version=None, question_seed_version=QUESTION_SEED_VERSION):
    """Bind retained question phases to their exact frozen model inputs."""
    from app.query_understanding import identity
    from app.evidence_selection import VERSION as SELECTION_VERSION
    from app.public_work_supplement import enabled as public_read_enabled
    bind_complete_sources=public_read_enabled(configuration)
    bound={'version':'adrs-analysis-questions-v2','query':query,'configuration':configuration,
        'identity_context_version':IDENTITY_CONTEXT_VERSION,
        'question_seed_version':question_seed_version,
        'context_selection_version':SELECTION_VERSION,
        'skills':skills,'hints':hints,'evidence':[
            item.model_dump(mode='json') if bind_complete_sources else
            {'id':item.evidence_id,'url':item.source_url,'content':item.content,'acquisition':item.acquisition}
            for item in evidence]}
    # Keep the exact historical binding for existing roots; new roots explicitly
    # bind the packing contract before any phase is checkpointed.
    if packing_version != LEGACY_CONTEXT_PACKING_VERSION:
        bound['context_packing_version']=packing_version
    if research_strategy_version:
        bound['research_strategy_version']=research_strategy_version
    return identity(bound)


def workflow_packing_version(workflow):
    return (workflow or {}).get('context_packing_version', LEGACY_CONTEXT_PACKING_VERSION)


RETAINED_SYNTHESIS_VERSION = 'adrs-retained-synthesis-v1'


def _synthesis_identity(state):
    root=state.get('session') or {}
    return {key:str(value) if value is not None else None for key,value in {
        'owner_id':root.get('owner_id'),'task_id':state.get('task_id'),
        'execution_id':root.get('execution_id')}.items()}


def _bound_evidence_subset(evidence, identifiers):
    if (not isinstance(identifiers,list) or not identifiers
            or not all(isinstance(item,str) for item in identifiers)
            or len(set(identifiers))!=len(identifiers)):
        return None
    by_id={item.evidence_id:item for item in evidence}
    if len(by_id)!=len(evidence) or any(item not in by_id for item in identifiers):
        return None
    return [by_id[item] for item in identifiers]


def capture_retained_synthesis(state, query, skills, hints):
    """Keep the completed input/result before a bounded acquisition round."""
    from app.graph.state import deserialize_evidence
    from app.planning_control import retained_evidence_version
    workflow=state.get('analysis_workflow') or {}
    identity=_synthesis_identity(state)
    if (not all(identity.values()) or not state.get('analysis')
            or workflow.get('status')!='completed'
            or workflow.get('question_seed_version')!=QUESTION_SEED_VERSION
            or state.get('evidence_access_gaps')):
        return None
    evidence=[deserialize_evidence(item) for item in state.get('collected_evidence',[])]
    identifiers=[item.evidence_id for item in evidence]
    if (_bound_evidence_subset(evidence,identifiers) is None
            or workflow.get('binding')!=analysis_binding(query,state.get('organization_research'),skills,hints,evidence,
                packing_version=workflow_packing_version(workflow),research_strategy_version=workflow.get('research_strategy_version'))):
        return None
    return deepcopy({'version':RETAINED_SYNTHESIS_VERSION,**identity,
        'material_version':retained_evidence_version(state),'evidence_ids':identifiers,
        'analysis':state['analysis'],'workflow':workflow,
        'organization_result':({key:value for key,value in state['organization_result'].items()
            if key!='fact_audit_progress'} if isinstance(state.get('organization_result'),dict) else state.get('organization_result')),
        'verification':state.get('verification')})


def reuse_retained_synthesis(state, query, skills, hints):
    """Reuse only after current access checks and exact original-input checks."""
    from app.graph.state import deserialize_evidence
    from app.planning_control import retained_evidence_version
    frame=state.get('retained_synthesis') or {}
    identity=_synthesis_identity(state)
    if (frame.get('version')!=RETAINED_SYNTHESIS_VERSION or not all(identity.values())
            or any(frame.get(key)!=value for key,value in identity.items())
            or state.get('evidence_access_gaps')
            or frame.get('material_version')!=retained_evidence_version(state)):
        return None
    workflow=frame.get('workflow') or {}
    if (not frame.get('analysis') or workflow.get('status')!='completed'
            or workflow.get('question_seed_version')!=QUESTION_SEED_VERSION):
        return None
    evidence=[deserialize_evidence(item) for item in state.get('collected_evidence',[])]
    subset=_bound_evidence_subset(evidence,frame.get('evidence_ids'))
    if (subset is None or workflow.get('binding')!=analysis_binding(
            query,state.get('organization_research'),skills,hints,subset,packing_version=workflow_packing_version(workflow),
            research_strategy_version=workflow.get('research_strategy_version'))):
        return None
    workflow=deepcopy(workflow)
    workflow['retained_material_reuse']={'version':RETAINED_SYNTHESIS_VERSION,**identity,
        'original_binding':workflow['binding'],'evidence_ids':list(frame['evidence_ids']),
        'material_version':frame['material_version'],
        'current_binding':analysis_binding(query,state.get('organization_research'),skills,hints,evidence,
            packing_version=workflow_packing_version(workflow),research_strategy_version=workflow.get('research_strategy_version'))}
    findings=deepcopy(frame.get('organization_result'))
    if isinstance(findings,dict):
        findings.pop('fact_audit_progress',None)
        if (state.get('organization_result') or {}).get('fact_audit_progress'):
            findings['fact_audit_progress']=deepcopy(state['organization_result']['fact_audit_progress'])
    return {'analysis':frame['analysis'],'analysis_workflow':workflow,
        'organization_result':findings,
        'verification':deepcopy(frame.get('verification'))}


def analysis_input_matches(state, query, skills, hints, evidence):
    """A report continuation retains both the original and extended bindings."""
    from app.planning_control import retained_evidence_version
    workflow=state.get('analysis_workflow') or {}
    seed_version=workflow.get('question_seed_version')
    if seed_version!=QUESTION_SEED_VERSION and not (
              seed_version in {'adrs-question-publication-seed-v5','adrs-question-publication-seed-v6','adrs-question-publication-seed-v7','adrs-question-publication-seed-v8','adrs-question-publication-seed-v9'}
              and workflow.get('status')=='completed'):
        return False
    packing_version=workflow_packing_version(workflow)
    expected=analysis_binding(query,state.get('organization_research'),skills,hints,evidence,packing_version=packing_version,
        research_strategy_version=workflow.get('research_strategy_version'),question_seed_version=seed_version)
    if workflow.get('binding')==expected:
        return True
    # Reflection may attach perspective summaries AFTER the analyst has
    # finished. They are not evidence. Rebuild the exact pre-review input
    # with all current questions, admitted source IDs, bodies and versions.
    methods = state.get('method_workflow') or {}
    if (workflow.get('status') == 'completed' and (workflow.get('completed') or {}).get('wide_web_map_completed')
            and not state.get('organization_research') and not state.get('evidence_access_gaps')
            and (state.get('verification') or {}).get('response_status') == 'valid'
            and (methods.get('perspective_curation') or {}).get('cards')):
        from app.graph.compiler import _synthesis_question
        original = _synthesis_question({**state, 'method_workflow': {**methods, 'perspective_curation': {}}})
        if (query != original and query == _synthesis_question(state)
                and workflow.get('binding') == analysis_binding(
                    original, state.get('organization_research'), skills, hints, evidence,
                    packing_version=packing_version, research_strategy_version=workflow.get('research_strategy_version'),
                    question_seed_version=seed_version)):
            return True
    reuse=workflow.get('retained_material_reuse') or {}
    identity=_synthesis_identity(state)
    if (reuse.get('version')!=RETAINED_SYNTHESIS_VERSION or not all(identity.values())
            or any(reuse.get(key)!=value for key,value in identity.items())
            or state.get('evidence_access_gaps')
            or reuse.get('current_binding')!=expected
            or reuse.get('original_binding')!=workflow.get('binding')
            or reuse.get('material_version')!=retained_evidence_version(state)):
        return False
    subset=_bound_evidence_subset(evidence,reuse.get('evidence_ids'))
    return subset is not None and workflow['binding']==analysis_binding(
        query,state.get('organization_research'),skills,hints,subset,packing_version=packing_version,
        research_strategy_version=workflow.get('research_strategy_version'),question_seed_version=seed_version)


def retained_revision_handoff(state, query, skills, hints):
    """Hand an exact retained analysis to writing for correction, never approval.

    New acquisitions may extend the evidence ledger. The original full input
    must still match, including each original body's version and permissions.
    This is only a budget-stop fallback; writing and its complete claim audit
    must use the current evidence, not the earlier reflection's verdict.
    """
    from app.graph.state import deserialize_evidence
    from app.planning_control import retained_evidence_version
    frame=state.get('retained_synthesis') or {}
    identity=_synthesis_identity(state)
    if (frame.get('version')!=RETAINED_SYNTHESIS_VERSION or not all(identity.values())
            or any(frame.get(key)!=value for key,value in identity.items())
            or state.get('evidence_access_gaps') or not state.get('revision_count')):
        return None
    prior=frame.get('workflow') or {}
    if (not frame.get('analysis') or prior.get('status')!='completed'
            or prior.get('question_seed_version')!=QUESTION_SEED_VERSION):return None
    evidence=[deserialize_evidence(item) for item in state.get('collected_evidence',[])]
    subset=_bound_evidence_subset(evidence,frame.get('evidence_ids'))
    if subset is None or prior.get('binding')!=analysis_binding(query,state.get('organization_research'),
            skills,hints,subset,packing_version=workflow_packing_version(prior),
            research_strategy_version=prior.get('research_strategy_version')):return None
    positions={item.evidence_id:index for index,item in enumerate(evidence,1)}
    mapping={index:positions[key] for index,key in enumerate(frame['evidence_ids'],1)}
    def citations(value):
        if isinstance(value,str):
            return re.sub(r'\[citation:(\d+)\]',lambda m:'[citation:'+str(mapping.get(int(m[1]),int(m[1])))+']',value)
        if isinstance(value,list):return [citations(item) for item in value]
        if isinstance(value,dict):
            result={key:citations(item) for key,item in value.items()}
            if type(value.get('citation_id')) is int:result['citation_id']=mapping.get(value['citation_id'],value['citation_id'])
            if isinstance(value.get('citation_ids'),list):
                result['citation_ids']=[mapping.get(item,item) for item in value['citation_ids']]
            return result
        return value
    workflow=citations(deepcopy(prior))
    # The old input was verified above. The handoff now binds the complete
    # current ledger; no old per-question result is resumed under this binding.
    workflow['binding']=analysis_binding(query,state.get('organization_research'),skills,hints,evidence,
        packing_version=workflow_packing_version(prior),research_strategy_version=prior.get('research_strategy_version'))
    findings=citations(deepcopy({key:value for key,value in (frame.get('organization_result') or {}).items()
        if key!='fact_audit_progress'}))
    if (state.get('organization_result') or {}).get('fact_audit_progress'):
        findings['fact_audit_progress']=deepcopy(state['organization_result']['fact_audit_progress'])
    findings['revision_handoff']={'version':'adrs-retained-revision-handoff-v1',
        'original_binding':prior['binding'],'current_binding':workflow['binding'],
        'original_evidence_ids':frame['evidence_ids'],'material_version':retained_evidence_version(state),
        'partial_revision':deepcopy(state.get('analysis_workflow')),
        'verification':citations(deepcopy(frame.get('verification'))),
        'reason':'revision_context_allowance_exhausted','requires_current_source_audit':True}
    return {'analysis':citations(frame['analysis']),'analysis_workflow':workflow,
        'organization_result':findings,'verification':citations(deepcopy(frame.get('verification'))),
        'revision_needed':False,'iteration_control':{'action':'report',
            'reason':'retained_analysis_requires_report_correction','semantic_review':'full_current_report_audit_required'}}


def publication_identity_handoff(findings, evidence, *, max_bytes=10000, output_ids=None):
    """Carry checked identities with current literal author openings, not prose.

    Later reading windows need not repeat identity extraction or treat a window
    omission as evidence that the publication has no institutional affiliation.
    The final report audit still verifies every actual assertion.
    """
    from app.organization_findings import _publication_opening, _contains
    by_id={item.evidence_id:item for item in evidence}
    view={'records':[],'names':[],'omitted_output_ids':[],
        'semantics':'retained_identity_and_current_literal_source_not_independent_semantic_verdict'}
    for item in (findings or {}).get('identity_aliases',[]):
        proof=item.get('proof') or {};source=by_id.get(proof.get('evidence_id'))
        if (source and (source.acquisition or {}).get('coverage')!='discovery_only'
                and isinstance(proof.get('quote'),str) and _contains(source.content,proof['quote'])):
            record={key:item.get(key) for key in ('entity_id','alias','proof')}
            if (record not in view['names'] and
                    len(encoded({**view,'names':[*view['names'],record]}).encode('utf-8'))<=max_bytes):
                view['names'].append(record)
    metadata=(findings or {}).get('publication_metadata') or {}
    for output in ((findings or {}).get('scope_result') or {}).get('outputs',[]):
        if output_ids is not None and output['output_id'] not in output_ids:continue
        row={key:output.get(key) for key in ('output_id','title','published_on','published_until','date_precision')}
        bibliography=metadata.get(output['output_id']) or {}
        if bibliography.get('metadata_policy') in {'adrs-publication-fields-v2','adrs-publication-fields-v3','adrs-publication-fields-v4'}:
            row['bibliography']={key:bibliography.get(key) for key in (
                'venue','venue_status','output_type','output_type_status','date_basis')}
        def identity_contains(text,value):
            if bibliography.get('metadata_policy') in {'adrs-publication-fields-v3','adrs-publication-fields-v4'}:
                from app.publication_literals import literal_pattern
                return bool(value and re.search(literal_pattern(value),text,re.I))
            return _contains(text,value)
        affiliations=output.get('affiliations') or []
        row['affiliations']=affiliations[:2]
        row['affiliation_scope']='retained_subset_not_exhaustive_author_list'
        row['omitted_affiliations']=max(0,len(affiliations)-2)
        row['source_openings']=[]
        proofs=[]
        for proof in ((findings or {}).get('source_checks') or {}).get('proofs',[]):
            source=by_id.get(proof.get('evidence_id'));start,end=proof.get('start'),proof.get('end')
            if (source is None or type(start) is not int or type(end) is not int
                    or not 0<=start<end<=len(source.content)
                    or source.content[start:end]!=proof.get('quote')
                    or source.evidence_id not in (metadata.get(output['output_id']) or {}).get('evidence_ids',[])):
                continue
            if any(identity_contains(proof['quote'],aff.get('author_id','')) and
                   identity_contains(proof['quote'],aff.get('raw_affiliation','')) for aff in affiliations
                   if aff.get('author_id') and aff.get('raw_affiliation')):
                proofs.append((len(proof['quote']),source,proof))
        if proofs:
            _,source,proof=min(proofs,key=lambda item:item[0])
            row['source_openings'].append({key:proof[key] for key in ('evidence_id','start','end','quote')})
            row['source_openings'][0]['citation_id']=evidence.index(source)+1
        for identifier in (metadata.get(output['output_id']) or {}).get('evidence_ids',[]):
            if row['source_openings']:break
            source=by_id.get(identifier)
            if not source or (source.acquisition or {}).get('coverage')=='discovery_only':continue
            opening=_publication_opening(source.model_dump(mode='json'))[:2200]
            if not any(identity_contains(opening,aff.get('author_id','')) and
                       identity_contains(opening,aff.get('raw_affiliation','')) for aff in affiliations
                       if aff.get('author_id') and aff.get('raw_affiliation')):continue
            row['source_openings'].append({'evidence_id':identifier,'citation_id':evidence.index(source)+1,
                'start':0,'end':len(opening),'quote':opening})
            if len(row['source_openings'])>=2:break
        if not row['source_openings']:
            view['omitted_output_ids'].append(output['output_id'])
            continue
        if len(encoded({**view,'records':[*view['records'],row]}).encode('utf-8'))<=max_bytes:
            view['records'].append(row)
        else:view['omitted_output_ids'].append(output['output_id'])
    return view


def identity_batches(evidence, *, acquired_only=False, configuration=None):
    """Keep acquired full text with retained publisher links, two groups/call.

    Grouping only selects reading context. It does not prove work identity or
    transfer affiliation/date authority between different publications.
    """
    from app.organization_findings import _publication_url
    if acquired_only:
        evidence=[item for item in evidence if (item.acquisition or {}).get('coverage')!='discovery_only']
    if (configuration or {}).get('publication_metadata_policy')=='adrs-publication-fields-v4':
        from app.publication_opening import auxiliary_identity_source
        evidence=[item for item in evidence if not auxiliary_identity_source(item.model_dump(mode='json'))]
    primary=[item for item in evidence if (item.acquisition or {}).get('coverage')=='full_text']
    publishers=[item for item in evidence if (item.acquisition or {}).get('publisher_metadata') or (
        (item.acquisition or {}).get('coverage') != 'discovery_only' and
        re.search(r'(?m)^citation_title:\s*\S',item.content[:8000]) and
        re.search(r'(?m)^citation_(?:publication_)?date:\s*\S',item.content[:8000]))]
    groups=[];seen=set()
    for item in primary:
        if item.evidence_id in seen:continue
        ids=[item.evidence_id]
        url=_publication_url(item.source_url)
        for page in publishers:
            links=(page.acquisition or {}).get('document_links') or []
            if url==_publication_url(page.source_url) or url in {_publication_url(link) for link in links if isinstance(link,str)}:
                ids.append(page.evidence_id)
        groups.append(list(dict.fromkeys(ids)));seen.update(ids)
    for item in publishers:
        if item.evidence_id not in seen:groups.append([item.evidence_id]);seen.add(item.evidence_id)
    supplemental=[]
    if (configuration or {}).get('research_handoff_policy')=='adrs-complete-evidence-handoff-v2':
        # A retained HTML article may contain the actual work even when the
        # transport conservatively labels it metadata_or_page_text. Presence
        # of some PDFs must not suppress every other acquired article. These
        # structural cues select identity reading; they do not certify identity.
        for item in evidence:
            meta=item.acquisition or {}
            from app.discovery_handoff import _arxiv_document
            hint=_arxiv_document(item.source_url or '')
            represented=bool(hint and hint[1] and any(
                (other:=_arxiv_document(page.source_url or '')) and other[:2]==hint[:2]
                for page in primary))
            sections=[row for row in meta.get('scientific_sections',[]) if isinstance(row,dict)
                and type(row.get('start')) is int and type(row.get('end')) is int
                and 0<=row['start']<row['end']<=len(item.content)]
            if (item.evidence_id not in seen and not represented and meta.get('coverage')!='discovery_only'
                    and meta.get('format')=='html' and len(sections)>=2
                    and re.search(r'(?im)^\s*(?:abstract|摘要)(?:[.：:\s—–-]|$)',item.content[:8000])):
                supplemental.append([item.evidence_id]);seen.add(item.evidence_id)
    if not groups:
        groups=[[item.evidence_id] for item in evidence]
        supplemental=[]
    batches = [list(dict.fromkeys(key for group in groups[index:index+2] for key in group))
        for index in range(0,len(groups),2)] or [[]]
    batches += [list(dict.fromkeys(key for group in supplemental[index:index+2] for key in group))
        for index in range(0,len(supplemental),2)]
    if configuration:
        from app.organization_identity import identity_sources
        anchors = identity_sources(configuration,[item.model_dump(mode='json') for item in evidence])
        # Use the existing first extraction call. Current official-language
        # entrances supply names, not a separate autonomous identity agent.
        names = list(dict.fromkeys(key for ids in anchors.values() for key in ids))
        batches[0] = list(dict.fromkeys([*names,*batches[0]]))
    return batches


def encoded(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def question_seed(seed, *, deep=False, complete=False, max_bytes=12000):
    """Keep every assigned deep-reading identity, without repeating attribution.

    Full validated affiliations remain in the root. Deep reading consumes the
    accepted work identity and its source mapping, not another attribution
    extraction. Actual provider admission still bounds the complete message.
    """
    value=deepcopy(seed or {})
    value.pop('pending_records',None)
    value['omitted_output_ids']=[]
    if deep or complete:
        value['outputs']=[{key:item for key,item in output.items() if key!='affiliations'}
            for output in value.get('outputs',[])]
        value['attribution_context']='server_accepted_affiliations_retained_in_root_not_reextracted_here'
        if complete:
            # Identity validation diagnostics are retained at the root; their
            # repeated serialization must not crowd out technical originals.
            fields={'evidence_ids','work_id','version','version_sources','canonical_primary_url',
                    'venue','venue_status','output_type','output_type_status','date_basis','metadata_policy'}
            value['publication_metadata']={key:{name:item for name,item in row.items() if name in fields}
                for key,row in value.get('publication_metadata',{}).items()}
    else:
        while value.get('outputs') and len(encoded(value).encode('utf-8'))>max_bytes:
            removed=value['outputs'].pop()
            value['omitted_output_ids'].append(removed['output_id'])
            value.get('publication_metadata',{}).pop(removed['output_id'],None)
    if value.get('publication_identity'):
        selected={item['output_id'] for item in value.get('outputs',[])}
        value['publication_identity']={**value['publication_identity'],
            'records':[row for row in value['publication_identity'].get('records',[]) if row['output_id'] in selected]}
    manifest={'version':QUESTION_SEED_VERSION,'selected_output_ids':[item['output_id'] for item in value.get('outputs',[])],
        'omitted_output_ids':list(value['omitted_output_ids']),
        'all_assigned_identities_required':deep or complete,'retained_seed_bytes':len(encoded(value).encode('utf-8')),
        'affiliation_details':'current_literal_identity_projection_with_full_root_records' if deep else 'included_for_selected_outputs',
        'source_reading_and_semantic_support':'not_established_by_seed_presence'}
    return value,manifest


def byte_prefix(text: str, limit: int) -> str:
    return text.encode('utf-8')[:max(0, limit)].decode('utf-8', errors='ignore')


def _paragraph_window(text, start, end):
    """Keep a hit's neighbouring conditions inside bounded paragraph units."""
    lower=max(0,start-600);upper=min(len(text),end+1200)
    before=text.rfind('\n\n',lower,start)
    after=text.find('\n\n',end,upper)
    if before>=0:lower=before+2
    if after>=0:upper=after
    return lower,upper


def reading_source_spans(reading, evidence, analysis_workflow=None):
    """Use located technical proofs as retrieval hints, never as verdicts.

    Recheck exact retained text before carrying an old card's location into a
    new writing context. No field summary is substituted for source content.
    """
    sources={source.evidence_id:source for source in evidence}
    spans={}
    from app.organization_deep_dive import PHASE_LOCATION_POLICY
    from app.phase_proofs import matches_phase_source
    strict=(((reading or {}).get('reconciliation') or {}).get('policy')==PHASE_LOCATION_POLICY
        or (analysis_workflow or {}).get('technical_proof_location_policy')==PHASE_LOCATION_POLICY)
    versions={}
    for card in (reading or {}).get('cards',[]):
        for field,statement in card.get('fields',{}).items():
            if statement.get('status')!='source_summary_requires_semantic_review':continue
            for proof in statement.get('proofs',[]):
                source=sources.get(proof.get('evidence_id'))
                start,end=proof.get('start'),proof.get('end')
                if source is None or type(start) is not int or type(end) is not int:continue
                if not 0<=start<end<=len(source.content) or source.content[start:end]!=proof.get('quote'):continue
                if strict and not matches_phase_source(source,proof,versions):continue
                spans.setdefault(source.evidence_id,[]).append((field,start,end))
    if strict or not analysis_workflow:
        return spans
    from app.organization_deep_dive import FIELDS
    from app.organization_findings import _publication_url
    by_url={}
    for source in evidence:
        if source.source_url and (source.acquisition or {}).get('coverage')!='discovery_only':
            by_url.setdefault(_publication_url(source.source_url),[]).append(source)
    for record in (analysis_workflow.get('completed') or {}).values():
        if not isinstance(record,dict):continue
        data=record.get('organization_data')
        if not isinstance(data,dict) or not isinstance(data.get('technical_cards'),list):continue
        for card in data['technical_cards'][:20]:
            if not isinstance(card,dict) or not isinstance(card.get('fields'),dict):continue
            for field,statement in card['fields'].items():
                if field not in FIELDS or not isinstance(statement,dict):continue
                if not isinstance(statement.get('proofs'),list):continue
                for proof in statement['proofs'][:5]:
                    if not isinstance(proof,dict):continue
                    if not isinstance(proof.get('evidence_id'),str):continue
                    source=sources.get(proof['evidence_id']);quote=proof.get('quote')
                    if source is None or not isinstance(quote,str) or len(quote)>2400 or len(quote.strip())<12:continue
                    if not source.source_url or (source.acquisition or {}).get('coverage')=='discovery_only':continue
                    # Layout tolerance locates actual text, never accepts the
                    # candidate summary or substitutes normalized source bytes.
                    literal_pattern=r'\s+'.join(re.escape(word) for word in quote.split())
                    parts=[]
                    for word in quote.split():
                        parts.append(r'(?:-\s*\r?\n\s*)?'.join(re.escape(char) for char in word)
                            if re.fullmatch(r'[A-Za-z]{4,64}',word) else re.escape(word).replace(r'\-',r'-\s*'))
                    pattern=r'\s+'.join(parts)
                    for current in by_url.get(_publication_url(source.source_url),[]):
                        match=re.search(literal_pattern,current.content,re.I)
                        if not match and (current.acquisition or {}).get('format')=='pdf':
                            match=re.search(pattern,current.content,re.I)
                        if match:
                            item=(field,match.start(),match.end())
                            if item not in spans.setdefault(current.evidence_id,[]):spans[current.evidence_id].append(item)
    return spans


def _ranges(source, query, deep, focus=None, located_spans=None):
    text, meta = source.content, source.acquisition or {}
    spans = []
    if deep:
        for field,start,end in located_spans or []:
            lower,upper=_paragraph_window(text,start,end)
            spans.append((field,lower,upper))
            spans.append(('retained_field_proof',lower,upper))
    for role, pattern in ROLES.items() if deep else []:
        sections = [item for item in meta.get('scientific_sections', [])
            if isinstance(item, dict) and re.search(pattern, str(item.get('label', '')), re.I)
            and isinstance(item.get('start'), int) and isinstance(item.get('end'), int)
            and 0 <= item['start'] < item['end'] <= len(text)]
        if sections:
            spans.append((role, sections[0]['start'], sections[0]['end']))
        else:
            hits = re.finditer(
                r'(?im)^[ \t]*(?:(?:\d+(?:\.\d+)*\.?|第?[一二三四五六七八九十]+[章节部分、.])[ \t]*)?'
                r'(?:[A-Za-z]+[ \t]+){0,2}(?:' + pattern + r')[A-Za-z\u3400-\u9fff :/—–-]{0,45}[ \t]*$',
                text,
            )
            hit = next((item for item in hits if item.start() >= (1200 if source_document_format(meta)=='pdf' and len(text)>5000 else 0)), None)
            if hit:
                spans.append((role, hit.start(), min(len(text), hit.start()+2800)))
    # Retrieval searches the entire retained body. Section windows alone can
    # miss an experiment's hardware/workload in an unlabelled subsection.
    lookup = query
    is_llm_serving = bool(re.search(r'\b(?:LLM|vLLM|SGLang|inference|serving|TTFT|TPOT|throughput|latency|quantization|GPU)\b|推理|吞吐|延迟|显存|大模型', query, re.I))
    if deep:
        lookup=query+' method experimental setup baseline results measurement conditions dataset samples 方法 实验 基准 结果'
        if is_llm_serving:
            lookup+=' hardware GPU model workload trace TTFT TPOT SLO'
    for item in select_excerpts(lookup, [source], max_sources=1, window=1400, windows_per_source=2):
        if item['quote'] and not any(start <= item['start'] < end for _, start, end in spans):
            spans.append(('question', item['start'], item['end']))
    if deep:
        requested=focus or tuple(CONDITION_QUERIES)
        for role in requested:
            if role=='mechanism' and focus:
                field_query='method design architecture algorithm mechanism implementation procedure model 方法 架构 算法 机制'
            elif role in CONDITION_QUERIES:field_query=CONDITION_QUERIES[role]
            else:continue
            if role!='mechanism' and is_llm_serving:
                field_query+=' GPU model workload trace latency throughput SLO'
            for item in select_excerpts(field_query,[source],max_sources=1,window=1800,windows_per_source=2):
                if item['quote']:
                    lower,upper=_paragraph_window(text,item['start'],item['end'])
                    spans.append((role,lower,upper))
    if not any(start == 0 for _, start, _ in spans):
        spans.append(('identity', 0, min(len(text), 1400)))
    # Publisher cover sheets can precede the actual title/author block. Keep
    # the next opening page as data, rather than treating a cover as the work's
    # complete attribution. This is not itself an affiliation judgement.
    pages = meta.get('pages') or []
    if source_document_format(meta)=='pdf' and len(pages)>1:
        page = pages[1]; start, end = page.get('start'), page.get('end')
        if isinstance(start,int) and isinstance(end,int) and 0<=start<end<=len(text) and not any(lower<=start<upper for _,lower,upper in spans):
            spans.append(('opening_page_continuation', start, min(end,start+1800)))
    # Prioritise explicit condition retrieval in a condition-only follow-up.
    if focus:spans.sort(key=lambda row:0 if row[0] in focus else 1)
    return spans


def _bounded_deep_excerpt(record, item, source, meta, quota, proofs):
    """Fit a literal window; a located proof is either complete or not selected."""
    lower, upper = item['start'], item['end']
    proof = next(((field, start, end) for field, start, end in proofs
        if lower <= start < end <= upper and field in item['roles']), None)

    def make(start, end):
        roles=[]
        for role, role_start, role_end in item['entries']:
            if not (start < role_end and end > role_start):
                continue
            relevant=[(a,b) for field,a,b in proofs if field==role and lower<=a<b<=upper]
            if role=='retained_field_proof':
                relevant=[(a,b) for _,a,b in proofs if lower<=a<b<=upper]
            if relevant and not any(start<=a and b<=end for a,b in relevant):
                continue
            if role not in roles:roles.append(role)
        if not roles:return None
        return {'role':roles[0], 'roles':roles, 'start':start, 'end':end,
            'quote':source.content[start:end],
            'boundary':'retained_bounded_window_not_full_section' if start==lower and end==upper
                else 'literal_window_reduced_to_fit_context',
            'pages':[p['number'] for p in meta.get('pages',[]) if isinstance(p,dict)
                and isinstance(p.get('start'),int) and isinstance(p.get('end'),int)
                and start<p['end'] and end>p['start'] and 'number' in p]}

    ceiling=quota-600
    current=len(encoded(record).encode('utf-8'))
    share=min(ceiling,current+max(800,(ceiling-current)//2))

    def fits(excerpt, limit=ceiling):
        return excerpt is not None and len(encoded({**record,'excerpts':[*record['excerpts'],excerpt]}).encode('utf-8'))<=limit

    whole=make(lower,upper)
    if fits(whole):return whole
    if proof:
        _,start,end=proof
        if not fits(make(start,end)):return None
        limit=share if fits(make(start,end),share) else ceiling
        # Grow around the entire proof, never truncate its actual source text.
        left,right=0,max(start-lower,upper-end)
        while left<right:
            size=(left+right+1)//2
            if fits(make(max(lower,start-size),min(upper,end+size)),limit):left=size
            else:right=size-1
        return make(max(lower,start-left),min(upper,end+left))
    minimum=min(upper-lower,160)
    if minimum<=0 or not fits(make(lower,lower+minimum)):return None
    limit=share if fits(make(lower,lower+minimum),share) else ceiling
    left,right=minimum,upper-lower
    while left<right:
        size=(left+right+1)//2
        if fits(make(lower,lower+size),limit):left=size
        else:right=size-1
    end=lower+left
    # Prefer a sentence or line boundary without changing the source offset.
    boundary=max(source.content.rfind(mark,lower+minimum,end) for mark in ('\n','。','. '))
    if boundary>=lower+minimum and boundary>=end-240:end=boundary+1
    return make(lower,end)


def _paper_opening(text):
    """Extract the actual abstract plus first-page affiliations, including footnotes."""
    first = text[:8500]
    abstract = re.search(r'(?im)^\s*(?:abstract\b|摘\s*要)', first[:3000])
    start = abstract.start() if abstract else 0
    end = min(len(first), start + 2500)
    boundary = re.search(r'(?im)^\s*(?:index terms|key ?words|关键词|(?:1|I)\.?\s+introduction)\b',
                         first[start:end])
    if boundary and boundary.start() > 200:
        end = start + boundary.start()
    spans = [('paper_opening', 0, end)]
    for match in re.finditer(r'(?i)\b(?:university|institute of technology)\b|大学', first):
        if match.start() > end and not any(lo <= match.start() < hi for _, lo, hi in spans):
            spans.append(('author_context', max(end, match.start()-220), min(len(first), match.end()+210)))
            if len(spans) == 3:
                break
    return spans


def evidence_context(evidence, query: str, *, deep: bool, max_bytes: int, preferred_ids=None, focus=None, identity_only=False,
                     located_spans=None, required_groups=None, packing_version=CONTEXT_PACKING_VERSION,
                     acquired_only=False, allowed_ids=None, navigation_ids=None,
                     max_sources: int | None = None, max_per_domain: int | None = None) -> tuple[str, dict]:
    """Distribute a UTF-8 payload allowance across sources, retaining exact spans.

    Omitted documents/passages remain in the task evidence. This is selection,
    never a claim of reading the full source or verifying its conclusions.
    """
    rows, omitted = [], []
    allowance = max(0, max_bytes-160)
    # Prefer useful passages from fewer sources to eight-character fragments
    # from every paper. Original citation numbers never change.
    indexed = list(enumerate(evidence, 1))
    primary = [item for item in indexed if (item[1].acquisition or {}).get('coverage') == 'full_text']
    from app.evidence_selection import source_priority,context_coverage,excerpt_anchor
    from app.evidence_ingestion import retained_evidence_identity
    priority,assessment=source_priority(evidence,query,preferred_ids=preferred_ids,identity_only=identity_only,deep=deep)
    if allowed_ids is not None:
        # Preserve global citation numbers; select within the original array.
        priority=[pair for pair in priority if pair[1].evidence_id in allowed_ids]
        assessment['assigned_primary_work_only']=True
    from app.evidence_selection import publication_leads, publication_titles
    titles = publication_titles(evidence)
    leads = publication_leads(evidence)
    if acquired_only or leads:
        # Filter ranked pairs, not the original evidence array: source numbers
        # are shared by analysis, writing, audit and historical source access.
        priority=[pair for pair in priority if pair[0] not in leads and
                  (pair[1].acquisition or {}).get('coverage')!='discovery_only']
        assessment['discovery_leads']='excluded_until_source_text_is_acquired'
    required={}
    if deep and not identity_only and packing_version==CONTEXT_PACKING_VERSION:
        for output_id,identifiers in (required_groups or {}).items():
            allowed=set(identifiers or [])
            eligible=[source.evidence_id for _,source in priority if source.evidence_id in allowed
                and (source.acquisition or {}).get('coverage')=='full_text' and source.content.strip()]
            if eligible:required[output_id]=eligible
    mandatory=[]
    for identifiers in required.values():
        if not any(item in mandatory for item in identifiers):mandatory.append(identifiers[0])
    if mandatory:
        priority=[pair for pair in priority if pair[1].evidence_id in mandatory]+[
            pair for pair in priority if pair[1].evidence_id not in mandatory]
    if navigation_ids and not identity_only:
        # Method navigation never outranks required full-text groups or the
        # explicitly assigned work, and never changes global citation IDs.
        navigation={key:index for index,key in enumerate(navigation_ids)}
        explicit=set(preferred_ids or [])
        priority=sorted(priority,key=lambda pair:(pair[1].evidence_id not in mandatory,
            pair[1].evidence_id not in explicit,navigation.get(pair[1].evidence_id,len(navigation))))
        assessment['navigation_method']='raptor_original_source_expansion'
    wide_mode = (not identity_only and allowed_ids is None and (len(evidence) >= 25 or max_bytes >= 110_000 or max_sources is not None))
    wide_selection_meta = None
    if wide_mode:
        from app.evidence_selection import select_diverse_wide_web_evidence
        eff_max_pages = int(max_sources or min(85, max(25, allowance // 2200)))
        eff_max_domain = int(max_per_domain or 5)
        diverse_pairs, wide_selection_meta = select_diverse_wide_web_evidence(
            evidence, query, max_pages=eff_max_pages, max_per_domain=eff_max_domain,
            total_budget_bytes=allowance, preferred_ids=list(dict.fromkeys([*mandatory, *(preferred_ids or [])])) or None,
        )
        # Preserve mandatory items first, followed by facet/domain-stratified wide selection
        seen_wide = {src.evidence_id for _, src in diverse_pairs}
        mand_pairs = [pair for pair in priority if pair[1].evidence_id in mandatory and pair[1].evidence_id not in seen_wide]
        retained = [*mand_pairs, *diverse_pairs][:max(len(mand_pairs), eff_max_pages)]
    else:
        retained = priority if identity_only else priority[:min(25, max(1, len(mandatory), allowance//(5500 if deep else 2400)))]
    chosen_ids = {source.evidence_id for _, source in retained}
    omitted.extend(source.evidence_id for source in evidence if source.evidence_id not in chosen_ids)
    weights={source.evidence_id:3 if (deep or identity_only) and (number,source) in primary else 1 for number,source in retained}
    # Two-pass water-filling byte allocation: short abstracts/webpages take only what they need
    # and return surplus bytes to long full-text sources instead of starving them.
    wide_excerpts = (wide_selection_meta or {}).get('excerpts_by_evidence_id') or {}
    # A deep assigned reading has to fit locators, page metadata, roles and
    # the 600-byte facet reserve as well as its literal source. Giving short
    # pages only 900 extra bytes can silently omit every page in a batch.
    overhead = 4096 if deep and allowed_ids is not None and not identity_only else 900
    needs = {
        source.evidence_id: (
            len(wide_excerpts[source.evidence_id].encode('utf-8')) + 700
            if source.evidence_id in wide_excerpts
            else len(source.content.encode('utf-8')) + overhead
        )
        for _, source in retained
    }
    quotas: dict[str, int] = {}
    remaining_budget = allowance
    unfilled = {source.evidence_id for _, source in retained}
    for _ in range(3):
        if not unfilled or remaining_budget <= 0:
            break
        w_sum = sum(weights[eid] for eid in unfilled) or 1
        settled = []
        for eid in list(unfilled):
            share = remaining_budget * weights[eid] // w_sum
            if needs[eid] <= share:
                quotas[eid] = needs[eid]
                remaining_budget -= needs[eid]
                settled.append(eid)
        if not settled:
            for eid in unfilled:
                quotas[eid] = remaining_budget * weights[eid] // w_sum
            unfilled.clear()
            break
        for eid in settled:
            unfilled.discard(eid)
    for eid in unfilled:
        quotas[eid] = remaining_budget // max(1, len(unfilled))
    for number, source in retained:
        quota=quotas.get(source.evidence_id, allowance*weights[source.evidence_id]//max(1,sum(weights.values())))
        meta = source.acquisition or {}
        retained_identity=retained_evidence_identity(source.model_dump(mode='json'))
        record = {'citation_id': number, 'evidence_id': source.evidence_id,
            'title': byte_prefix(titles.get(source.evidence_id) or source.source_title or '', 250),
            'url': byte_prefix(source.source_url or '', 1000),
            'source_coverage': meta.get('coverage', 'unspecified'),
            'source_truncated': meta.get('truncated'), 'model_read_entire_document': False,
            'structure_truncated': meta.get('structure_truncated'),
            'source_document_id': meta.get('source_document_id'), 'parse_version_id': meta.get('parse_version_id'),
            'retained_source_id':retained_identity['source_id'],'retained_version_id':retained_identity['version_id'],
            'source_type':source.source_type,'source_channel':source.source_channel,
            'collected_at':source.collected_at,'source_time_declarations':meta.get('time_declarations'),
            'chunk_reference':meta.get('chunk_reference'),
            'offset_unit': 'task_retained_evidence_character', 'excerpts': []}
        linked=[item for item in (meta.get('linked_entities') or []) if isinstance(item,dict)
            and isinstance(item.get('uri'),str) and len(item['uri'])<=300][:2]
        if linked:record['user_declared_entity_links']={'items':linked,'offset_unit':'retained_source_document_character',
            'identity_verified':False}
        image_match=meta.get('image_match')
        if isinstance(image_match,dict):record['image_locator']={'selection':image_match.get('selection'),
            'source_text_range':image_match.get('source_text_range'),'status':'search_signal_only_image_pixels_not_read'}
        beam_path=meta.get('beam_path')
        if isinstance(beam_path,dict):record['retrieval_path']={'depth':beam_path.get('depth'),
            'edge_kinds':[item.get('kind') for item in (beam_path.get('edges') or []) if isinstance(item,dict)],
            'status':'retrieval_signal_not_confirmed_identity_or_relationship'}
        if identity_only:
            pages=meta.get('pages') or []
            opening=max((page['end'] for page in pages[:2] if isinstance(page,dict)
                and isinstance(page.get('end'),int)),default=6000)
            opening=min(len(source.content),16000,opening or 6000)
            room=max(0,quota-len(encoded(record).encode('utf-8'))-240)
            quote=byte_prefix(source.content[:opening],room)
            if len(quote.encode('utf-8'))<320:omitted.append(source.evidence_id);continue
            record['excerpts']=[{'role':'publication_identity','start':0,'end':len(quote),'quote':quote,
                'opening_complete':len(quote)==opening,
                'pages':[page['number'] for page in pages if isinstance(page,dict)
                    and isinstance(page.get('start'),int) and page['start']<len(quote) and 'number' in page]}]
            while quote and len(encoded(record).encode('utf-8'))>quota:
                excess=len(encoded(record).encode('utf-8'))-quota
                quote=byte_prefix(quote,max(0,len(quote.encode('utf-8'))-excess-128))
                record['excerpts'][0].update(quote=quote,end=len(quote),opening_complete=len(quote)==opening,
                    pages=[page['number'] for page in pages if isinstance(page,dict)
                        and isinstance(page.get('start'),int) and page['start']<len(quote) and 'number' in page])
            if len(quote.encode('utf-8'))<320:omitted.append(source.evidence_id);continue
            if len(encoded(record).encode('utf-8'))<=quota:rows.append(record)
            else:omitted.append(source.evidence_id)
            continue
        ranges = _ranges(source, query, deep, focus=focus,
            located_spans=(located_spans or {}).get(source.evidence_id))
        if deep:
            # Merge overlaps once while preserving every retrieval role. A
            # single experimental paragraph often answers several fields.
            merged=[]
            for role,start,end in sorted(ranges,key=lambda row:row[1]):
                end=min(end,start+5000)
                if merged and start<=merged[-1]['end'] and max(merged[-1]['end'],end)-merged[-1]['start']<=6000:
                    merged[-1]['end']=max(merged[-1]['end'],end)
                    if role not in merged[-1]['roles']:merged[-1]['roles'].append(role)
                    merged[-1]['entries'].append((role,start,end))
                else:merged.append({'start':start,'end':end,'roles':[role],'entries':[(role,start,end)]})
            desired=list(focus or CONDITION_QUERIES)
            merged.sort(key=lambda item:('retained_field_proof' not in item['roles'],
                bool(focus and 'mechanism' in focus and 'mechanism' not in item['roles']),
                -sum(role in item['roles'] for role in desired),item['start']))
            covered=set()
            for item in merged:
                start,end=item['start'],item['end']
                if packing_version==CONTEXT_PACKING_VERSION:
                    excerpt=_bounded_deep_excerpt(record,item,source,meta,quota,
                        (located_spans or {}).get(source.evidence_id,[]))
                    if excerpt is None:continue
                else:
                    excerpt={'role':item['roles'][0],'roles':item['roles'],'start':start,'end':end,
                        'quote':source.content[start:end],'boundary':'retained_bounded_window_not_full_section',
                        'pages':[p['number'] for p in meta.get('pages',[]) if isinstance(p,dict)
                            and isinstance(p.get('start'),int) and isinstance(p.get('end'),int)
                            and start<p['end'] and end>p['start'] and 'number' in p]}
                candidate={**record,'excerpts':[*record['excerpts'],excerpt]}
                if len(encoded(candidate).encode('utf-8'))<=quota-600:
                    record=candidate;covered.update(excerpt['roles'])
            record['reading_facets']={role:'selected_window' if role in covered else 'not_selected'
                for role in desired}
            record['facet_interpretation']='retrieval_roles_not_semantic_completeness'
            if record['excerpts'] and len(encoded(record).encode('utf-8'))<=quota:rows.append(record)
            else:omitted.append(source.evidence_id)
            continue
        paper = source.evidence_id in titles
        if paper:
            opening = _paper_opening(source.content)
            ranges = opening + [part for part in ranges if part[0] == 'question'
                                and not any(lo <= part[1] < hi for _, lo, hi in opening)][:1]
        room = quota-len(encoded(record).encode('utf-8'))-len(ranges)*110
        per_window = min(2200, max(0, room//max(1, len(ranges))))
        for role, start, end in ranges:
            if paper:
                remaining = len(ranges) - len(record['excerpts']) - 1
                per_window = max(0, room - remaining * 450)
            quote = byte_prefix(source.content[start:end], per_window)
            if not quote:
                continue
            if paper:
                room -= len(quote.encode('utf-8'))
            end = start+len(quote)
            record['excerpts'].append({'role': role, 'start': start, 'end': end, 'quote': quote,
                'pages': [p['number'] for p in meta.get('pages', []) if isinstance(p, dict)
                    and isinstance(p.get('start'), int) and isinstance(p.get('end'), int)
                    and start < p['end'] and end > p['start'] and 'number' in p]})
        # Budget complete JSON records, rather than slicing JSON or locators.
        if per_window < 160 or not record['excerpts'] or len(encoded(record).encode('utf-8')) > quota:
            omitted.append(source.evidence_id)
        else:
            rows.append(record)
    by_id={source.evidence_id:source for source in evidence}
    selected_intervals={}
    for row in rows:
        source=by_id[row['evidence_id']]
        for excerpt in row['excerpts']:
            excerpt['anchor']=excerpt_anchor(source,excerpt)
        # The selected windows can be priority ordered rather than position ordered.
        intervals=[]
        for start,end in sorted((part['start'],part['end']) for part in row['excerpts']):
            if intervals and start<=intervals[-1][1]:intervals[-1]=(intervals[-1][0],max(end,intervals[-1][1]))
            else:intervals.append((start,end))
        selected_characters=sum(end-start for start,end in intervals)
        selected_intervals[row['evidence_id']]=intervals
        row['compression']={'method':'literal_extractive_windows_no_generated_summary',
            'retained_source_characters':len(source.content),'selected_unique_characters':selected_characters,
            'omitted_characters':max(0,len(source.content)-selected_characters),
            'semantic_information_loss':'not_measured'}
    omitted=list(dict.fromkeys(omitted))
    # Models need evidence and citation positions; engineering diagnostics and
    # retained-version identities stay in the research record, not writing input.
    prompt_sources=[]
    for row in rows:
        prompt_sources.append({**{key:row[key] for key in ('citation_id','evidence_id','title','url',
            'source_coverage','source_truncated','source_time_declarations') if key in row},
            'excerpts':[{key:part[key] for key in ('role','roles','start','end','quote','pages','boundary') if key in part}
                for part in row['excerpts']]})
    # A small assigned batch can have hundreds of IDs outside its scope.
    # Keep the complete omission list in the manifest, but don't spend
    # the batch's input allowance on IDs the model cannot use.
    prompt_omitted = omitted if allowed_ids is None else [eid for eid in omitted if eid in allowed_ids]
    payload = {'sources': prompt_sources, 'omitted_evidence_ids': prompt_omitted}
    while rows and len(encoded(payload).encode('utf-8')) > max_bytes:
        dropped = rows.pop()['evidence_id']
        omitted.append(dropped)
        if allowed_ids is not None:
            prompt_omitted.append(dropped)
        prompt_sources.pop()
    selected_ids={row['evidence_id'] for row in rows}
    manifest = {'sources': rows, 'omitted_evidence_ids': omitted,
        'total_sources': len(evidence), 'selected_sources': len(rows),
        'selection': 'wide_web_facet_domain_stratified' if wide_selection_meta else (
            'per_source_method_evaluation_question_windows_with_located_proof_neighbors' if located_spans
            else 'per_source_method_evaluation_question_windows'),
        **({'wide_web_diversity': {k: v for k, v in wide_selection_meta.items() if k != 'excerpts_by_evidence_id'}} if wide_selection_meta else {}),
        'source_selection':assessment,
        'conclusion_coverage': 'not_assessed', 'offset_unit': 'task_retained_evidence_character'}
    if required:
        body_roles={'method','evaluation','limitations','question','mechanism',*CONDITION_QUERIES}
        body_ids={row['evidence_id'] for row in rows if any(
            body_roles.intersection(part.get('roles',[part.get('role')])) for part in row['excerpts'])}
        manifest['required_full_text_groups']={output_id:{'eligible_evidence_ids':identifiers,
            'selected_evidence_ids':[item for item in identifiers if item in body_ids]}
            for output_id,identifiers in required.items()}
        manifest['missing_full_text_outputs']=[output_id for output_id,group in manifest['required_full_text_groups'].items()
            if not group['selected_evidence_ids']]
    if located_spans:
        manifest['located_proofs']=[{'evidence_id':key,'field':field,'start':start,'end':end,
            'selected':key in selected_ids and any(lower<=start and end<=upper
                for lower,upper in selected_intervals.get(key,[])),
            'support':'not_assessed'} for key,spans in located_spans.items() for field,start,end in spans]
    manifest['question_evidence']=context_coverage(manifest,assessment,deep=deep and not identity_only,focus=focus)
    return encoded(payload), manifest


def wide_web_facet_batches(
    evidence: list,
    query: str,
    *,
    max_pages: int = 80,
    max_per_domain: int = 5,
    batch_size: int = 10,
    max_batch_bytes: int = 28_000,
    total_budget_bytes: int = 220_000,
) -> tuple[list[dict], dict]:
    """Partition 40-100+ diverse web sources by facet into balanced map batches with zero context overflow."""
    from app.evidence_selection import select_diverse_wide_web_evidence, classify_evidence_facet, _normalized_domain

    selected_pairs, diversity_meta = select_diverse_wide_web_evidence(
        evidence,
        query,
        max_pages=max_pages,
        max_per_domain=max_per_domain,
        total_budget_bytes=total_budget_bytes,
        reserve_for_refill=max_pages > 120,
    )
    excerpts_map = diversity_meta.get('excerpts_by_evidence_id') or {}
    by_facet: dict[str, list[dict]] = {}
    for citation_num, src in selected_pairs:
        facet = classify_evidence_facet(src)
        excerpt = excerpts_map.get(src.evidence_id) or (src.content or '')[:2200]
        acquisition = src.acquisition or {}
        by_facet.setdefault(facet, []).append({
            'citation_id': citation_num,
            'source_kind': byte_prefix(str(acquisition.get('source_kind') or ''), 60),
            'indexed_date': byte_prefix(str(acquisition.get('indexed_date') or ''), 32),
            'truncated': bool(acquisition.get('truncated')),
            'evidence_id': src.evidence_id,
            'domain': _normalized_domain(src),
            'title': byte_prefix(src.source_title or '', 180),
            'url': byte_prefix(src.source_url or '', 400),
            'facet': facet,
            'excerpt': excerpt,
        })

    # Merge very small tail facets (< 3 pages) into a combined cross-facet batch unless only 1 facet exists
    small_bucket: list[dict] = []
    grouped: list[tuple[str, list[dict]]] = []
    for facet, items in sorted(by_facet.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(items) < 3 and len(by_facet) > 2:
            small_bucket.extend(items)
        else:
            grouped.append((facet, items))
    if small_bucket:
        grouped.append(('cross_facet_synthesis', small_bucket))

    batches: list[dict] = []
    target_size = max(4, min(12, int(batch_size)))
    for facet_name, items in grouped:
        current: list[dict] = []
        current_bytes = 0
        sub_idx = 0
        for item in items:
            # Clamp single item excerpt so no single source can ever exceed 40% of a batch
            max_item_bytes = max(800, int(max_batch_bytes * 0.4))
            item_excerpt = byte_prefix(item['excerpt'], max_item_bytes)
            packed_item = {**item, 'excerpt': item_excerpt}
            item_bytes = len(encoded(packed_item).encode('utf-8')) + 16
            if current and (len(current) >= target_size or current_bytes + item_bytes > max_batch_bytes):
                sub_idx += 1
                batches.append({
                    'batch_id': f'{facet_name}:{sub_idx}',
                    'facet': facet_name,
                    'sources': current,
                    'citation_ids': [row['citation_id'] for row in current],
                    'evidence_ids': [row['evidence_id'] for row in current],
                    'domains': sorted({row['domain'] for row in current}),
                    'payload_bytes': current_bytes,
                })
                current = []
                current_bytes = 0
            current.append(packed_item)
            current_bytes += item_bytes
        if current:
            sub_idx += 1
            batches.append({
                'batch_id': f'{facet_name}:{sub_idx}',
                'facet': facet_name,
                'sources': current,
                'citation_ids': [row['citation_id'] for row in current],
                'evidence_ids': [row['evidence_id'] for row in current],
                'domains': sorted({row['domain'] for row in current}),
                'payload_bytes': current_bytes,
            })

    summary = {
        'batch_count': len(batches),
        'selected_sources': len(selected_pairs),
        'unique_domains': diversity_meta.get('unique_domains', 0),
        'facet_counts': diversity_meta.get('facet_counts', {}),
        'max_batch_bytes': max_batch_bytes,
        'max_observed_batch_bytes': max((b['payload_bytes'] for b in batches), default=0),
        'diversity': {k: v for k, v in diversity_meta.items() if k != 'excerpts_by_evidence_id'},
    }
    return batches, summary


def analysis_context(text: str, max_bytes: int) -> tuple[str, int]:
    """Keep whole paragraph units distributed across H2 sections."""
    sections = re.split(r'(?m)(?=^## )', text)
    groups = [[block for block in section.split('\n\n') if block.strip()] for section in sections if section.strip()]
    selected, used = [], 0
    for depth in range(max((len(group) for group in groups), default=0)):
        for number, group in enumerate(groups):
            if depth >= len(group):
                continue
            block = group[depth]
            size = len(block.encode('utf-8'))+2
            if used+size <= max_bytes:
                selected.append((number, depth, block)); used += size
    selected.sort()
    return '\n\n'.join(row[2] for row in selected), sum(map(len, groups))-len(selected)


def fit_messages(builder, budget, purpose: str, output_tokens: int, *, max_bytes: int, request_extra=None):
    """Pack optional materials before provider admission, preserving output room.

    The existing trusted meter remains authoritative. No reservation, retries,
    token estimates masquerading as native usage, or budget reset occurs here.
    """
    allowance = max_bytes
    while True:
        messages, manifest = builder(allowance)
        bound = request_token_bound(messages, **(request_extra or {}))
        if budget is None or bound+output_tokens <= budget.available(purpose):
            manifest.update(prompt_bound=bound, requested_output_tokens=output_tokens)
            return messages, manifest
        if allowance <= 512:
            error=TokenBudgetExceeded('insufficient_context_budget')
            error.admission={'prompt_bound':bound,'requested_output_tokens':output_tokens,
                'available_tokens':budget.available(purpose),'attempted_material_bytes':allowance,
                'context_limit':getattr(budget,'context_limit',None)}
            raise error
        allowance = max(512, min(int(allowance*.75), allowance-(bound+output_tokens-budget.available(purpose))))
