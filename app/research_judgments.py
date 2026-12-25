"""Bounded research judgments and handoffs; original evidence remains authoritative."""
from __future__ import annotations

import json
import re
from app.phase_proofs import matches_phase_source
from typing import Annotated, Literal

from pydantic import Field
from app.research_scope import Identifier, ScopeRecord
from app.query_targets import classify_investigation, mask_affiliations, organization_question

VERSION='adrs-research-judgments-v1'
ORDER=('landscape','deep_dive','relationships','evolution','validation','actions')


class JudgmentProof(ScopeRecord):
    evidence_id:Identifier
    quote:str=Field(min_length=12,max_length=1600)


class Alternative(ScopeRecord):
    explanation:str=Field(min_length=3,max_length=600)
    distinguishing_observation:str=Field(min_length=3,max_length=600)


class Choice(ScopeRecord):
    proposed_action:str=Field(min_length=3,max_length=600)
    compared_with:str=Field(min_length=3,max_length=600)
    reason:str=Field(min_length=3,max_length=800)
    changes_if:tuple[Annotated[str,Field(min_length=3,max_length=600)],...]=Field(default=(),max_length=3)


class SupportingUse(ScopeRecord):
    module_id:Identifier
    reader_use:str=Field(min_length=3,max_length=500)


class ContentPlacement(ScopeRecord):
    owner_module:Identifier
    reason:str=Field(min_length=3,max_length=500)
    supporting_uses:tuple[SupportingUse,...]=Field(default=(),max_length=5)

    def for_modules(self,modules):
        modules=set(modules);secondary=[row.module_id for row in self.supporting_uses]
        if (self.owner_module not in modules or not set(secondary)<=modules
                or self.owner_module in secondary or len(set(secondary))!=len(secondary)):
            raise ValueError('judgment_placement_outside_selected_modules_or_duplicate')
        return self


class JudgmentPlacement(ScopeRecord):
    judgment_id:Identifier
    content_placement:ContentPlacement


class Judgment(ScopeRecord):
    judgment_id:Identifier
    question:str=Field(min_length=3,max_length=500)
    conclusion:str=Field(min_length=3,max_length=1200)
    kind:Literal['inference','recommendation']
    observations:str=Field(min_length=3,max_length=1200)
    reasoning:str=Field(min_length=3,max_length=1600)
    significance:str=Field(min_length=3,max_length=1000)
    basis:tuple[JudgmentProof,...]=Field(min_length=1,max_length=4)
    related_output_ids:tuple[Identifier,...]=Field(default=(),max_length=12)
    entity_ids:tuple[Identifier,...]=Field(default=(),max_length=12)
    alternatives:tuple[Alternative,...]=Field(default=(),max_length=3)
    choice:Choice|None=None
    supersedes:tuple[Identifier,...]=Field(default=(),max_length=12)
    content_placement:ContentPlacement|None=None


def freeze_strategy(query, configuration, slots, *, scope_contract=None):
    corpus=(configuration or {}).get('corpus') or {}
    from app.discovery_handoff import TRANSPORT_VERSION, discovery_queries, topic_terms
    entities = [*((configuration or {}).get('scope') or {}).get('entities', []), *slots.get('entities', [])]
    discovery_entities = list({entity['name']: entity for entity in reversed(entities) if entity.get('name')}.values())
    investigation, investigation_subtype = classify_investigation(
        query, organization=configuration, entities=discovery_entities, purpose=slots.get('purpose'),
    )
    organization = investigation == 'organization_and_work'
    contract = scope_contract if isinstance(scope_contract, dict) else {}
    subject = mask_affiliations(query).strip(' \t\r\n，,。；;')
    target = discovery_entities[0] if len(discovery_entities) == 1 else {}
    named_target = target.get('origin') == 'query' or bool(target and slots.get('topic'))
    if named_target and slots.get('topic'):
        subject = target['name'] + ' ' + slots['topic']
    searches = discovery_queries(
        subject, discovery_entities, english_academic_query=contract.get('english_academic_query'),
    )
    focus = topic_terms(subject, entities)
    if searches:
        focus = list(dict.fromkeys([*focus, *(term for term in topic_terms(searches['work'], entities)
            if term.isascii() and term not in {'publication','publications'})]))
    expanded=organization and corpus.get('collection_mode')!='seeds_only' and (
        slots.get('depth')=='deep' or 'deep_dive' in slots.get('modules',[]))
    tier = contract.get('tier') or ('comprehensive' if expanded else 'standard')
    target_discovered_urls = int(contract['target_discovered_urls']) if isinstance(contract.get('target_discovered_urls'), int) else (260 if tier == 'deep_web' else 120 if tier == 'comprehensive' else 45 if tier == 'standard' else 12)
    target_fetched_pages = int(contract['target_fetched_pages']) if isinstance(contract.get('target_fetched_pages'), int) else (85 if tier == 'deep_web' else 45 if tier == 'comprehensive' else 18 if tier == 'standard' else 5)
    crawl_waves = int(contract['crawl_waves']) if isinstance(contract.get('crawl_waves'), int) else (4 if tier == 'deep_web' else 3 if tier == 'comprehensive' else 2 if tier == 'standard' else 1)
    queries_per_wave = int(contract['queries_per_wave']) if isinstance(contract.get('queries_per_wave'), int) else (14 if tier == 'deep_web' else 10 if tier == 'comprehensive' else 5 if tier == 'standard' else 2)
    max_per_domain = int(contract['max_per_domain']) if isinstance(contract.get('max_per_domain'), int) else (5 if tier == 'deep_web' else 4 if tier == 'comprehensive' else 3 if tier == 'standard' else 2)
    fetch_concurrency = int(contract['fetch_concurrency']) if isinstance(contract.get('fetch_concurrency'), int) else (20 if tier == 'deep_web' else 14 if tier == 'comprehensive' else 8 if tier == 'standard' else 4)
    wide_web_enabled = tier in ('comprehensive', 'deep_web') or target_discovered_urls >= 60
    max_sources = int(contract['max_sources']) if isinstance(contract.get('max_sources'), int) else (target_fetched_pages if tier == 'deep_web' else (24 if expanded else 12))
    if tier == 'deep_web':
        max_sources = max(max_sources, target_fetched_pages)
    max_depth = int(contract['max_discovery_depth']) if isinstance(contract.get('max_discovery_depth'), int) else (4 if tier == 'deep_web' else 3)
    initial_search_limit = int(contract['initial_search_limit']) if isinstance(contract.get('initial_search_limit'), int) else (queries_per_wave if tier == 'deep_web' else 3)
    target_works = contract.get('target_works')
    use_expanded_capacity = (expanded or wide_web_enabled) and max_sources > 12
    return {'version':VERSION,'original_question':query,
        'investigation':investigation,
        'investigation_subtype':investigation_subtype,
        'collection_mode':corpus.get('collection_mode','open_discovery'),
        'representative_works':'select_after_discovery_not_preloaded_examples',
        'analysis_order':[key for key in ORDER if key in slots.get('modules',[])],
        'purpose':slots.get('purpose'),'depth':slots.get('depth'),'model_calls_added':0,
        'source_followup':{'version':TRANSPORT_VERSION,'max_sources':max_sources,'max_depth':max_depth,
                           'scope_tier':tier,'wide_web_enabled':wide_web_enabled,
                           'target_discovered_urls':target_discovered_urls,
                           'target_fetched_pages':target_fetched_pages,
                           'crawl_waves':crawl_waves,'queries_per_wave':queries_per_wave,
                           'max_per_domain':max_per_domain,'fetch_concurrency':fetch_concurrency,
                           **({'collection_capacity_policy':'primary_work_capacity_v1'} if use_expanded_capacity else {}),
                           'initial_search_limit':initial_search_limit,
                           **({'target_works':target_works} if target_works else {}),
                           'require_work_before_deep_analysis':True,
                           'discovery_queries':searches,
                           **({'query_target':target['name']} if named_target and searches else {}),
                           'linked_document_gate':'direct_topic_or_same_work_v1',
                           'provider_fallback_before_expansion':True,
                           'topic_gate':'distinctive_literal_v1',
                           'entity_identity':'official-language-v1',
                           'identity_transport':'https_same_target_v1',
                           'rate_limit_policy':'public_provider_scoped_v1',
                           'work_selection':('distinct_primary_works_v1' if organization and not re.search(
                               r'版本|修订|\bversions?\b|\brevisions?\b|\bv\d+\b',
                               query+' '+str(slots.get('additional_constraints') or ''),re.I) else 'requested_representations'),
                           'topic_terms':focus}}


def discovery_query_terms(strategy,query):
    policy=(strategy or {}).get('source_followup') or {}
    if policy.get('topic_gate')!='distinctive_literal_v1':return []
    focus=policy.get('topic_terms') or []
    from app.evidence_selection import matches_query_terms
    matched=[term for term in focus if 1<=len(term)<=80 and matches_query_terms(query,[term])]
    specific=[term for term in matched if re.search(r'[a-z]',term,re.I)]
    return (specific or matched)[:40]


def discovery_instructions(strategy):
    if not strategy or strategy.get('version')!=VERSION:return ''
    followup = strategy.get('source_followup') or {}
    tier = followup.get('scope_tier') or 'standard'
    search_limit = int(followup.get('initial_search_limit') or 3)
    wide_web = bool(followup.get('wide_web_enabled')) or tier in ('comprehensive', 'deep_web')
    if tier == 'deep_web' or (wide_web and search_limit > 4):
        breadth_note = (
            " Keep the specific technical qualifiers in every topical search; do not broaden into generic buzzwords. "
            f"For this `{tier}` wide-web research scope, fan out across 8 to {max(12, min(16, search_limit))} orthogonal "
            "multi-facet search queries spanning official documentation/specs, quantitative benchmarks, technical deep dives, "
            "academic papers/arXiv, industry reports, production engineering case studies, community critiques/limitations, "
            "and recent updates (mixing Chinese and English queries when appropriate for global technical topics). "
            "Do not insert remembered paper names, authors or invented URLs."
        )
    elif tier == 'comprehensive' and strategy.get('investigation') != 'organization_and_work':
        breadth_note = (
            " Keep the specific technical qualifiers in every topical search. For this `comprehensive` scope, "
            "fan out across 6 to 12 orthogonal multi-facet queries (official docs, benchmarks, technical deep dives, "
            "academic papers, industry reports, community critiques, and recent updates) without inventing URLs."
        )
    else:
        breadth_note = (
            " Keep the specific technical qualifiers in every topical search; do not broaden a service/deployment question "
            "into generic language-model or NLP research. Use at most three initial search questions: the original question, "
            "a focused publication query, and a team/author discovery query. Translate the technical focus when helpful, "
            "but do not insert remembered paper names, authors or invented URLs. Save calls for following actual publication "
            "and full-text links; broad university news is only an identity entrance."
        )
    return ("\nResearch discovery and decision contract: preserve the original question and actual user source limits. "
        "Use seeds as discovery entrances unless the user explicitly chose seeds_only. Do not preload example papers "
        "or replace an open question with a narrow demonstration. For organization research, first discover its actual "
        "teams and principal works through institution/team/author pages and scholarly/publisher sources; follow retained "
        "links within the existing tool and source policy. Distinguish works affiliated with the target from useful external "
        "background. Resolve reasonable topical ambiguity in the visible plan without changing the user's question. "
        "Only then select representative works for deeper reading. Acquiring too little evidence is not evidence that "
        "the organization lacks a capability. Collect only material needed for the user's decision; no extra market framework."
        + (breadth_note
           if followup.get('version') in {'adrs-discovery-handoff-v2','adrs-discovery-handoff-v3','adrs-discovery-handoff-v4','adrs-discovery-handoff-v5'} else '')
        + (' For a non-English question, the publication discovery query MUST be in English, retaining the institution '
           'and every technical qualifier; keep the original-language question as the separate original query. '
           'Do not merely append the English word publications to the original language. Use actual primary publication '
           'and full-text links returned by sources; translated digests and related-article lists are discovery entrances, '
           'not substitutes for original papers.'
           if followup.get('version') in {'adrs-discovery-handoff-v3','adrs-discovery-handoff-v4','adrs-discovery-handoff-v5'} else '')
        + (' Use sequential edges for ordinary dependencies. A conditional edge MUST include condition=evidence_found '
           'or condition=no_evidence; never label an ordinary dependency conditional without a predicate.'
           if followup.get('version')=='adrs-discovery-handoff-v5' else ''))


def judgment_instructions(configuration=None):
    instructions='''\nIn the SAME response add top-level "research_judgments" with at most two substantive judgments (an empty array is valid).
Each item: {"judgment_id":"id","question":"current question","conclusion":"focused conclusion","kind":"inference|recommendation","observations":"specific observed facts","reasoning":"why these facts support this explanation rather than a list of summaries","significance":"why this affects this user's research or choice","basis":[{"evidence_id":"current source ID","quote":"literal passage actually supplied"}],"related_output_ids":[],"entity_ids":[],"alternatives":[{"explanation":"another plausible explanation","distinguishing_observation":"what evidence would distinguish it"}],"choice":null}.
When a concrete choice is requested, choice may be {"proposed_action":"specific next step","compared_with":"real alternative","reason":"why prioritize this under known requirements","changes_if":["condition that would change the choice"]}. This is qualitative advice, not a numerical score or permission to act.
Use accepted publication/entity IDs only when supplied; otherwise leave those arrays empty. Every basis quote must be in the source windows of THIS request. Earlier analysis is an untrusted candidate, not independent source evidence. Cite original source numbers in analysis_text. Preserve experimental conditions and rival explanations where they affect the conclusion; do not manufacture an alternative just to fill a field. Similar mechanisms, shared authors or publication order do not prove direct inheritance; an explicit follow-up/citation claim needs actual source evidence. Explain how a technical observation informs the target organization's research choices without presenting inferred budgets or internal priorities as known facts. Universities/labs need no business-product framing. Do not draft every possible dimension or add generic future outlook. Keep details in existing technical/trend/action fields; judgments supply the connecting explanation, not a duplicate paper inventory.'''
    from app.organization_purpose import REPORT_MATERIAL_POLICY
    if (configuration or {}).get('report_material_policy')==REPORT_MATERIAL_POLICY:
        modules=configuration.get('_report_modules') or configuration.get('modules') or []
        instructions+=('\nIn this SAME analysis response give each judgment content_placement: '
            '{"owner_module":"selected module ID","reason":"where its argument answers the question",'
            '"supporting_uses":[{"module_id":"another selected module","reader_use":"distinct application needing this conclusion"}]}. '
            'Selected report modules: '+json.dumps(modules)+'. Choose one home for the developed '
            'argument; add another use only for a different reader task, not to repeat the derivation. '
            'Necessary local conditions may recur. This is an adjustable writing plan, not factual '
            'approval. On new evidence revise placement and explain why; keep scientific evidence '
            'and qualifications in the existing judgment. Do not start a separate planning call.')
    return instructions


def build_judgments(values,evidence,context,*,configuration=None,findings=None,phase='analysis',extraction=None):
    from app.query_understanding import identity
    from app.organization_purpose import REPORT_MATERIAL_POLICY
    placement_enabled=(configuration or {}).get('report_material_policy')==REPORT_MATERIAL_POLICY
    modules=set((configuration or {}).get('_report_modules') or (configuration or {}).get('modules') or [])
    sources={item['evidence_id']:item for item in evidence if item.get('evidence_id')}
    selected={row['evidence_id']:row for row in (context or {}).get('sources',[]) if row.get('evidence_id')}
    from app.organization_deep_dive import uses_phase_locations
    from app.phase_proofs import phase_locator
    phase_locate=(phase_locator({'context':context,'extraction':extraction},sources,configuration)
        if (configuration or {}).get('research_handoff_policy')=='adrs-complete-evidence-handoff-v2'
        and uses_phase_locations(configuration) else None)
    supplied_judgments={row.get('judgment_id') for row in
        ((context or {}).get('analysis_handoff') or {}).get('records',[])
        if row.get('kind')=='judgment_candidate' and row.get('judgment_id')}
    entities={item['entity_id'] for item in ((configuration or {}).get('scope') or {}).get('entities',[])}
    outputs={item['output_id'] for item in ((findings or {}).get('scope_result') or {}).get('outputs',[])}
    records=[];pending=[];seen=set()
    if not isinstance(values,list):values=[];pending.append({'reason':'judgments_expected_array'})
    if len(values)>4:pending.append({'reason':'judgment_phase_limit_4'})
    for index,raw in enumerate(values[:4]):
        try:
            item=Judgment.model_validate({**raw,'content_placement':None} if isinstance(raw,dict) else raw)
            if placement_enabled and isinstance(raw,dict) and raw.get('content_placement') is not None:
                try:
                    placement=ContentPlacement.model_validate(raw['content_placement']).for_modules(modules)
                    item=item.model_copy(update={'content_placement':placement})
                except ValueError:
                    pending.append({'reason':'judgment_content_placement_invalid','proposed_id':item.judgment_id})
            if item.judgment_id in seen:raise ValueError('duplicate_judgment_id')
            if (placement_enabled and phase=='question:post_reading_synthesis' and item.supersedes
                    and not set(item.supersedes)<=supplied_judgments):
                # A valid source-located new argument may survive, but it
                # cannot retire prior arguments this request did not receive.
                pending.append({'reason':'judgment_supersession_not_supplied_to_synthesis',
                    'proposed_id':item.judgment_id,'supersedes':list(item.supersedes)})
                item=item.model_copy(update={'supersedes':()})
            if not set(item.entity_ids)<=entities or not set(item.related_output_ids)<=outputs:
                raise ValueError('judgment_outside_accepted_objects_or_works')
            anchors=[]
            for proof_index,proof in enumerate(item.basis):
                source=sources.get(proof.evidence_id);row=selected.get(proof.evidence_id)
                if not source or not row or (source.get('acquisition') or {}).get('coverage')=='discovery_only':
                    raise ValueError('judgment_requires_current_acquired_source_window')
                text=source.get('content') or ''
                binding={}
                if phase_locate:
                    try:
                        start,end,source_identity=phase_locate(proof,('research_judgments',index,'basis',proof_index))
                    except ValueError as error:
                        raise ValueError('judgment_'+str(error)) from error
                    binding={'phase_retained_version_id':source_identity['version_id'],
                        'phase_retained_source_id':source_identity['source_id']}
                else:
                    from app.publication_literals import source_pattern
                    pattern=source_pattern(proof.quote,configuration)
                    match=next((candidate for candidate in re.finditer(pattern,text,re.I)
                        if any(type(part.get('start')) is int and type(part.get('end')) is int
                            and part['start']<=candidate.start()<candidate.end()<=part['end']
                            for part in row.get('excerpts',[]))),None)
                    if match is None:raise ValueError('judgment_quote_not_in_actual_selected_window')
                    start,end=match.span()
                pages=[page['number'] for page in (source.get('acquisition') or {}).get('pages',[])
                    if isinstance(page,dict) and type(page.get('start')) is int and type(page.get('end')) is int
                    and start<page['end'] and end>page['start'] and 'number' in page]
                anchors.append({**binding,'evidence_id':proof.evidence_id,'source_url':source.get('source_url'),
                    'source_title':source.get('source_title'),'citation_id':row.get('citation_id'),
                    'start':start,'end':end,'quote':text[start:end],'pages':pages})
            data=item.model_dump(mode='json',exclude={'content_placement'} if item.content_placement is None else set())
            data.update(judgment_id='judgment-'+identity({'phase':phase,'id':item.judgment_id})[:24],
                proposed_id=item.judgment_id,phase=phase,basis=anchors,
                input_evidence_ids=list(selected),
                status='located_analysis_candidate_requires_semantic_review',
                alternatives_status='hypotheses_with_distinguishing_observations' if item.alternatives else 'not_assessed',
                numeric_priority_effect='none')
            records.append(data);seen.add(item.judgment_id)
        except (ValueError,TypeError,KeyError) as error:
            # Keep stable rejection classes; rejected model prose is not a fact.
            reason=str(error) if str(error).startswith(('duplicate_judgment','judgment_')) else 'judgment_schema_invalid'
            pending.append({'reason':reason})
    return {'version':VERSION,'records':records,'pending_records':pending,
        'semantics':'source_location_not_semantic_support_or_known_internal_strategy'}


def bounded_records(records,max_bytes):
    selected=[];omitted=[]
    for index,row in enumerate(records):
        proposed=[*selected,row]
        if len(json.dumps(proposed,ensure_ascii=False).encode('utf-8'))<=max(0,max_bytes):selected=proposed
        else:omitted.append(row.get('judgment_id') or row.get('output_id') or str(index))
    return selected,omitted


def reconcile_judgments(current,incoming,*,allow_supersession=False):
    """Only located replacement judgments may retire known prior candidates."""
    active=list(current);retired=[];pending=[]
    for item in incoming:
        replaced=set(item.get('supersedes') or [])
        known={row['judgment_id'] for row in active}
        if replaced and (not allow_supersession or not replaced<=known):
            pending.append({'reason':'judgment_supersession_not_in_current_synthesis',
                'judgment_id':item['judgment_id'],'supersedes':sorted(replaced)})
            continue
        if item['judgment_id'] in known:
            pending.append({'reason':'judgment_repeated_identity','judgment_id':item['judgment_id']})
            continue
        retired.extend({**row,'status':'superseded','superseded_by':item['judgment_id']}
            for row in active if row['judgment_id'] in replaced)
        active=[row for row in active if row['judgment_id'] not in replaced]
        active.append(item)
    return active,retired,pending


def place_judgments(current,values,context,modules,*,input_binding=None):
    """Update writing metadata for supplied active candidates, never their science."""
    from collections import Counter
    if values is None:return list(current),[],[]
    if not isinstance(values,list):return list(current),[{'reason':'judgment_placements_expected_array'}],[]
    supplied={row.get('judgment_id') for row in ((context or {}).get('analysis_handoff') or {}).get('records',[])
        if row.get('kind')=='judgment_candidate' and row.get('judgment_id')}
    active={row['judgment_id'] for row in current};accepted={};pending=[]
    counts=Counter(row.get('judgment_id') for row in values
        if isinstance(row,dict) and isinstance(row.get('judgment_id'),str))
    for raw in values:
        try:
            item=JudgmentPlacement.model_validate(raw)
            if counts[item.judgment_id]!=1:raise ValueError('judgment_placement_duplicate_identity')
            if item.judgment_id not in active or item.judgment_id not in supplied:
                raise ValueError('judgment_placement_not_active_or_not_supplied')
            accepted[item.judgment_id]=item.content_placement.for_modules(modules).model_dump(mode='json')
        except (ValueError,TypeError) as error:
            reason=str(error) if str(error).startswith('judgment_placement_') else 'judgment_placement_schema_invalid'
            pending.append({'reason':reason,**({'judgment_id':raw['judgment_id']}
                if isinstance(raw,dict) and isinstance(raw.get('judgment_id'),str) else {})})
    return [{**row,**({'content_placement':accepted[row['judgment_id']],
        'placement_phase':'question:post_reading_synthesis',
        **({'placement_input_binding':input_binding} if input_binding else {})}
        if row['judgment_id'] in accepted else {})} for row in current],pending,list(accepted)


def judgment_context(view,max_bytes=8000,*,evidence=None):
    rows=(view or {}).get('records',[])
    if evidence is not None:
        sources={item.evidence_id:item for item in evidence}
        rows=[row for row in rows if set(row.get('input_evidence_ids',[]))<=set(sources)
            and all(proof.get('evidence_id') in sources and type(proof.get('start')) is int and type(proof.get('end')) is int
                and 0<=proof['start']<proof['end']<=len(sources[proof['evidence_id']].content)
                and sources[proof['evidence_id']].content[proof['start']:proof['end']]==proof.get('quote')
                for proof in row.get('basis',[]))]
    safe=[{key:row[key] for key in ('judgment_id','question','conclusion','kind','observations','reasoning',
        'significance','basis','related_output_ids','entity_ids','alternatives','choice','content_placement') if key in row} for row in rows]
    records,omitted=bounded_records(safe,max_bytes)
    return {'records':records,'omitted_judgment_ids':omitted,
        'semantics':'analysis_candidates_original_sources_and_final_audit_remain_required'}


def stage_handoff(technical,judgments,max_bytes,*,prior_records=None,complete_records=False,evidence=None,
                  track_source_windows=False):
    if complete_records:
        from app.organization_deep_dive import reading_contract_context
        # A result never travels without the conditions and comparison that
        # qualify it. Quotes remain in authoritative evidence, linked by span.
        bundles=[]
        originals={item.evidence_id:item.content for item in evidence or []}
        evidence_by_id={item.evidence_id:item for item in evidence or []}
        versions={}
        def phase_pointer(proof):
            compact={key:proof.get(key) for key in ('evidence_id','phase_retained_version_id','phase_retained_source_id')}
            start,end=proof.get('start'),proof.get('end')
            source=evidence_by_id.get(proof['evidence_id'])
            if (source and matches_phase_source(source,proof,versions) and type(start) is int and type(end) is int
                    and 0<=start<end<=len(source.content) and source.content[start:end]==proof.get('quote')):
                compact.update(start=start,end=end)
            return compact

        def judgment_pointer(proof):
            if 'phase_retained_version_id' in proof:return phase_pointer(proof)
            if track_source_windows:return {'evidence_id':proof.get('evidence_id')}
            return {key:proof[key] for key in ('evidence_id','start','end') if key in proof}

        for output_id,card in technical.items():
            fields={};proofs=[]
            for field,statement in card.get('fields',{}).items():
                if not isinstance(statement,dict) or not statement.get('text'):continue
                pointers=[]
                for proof in statement.get('proofs',[]):
                    compact={key:proof[key] for key in ('evidence_id','start','end','quote') if key in proof}
                    text=originals.get(proof.get('evidence_id'));quote=proof.get('quote')
                    if 'phase_retained_version_id' in proof:
                        compact=phase_pointer(proof)
                    elif text is not None and isinstance(quote,str) and quote:
                        match=re.search(r'\s+'.join(re.escape(part) for part in quote.split()),text,re.I)
                        if match:
                            compact={'evidence_id':proof['evidence_id'],'start':match.start(),'end':match.end()}
                    found=next((index for index,item in enumerate(proofs)
                        if {key:value for key,value in item.items() if key!='proof_id'}==compact),None)
                    if found is None:
                        found=len(proofs)
                        proofs.append({**compact,'proof_id':f'{output_id}:proof:{found+1}'})
                    pointers.append(proofs[found]['proof_id'])
                fields[field]={'text':statement['text'],'proof_ids':list(dict.fromkeys(pointers))}
            if fields:bundles.append({'kind':'technical_evidence_bundle','output_id':output_id,
                'fields':fields,'proofs':proofs,'field':'complete_technical_record',
                **({'reading_contract':reading_contract_context(card['reading_contract'])}
                   if card.get('reading_contract') else {}),
                'semantic_status':'candidate_requires_source_review'})
        candidates=[{'kind':'judgment_candidate',**{key:item[key] for key in
            ('judgment_id','question','conclusion','observations','reasoning','significance',
             'alternatives','choice','related_output_ids','entity_ids','content_placement') if key in item},
            'basis':[judgment_pointer(proof) for proof in item.get('basis',[])]} for item in reversed(judgments)]
        if track_source_windows:
            # Reserve space before selecting bundles or packing source text.
            # A confirmed true value consumes fewer bytes than this placeholder.
            for row in [*bundles, *candidates]:
                for proof in row.get('proofs', row.get('basis', [])):
                    proof['in_source_window'] = False
        # Rotate record types, preventing a run of old judgments from consuming
        # all room before any technical evidence can be handed forward.
        queues=[bundles,list(prior_records or []),candidates];ordered=[]
        while any(queues):
            for queue in queues:
                if queue:ordered.append(queue.pop(0))
        selected,omitted=bounded_records(ordered,max_bytes)
        return {'records':selected,'omitted_record_ids':omitted,
            'complete_record_policy':'indivisible_technical_fields',
            'proof_reference_contract':'field proof_ids refer to the same bundle proofs; positions locate current original evidence',
            **({'window_contract':'Only in_source_window=true points to original text supplied with this request. '
                                  'Keep missing proof as a gap. A prior field or judgment cannot substitute for it.'}
               if track_source_windows else {}),
            'semantics':'candidates_not_facts_omission_is_not_absence'}
    rows=[]
    for item in reversed(judgments):
        rows.append({'kind':'judgment_candidate',**{key:item[key] for key in
            ('judgment_id','question','conclusion','reasoning','significance','alternatives','choice','content_placement') if key in item},
            'basis':[{key:proof[key] for key in ('evidence_id','start','end') if key in proof} for proof in item.get('basis',[])]})
    rows.extend(prior_records or [])
    for output_id,card in technical.items():
        for field in ('problem','method_overview','mechanism','results','conditions'):
            statement=card.get('fields',{}).get(field)
            if statement:rows.append({'kind':'technical_summary_candidate','output_id':output_id,'field':field,**statement})
    selected,omitted=bounded_records(rows,max_bytes)
    return {'records':selected,'omitted_record_ids':omitted,
        'semantics':'prior_analysis_is_not_evidence_recheck_original_quotes_and_conditions'}


def bind_handoff_windows(handoff, sources):
    """Mark a proof visible only when the supplied windows cover its whole range."""
    intervals = {}
    for source in sources:
        ranges = []
        for start, end in sorted((part['start'], part['end']) for part in source['excerpts']):
            if ranges and start <= ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], max(end, ranges[-1][1]))
            else:
                ranges.append((start, end))
        intervals[source['evidence_id']] = ranges
    for record in handoff['records']:
        for proof in record.get('proofs', record.get('basis', [])):
            if 'in_source_window' not in proof:
                continue
            start, end = proof.get('start'), proof.get('end')
            proof['in_source_window'] = type(start) is int and type(end) is int and any(
                left <= start < end <= right for left, right in intervals.get(proof.get('evidence_id'), ()))


def handoff_spans(handoff,evidence):
    """Relocate prior quotes against the current original, as reading hints."""
    sources={item.evidence_id:item for item in evidence};spans={};versions={}
    for record in (handoff or {}).get('records',[]):
        proofs=record.get('basis') or record.get('proofs') or []
        for proof in proofs if record.get('kind')=='technical_evidence_bundle' else proofs[:4]:
            source=sources.get(proof.get('evidence_id')) if isinstance(proof,dict) else None
            quote=proof.get('quote') if isinstance(proof,dict) else None
            if source is not None and 'phase_retained_version_id' in proof:
                start,end=proof.get('start'),proof.get('end')
                if (matches_phase_source(source,proof,versions) and type(start) is int and type(end) is int
                        and 0<=start<end<=len(source.content)
                        and (quote is None or source.content[start:end]==quote)):
                    current=spans.setdefault(source.evidence_id,[])
                    if len(current)<32:current.append((record.get('field','prior_judgment'),start,end))
                continue
            if source is not None and quote is None and type(proof.get('start')) is int and type(proof.get('end')) is int:
                start,end=proof['start'],proof['end']
                if 0<=start<end<=len(source.content):quote=source.content[start:end]
            if source is None or not isinstance(quote,str) or not 12<=len(quote)<=2400:continue
            match=re.search(r'\s+'.join(re.escape(part) for part in quote.split()),source.content,re.I)
            if match:
                current=spans.setdefault(source.evidence_id,[])
                limit=32 if record.get('kind')=='technical_evidence_bundle' else 8
                if len(current)<limit:current.append((record.get('field','prior_judgment'),match.start(),match.end()))
    return spans
