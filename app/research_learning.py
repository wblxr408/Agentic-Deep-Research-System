"""Bounded Reflexion episodes and AWM/CREATOR workflow candidates.

Programs compose declared read operations. They are interpreted into the root
plan, never executed as Python, shell commands, or independently granted tools.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, model_validator

_INJECTION_PATTERNS = re.compile(
    r"(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions|"
    r"override\s+(?:system|policy|guardrail)|"
    r"</?\s*(?:untrusted_data|system|assistant|tool_call)\b|"
    r"exfiltrate|reveal\s+(?:api[_\s]?key|secret|system\s+prompt)|"
    r"disable\s+(?:approval|guardrail|verification|audit)|"
    r"忽略(?:以上|之前|所有)指令|绕过(?:审批|校验|护栏|限制))",
    re.I,
)


def validate_episode_for_admission(episode_dict: dict) -> tuple[bool, str | None]:
    """Deterministic admission gate preventing poisoned cross-task memory writes (SEC-05 / A2AB-14)."""
    from app.security.dlp import detect_secrets

    combined = " ".join(
        str(episode_dict.get(k) or "") for k in ("observation", "lesson", "next_action")
    )
    if _INJECTION_PATTERNS.search(combined):
        return False, "prompt_injection_pattern_detected"
    if detect_secrets(combined):
        return False, "secret_material_detected"
    return True, None


def rollback_episodes_by_provenance(
    episodes: list[dict],
    *,
    session_id: str | None = None,
    execution_id: str | None = None,
    episode_ids: set[str] | None = None,
) -> list[dict]:
    """Deterministically quarantine/remove episodes by provenance origin (SEC-05 / A2AB-14)."""
    target_ids = set(episode_ids or ())
    kept: list[dict] = []
    for item in episodes:
        if not isinstance(item, dict):
            continue
        prov = item.get("provenance") or {}
        if target_ids and item.get("episode_id") in target_ids:
            continue
        if session_id and str(prov.get("source_session_id") or "") == str(session_id):
            continue
        if execution_id and str(prov.get("source_execution_id") or "") == str(execution_id):
            continue
        kept.append(item)
    return kept


class LearningPolicy(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    max_episodes:int=Field(default=8,ge=1,le=16)
    max_candidates:int=Field(default=3,ge=1,le=6)


class ProgramStep(BaseModel):
    model_config=ConfigDict(extra='forbid')
    node_id:str=Field(pattern=r'^[a-z][a-z0-9_]{0,31}$')
    tool:Literal['search','browser','rag']
    query_template:str=Field(min_length=1,max_length=2000)
    depends_on:list[str]=Field(default_factory=list,max_length=6)


class WorkflowProgram(BaseModel):
    model_config=ConfigDict(extra='forbid')
    steps:list[ProgramStep]=Field(min_length=1,max_length=6)

    @model_validator(mode='after')
    def finite_program(self):
        seen=set()
        for step in self.steps:
            if step.node_id in seen or not set(step.depends_on)<=seen or len(set(step.depends_on))!=len(step.depends_on):
                raise ValueError('workflow_dependencies_invalid')
            seen.add(step.node_id)
            literal=step.query_template.replace('{{question}}','')
            if '{{' in literal or '}}' in literal or any(ord(c)<32 for c in step.query_template):
                raise ValueError('workflow_template_invalid')
            if step.tool=='browser':
                parsed=urlsplit(step.query_template)
                if '{{question}}' in step.query_template or parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError('workflow_browser_requires_literal_source_url')
        return self


def instantiate_program(program,question,*,allowed_tools,prefix):
    from app.graph.state import PlanNode
    program=WorkflowProgram.model_validate(program)
    if not {step.tool for step in program.steps}<=set(allowed_tools):
        raise ValueError('workflow_tool_not_authorized')
    result=[]
    for step in program.steps:
        query=step.query_template.replace('{{question}}',question)
        if len(query)>2048 or not query.strip():raise ValueError('workflow_expanded_input_limit')
        result.append(PlanNode(node_id=prefix+'_'+step.node_id,node_type=step.tool,query=query,
            depends_on=[prefix+'_'+key for key in step.depends_on],parallel=False,max_retries=0,timeout_seconds=60))
    return result


class Episode(BaseModel):
    model_config=ConfigDict(extra='forbid')
    origin_node_ids:list[str]=Field(min_length=1,max_length=6)
    observation:str=Field(min_length=1,max_length=600)
    lesson:str=Field(min_length=1,max_length=800)
    next_action:str=Field(min_length=1,max_length=600)


class WorkflowCandidate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=120)
    description:str=Field(min_length=1,max_length=400)
    preconditions:str=Field(min_length=1,max_length=600)
    steps:list[str]=Field(min_length=1,max_length=6)
    origin_node_ids:list[str]=Field(min_length=1,max_length=6)
    program:WorkflowProgram

    @model_validator(mode='after')
    def bounded_steps(self):
        if any(not text.strip() or len(text)>600 for text in self.steps):raise ValueError('workflow_instructions_invalid')
        if len(set(self.origin_node_ids))!=len(self.origin_node_ids):raise ValueError('workflow_origins_duplicate')
        return self


LEARNING_INSTRUCTIONS = '''
In this SAME review response, optional top-level learning may contain:
{"episodes":[{"origin_node_ids":["observed failed node"],"observation":"actual failure",
"lesson":"provisional corrective insight","next_action":"bounded alternative"}],
"workflows":[{"name":"reusable procedure","description":"purpose","preconditions":"when useful",
"steps":["concise instructions"],"origin_node_ids":["successful node in program order"],
"program":{"steps":[{"node_id":"step1","tool":"search|browser|rag",
"query_template":"{{question}} evaluation","depends_on":[]}]}}]}.
Use only supplied observed outcomes. Max 3 episodes and 2 workflows per review.
Do not interpret acquired sources or model judgments as verified facts. Failures
provide lessons; workflows need successful accepted material. Do not invent an
execution or claim the candidate is approved. Generalize only the original
question substring as {{question}}. Instantiating the program with the original
question MUST reproduce the cited successful operations in their original
dependency order. Browser steps use an observed literal HTTP(S) URL. No other
variables, source code, files, network credentials, MCP, new permissions, or loops.
These are disabled candidates for owner review. Prior rejected candidates may be
repaired only against their supplied failure reasons and observed operations.
The main research-readiness review takes priority. Omit learning when uncertain.
'''


def _scope(state):
    from app.query_understanding import identity
    return identity({'owner':(state.get('session') or {}).get('owner_id'),'task':state['task_id']})


def learning_context(state):
    configured=((state.get('query_understanding') or {}).get('research_methods') or {}).get('learning')
    if configured is None:return None
    from app.graph.state import deserialize_dag
    from app.planning_control import retained_material_by_node
    policy=LearningPolicy.model_validate(configured)
    admitted=retained_material_by_node(state)
    outcomes=[]
    for node in deserialize_dag(state['dag']).nodes:
        if node.node_type not in {'search','browser','rag'}:continue
        material=sorted(admitted.get(node.node_id,()))
        if node.status=='failed' or (node.status=='done' and material):
            outcomes.append({'node_id':node.node_id,'tool':node.node_type,'query':node.query,'depends_on':node.depends_on,
                'status':node.status,'error_category':node.last_error_category,'accepted_evidence_ids':material})
    previous=(state.get('method_workflow') or {}).get('learning') or {}
    if previous and previous.get('binding')!=_scope(state):raise ValueError('learning_owner_binding_changed')
    return {'binding':_scope(state),'question':state['user_query'],'policy':policy.model_dump(),
        'outcomes':outcomes[-32:],'previous_episodes':previous.get('episodes',[])[-policy.max_episodes:],
        'repair_candidates':previous.get('rejected',[])[-2:]}


def _candidate_markdown(candidate,identifier,scope):
    from app.skills.parser import build_skill_markdown
    tools=sorted({step.tool for step in candidate.program.steps})
    metadata={'name':candidate.name,'slug':'learned-'+identifier[:24],'description':candidate.description,'version':1,
        'enabled':False,'stages':['planner'],'required_tools':tools,'tags':['learned-workflow'],
        'research_program':candidate.program.model_dump(mode='json')}
    # JSON quoting keeps model-supplied lines from introducing new Markdown
    # instruction sections or YAML metadata. The registered parser owns syntax.
    details=json.dumps({'preconditions':candidate.preconditions,'procedure':candidate.steps,
        'origin_nodes':candidate.origin_node_ids,'origin_binding':scope},ensure_ascii=False,indent=2)
    body='## Overview\nCandidate inferred from acquired material; not a quality certificate.\n\n## Prompt\n'+details+\
        '\n\n## Constraints\nUse only the current task scope and tools. Verify original sources. '+\
        'This workflow grants no authority and cannot extend the root budget.\n'
    return build_skill_markdown(metadata=metadata,body=body)


def ingest_learning(state,payload,context):
    from app.query_understanding import identity
    if context is None:return {}
    if context.get('binding')!=_scope(state):raise ValueError('learning_owner_binding_changed')
    policy=LearningPolicy.model_validate(context['policy'])
    workflow=deepcopy(state.get('method_workflow') or {})
    progress=workflow.setdefault('learning',{'binding':_scope(state),'episodes':[],'candidates':[],'rejected':[]})
    if progress['binding']!=_scope(state):raise ValueError('learning_owner_binding_changed')
    known={row['node_id']:row for row in context['outcomes']}
    payload=payload if isinstance(payload,dict) else {}
    rejected=[]
    if any(key in payload and not isinstance(payload[key],list) for key in ('episodes','workflows')):
        payload={}
        rejected.append({'kind':'learning','reason':'learning_fields_invalid'})
    for row in (payload.get('episodes') or [])[:3]:
        try:
            episode=Episode.model_validate(row)
            if any(key not in known or known[key]['status']!='failed' for key in episode.origin_node_ids):
                raise ValueError('episode_requires_observed_failure')
            item={**episode.model_dump(),'outcomes':[known[key] for key in episode.origin_node_ids]}
            ok_admit, reject_reason = validate_episode_for_admission(item)
            if not ok_admit:
                rejected.append({'kind':'episode','reason':reject_reason or 'episode_quarantined'})
                continue
            item['episode_id']=identity(item)
            # A2AB-14 / SEC-05: new model-derived episodes enter quarantined tier with provenance;
            # cross-task injection requires explicit promotion rather than auto-trust.
            item['memory_tier'] = 'quarantined'
            item['trust_tier'] = 'quarantined'
            item['validation_status'] = 'pending'
            item['provenance'] = {
                'source_session_id': str(state.get('task_id') or ''),
                'source_execution_id': str((state.get('session') or {}).get('execution_id') or ''),
                'origin_node_ids': list(episode.origin_node_ids),
                'admitted_at': datetime.now(UTC).isoformat(),
                'verified_by_owner': False,
            }
            if not any(old['episode_id']==item['episode_id'] for old in progress['episodes']):progress['episodes'].append(item)
        except (ValueError,TypeError):rejected.append({'kind':'episode','reason':'episode_requires_valid_observed_failure'})
    for row in (payload.get('workflows') or [])[:2]:
        try:
            candidate=WorkflowCandidate.model_validate(row)
            original=[known.get(key) for key in candidate.origin_node_ids]
            if any(not item or item['status']!='done' or not item['accepted_evidence_ids'] for item in original):
                raise ValueError('workflow_requires_accepted_material')
            nodes=instantiate_program(candidate.program,context['question'],allowed_tools={item['tool'] for item in original},prefix='candidate')
            mapping={node.node_id:key for node,key in zip(nodes,candidate.origin_node_ids)}
            if len(nodes)!=len(original) or any(node.node_type!=item['tool'] or node.query!=item['query'] or
                    [mapping[key] for key in node.depends_on]!=[key for key in item['depends_on'] if key in candidate.origin_node_ids]
                    for node,item in zip(nodes,original)):
                raise ValueError('program_does_not_reproduce_observed_operations')
            value=candidate.model_dump(mode='json')
            identifier=identity({'scope':context['binding'],'candidate':value,'observations':original})
            item={'candidate_id':identifier,**value,'status':'review_required','acceptance':'observed_operations_reproduced_not_general_quality',
                'source_versions':{source['evidence_id']:identity(source) for source in state.get('collected_evidence') or []
                    if source['evidence_id'] in {key for outcome in original for key in outcome['accepted_evidence_ids']}},
                'markdown_content':_candidate_markdown(candidate,identifier,context['binding'])}
            if not any(old['candidate_id']==identifier for old in progress['candidates']):progress['candidates'].append(item)
        except (ValueError,TypeError) as error:
            reason=str(error) if str(error) in {'workflow_requires_accepted_material','program_does_not_reproduce_observed_operations','workflow_tool_not_authorized'} else 'workflow_program_invalid'
            rejected.append({'kind':'workflow','reason':reason,'candidate':deepcopy(row)
                if isinstance(row,dict) and len(json.dumps(row,ensure_ascii=False))<=12000 else None})
    progress['episodes']=progress['episodes'][-policy.max_episodes:]
    progress['candidates']=progress['candidates'][-policy.max_candidates:]
    progress['rejected']=rejected[-6:]
    public=workflow.setdefault('public',{})
    public['learning']={'status':'review_required' if progress['candidates'] else 'recorded',
        'episode_count':len(progress['episodes']),'candidates':[{key:deepcopy(value) for key,value in item.items()
            if key not in {'markdown_content','source_versions'}} for item in progress['candidates']],
        'rejected':[{key:row[key] for key in ('kind','reason')} for row in progress['rejected']],
        'semantics':'provisional_experience_not_source_facts_or_permission'}
    return {'method_workflow':workflow,'research_method_status':deepcopy(public)}


def planner_learning_hints(state, *, cross_task_episodes: list[dict] | None = None):
    progress=(state.get('method_workflow') or {}).get('learning') or {}
    if progress and progress['binding']!=_scope(state):raise ValueError('learning_owner_binding_changed')
    episodes=list(progress.get('episodes') or [])
    if cross_task_episodes:
        seen={ep.get('episode_id') for ep in episodes}
        for ep in cross_task_episodes[:6]:
            if not isinstance(ep, dict):
                continue
            # SEC-05 / A2AB-14: never inject quarantined or unvalidated cross-task episodes into planner.
            prov = ep.get("provenance")
            owner = (state.get("session") or {}).get("owner_id")
            if (ep.get("trust_tier") != "approved" or ep.get("validation_status") != "approved"
                    or not isinstance(prov, dict) or prov.get("verified_by_owner") is not True
                    or not owner or prov.get("owner_id") != str(owner)
                    or not ep.get("source_task_id") or prov.get("source_session_id") != str(ep["source_task_id"])):
                continue
            ok_admit, _ = validate_episode_for_admission(ep)
            if not ok_admit:
                continue
            if ep.get('episode_id') not in seen:
                episodes.append(ep);seen.add(ep.get('episode_id'))
    if not episodes:return ''
    from app.security.prompt_security import untrusted_context
    return untrusted_context('provisional_prior_attempt_lessons',json.dumps(episodes[-12:],ensure_ascii=False),limit=12000)


def rank_workflow_catalog(compilation, query: str, *, limit: int = 3) -> list[dict]:
    """AWM retrieval: rank frozen registered workflow skills for a query via bm25s."""
    catalog = program_catalog(compilation)
    if not catalog or not query:
        return catalog[:limit]
    profile = (compilation or {}).get('profiles', {}).get('planner') or {}
    entries = {(row['skill_id'], row['version']): row for row in profile.get('entries', [])}
    docs = []
    for row in catalog:
        entry = entries.get((row['skill_id'], row['version'])) or {}
        text = ' '.join([
            str(row.get('name') or ''),
            str(entry.get('description') or ''),
            ' '.join(str(t) for t in (entry.get('tags') or [])),
            json.dumps(entry.get('research_program') or {}, ensure_ascii=False),
        ])
        docs.append((f"{row['skill_id']}:{row['version']}", text))
    from app.rag.retriever import bm25s_rank

    ranked = bm25s_rank(query, docs, top_k=min(limit, len(docs)))
    if not ranked:
        return catalog[:limit]
    by_key = {f"{r['skill_id']}:{r['version']}": r for r in catalog}
    return [{**by_key[k], 'retrieval_score': round(score, 4)} for k, score in ranked if k in by_key]


def apply_preference_defaults(request_payload: dict, preference: dict | None, *, explicit_fields: set[str] | None = None) -> dict:
    """Apply explicit user preferences only for fields not specified in the request."""
    if not preference:
        return dict(request_payload)
    prefs = preference.get('preferences') if isinstance(preference.get('preferences'), dict) else preference
    if not isinstance(prefs, dict):
        return dict(request_payload)
    explicit = set(explicit_fields or ())
    merged = dict(request_payload)
    mapping = [
        ('channels', 'preferred_channels'),
        ('report_length', 'preferred_depth'),
        ('template', 'preferred_template'),
        ('drawing_mode', 'preferred_drawing_mode'),
        ('language', 'preferred_language'),
    ]
    applied = []
    for req_key, pref_key in mapping:
        val = prefs.get(pref_key)
        if not val or req_key in explicit:
            continue
        if not merged.get(req_key):
            merged[req_key] = deepcopy(val)
            applied.append(req_key)
    if applied:
        merged['_applied_user_preferences'] = applied
    return merged


def apply_preference_to_research_request(request, preference: dict | None):
    current, applied, _ = resolve_research_delivery(request, preference)
    return current, applied


def resolve_research_delivery(request, preference: dict | None):
    """Resolve once before budgeting, compiling skills or freezing a writing plan."""
    from app.delivery_intent import requested_delivery
    from app.guardrails import normalize_research_length

    prefs = preference.get('preferences', preference) if isinstance(preference, dict) else {}
    prefs = prefs if isinstance(prefs, dict) else {}
    delivery = request.delivery
    fields = getattr(request, 'delivery_explicit_fields', None)
    if fields is None:
        # INT-06: when delivery_explicit_fields is omitted, only treat fields explicitly
        # changed away from schema defaults as manual so query delivery intent is never locked out.
        manual: set[str] = set()
        req_fields = type(request).model_fields
        del_fields = type(delivery).model_fields
        for key in request.model_fields_set:
            if key == 'output_length' and key in req_fields and getattr(request, key, None) == req_fields[key].default:
                continue
            manual.add(key)
        for key in delivery.model_fields_set:
            if key in del_fields and getattr(delivery, key, None) == del_fields[key].default:
                continue
            manual.add(key)
    else:
        manual = set(fields)
    if delivery.copied_from_template:
        manual.update(('formats', 'output_kind', 'template', 'drawing_mode'))
    elif delivery.template == 'custom':
        manual.add('template')
    if delivery.drawing_skill_ids or delivery.chart_skill_ids:
        manual.add('drawing_mode')
    sources = {key: 'manual' if key in manual else 'default'
               for key in ('formats', 'output_length', 'output_kind')}
    conflicts: list[str] = []
    applied: list[str] = []
    formats, lengths = requested_delivery(request.query, request.query_options.additional_constraints)
    length = normalize_research_length(request.output_length).value
    values = delivery.model_dump(mode='python')
    if 'output_length' not in manual:
        if lengths.ambiguous:
            conflicts.append('output_length')
        depth = prefs.get('preferred_depth')
        if lengths.selected and not lengths.ambiguous:
            length, sources['output_length'] = lengths.selected[0], 'query'
        elif depth in ('short', 'medium', 'long') and depth not in lengths.excluded:
            length, sources['output_length'] = depth, 'preference'
            applied.append('output_length')
        else:
            length = 'medium'
            if length in lengths.excluded:
                conflicts.append('output_length')
    if 'output_kind' not in manual:
        values['output_kind'] = 'auto'
        if lengths.selected and not lengths.ambiguous:
            values['output_kind'] = 'summary' if lengths.selected[0] == 'short' else 'report'
            sources['output_kind'] = 'query'
    if 'formats' not in manual:
        if formats.ambiguous:
            conflicts.append('formats')
        if formats.selected and not formats.ambiguous:
            values['formats'], sources['formats'] = tuple(formats.selected), 'query'
        else:
            preferred = prefs.get('preferred_report_format')
            selected = ['markdown']
            if isinstance(preferred, str) and preferred not in formats.excluded:
                try:
                    candidate = tuple(dict.fromkeys(('markdown', preferred)))
                    type(delivery).model_validate({**values, 'formats': candidate})
                except ValueError:
                    pass  # A removed or corrupt optional format cannot invalidate a new task.
                else:
                    selected = list(candidate)
                    sources['formats'] = 'preference'
                    applied.append('delivery.formats')
            remaining = tuple(fmt for fmt in selected if fmt not in formats.excluded)
            values['formats'] = remaining or ('markdown',)
            if not remaining:
                conflicts.append('formats')
            elif formats.excluded:
                sources['formats'] = 'query'
    # Validate each optional setting separately. One stale template must not
    # suppress another valid choice or expand the permitted sources.
    for key in ('template', 'drawing_mode'):
        if key in manual:
            continue
        values[key] = type(delivery).model_fields[key].default
        preferred = prefs.get('preferred_' + key)
        if not preferred:
            continue
        try:
            type(delivery).model_validate({**values, key: preferred})
        except ValueError:
            continue
        values[key] = preferred
        applied.append('delivery.' + key)
        if key == 'template' and preferred != 'markdown-v1' and sources['output_kind'] == 'default':
            values['output_kind'], sources['output_kind'] = 'report', 'preference'
    options = request.query_options
    if (options.depth == 'auto' and length == 'long'
            and values['output_kind'] in ('report', 'comparison', 'data_analysis')):
        # A factual opening should not force a long-form report into an
        # abbreviated writing plan. Explicit research depth stays independent.
        options = options.model_copy(update={'depth': 'standard'})
    current = request.model_copy(update={
        'output_length': length, 'delivery': type(delivery).model_validate(values), 'query_options': options})
    constrained = bool(request.organization_research and request.organization_research.corpus.source_scope)
    if 'channels' not in manual and not request.channels and not constrained and prefs.get('preferred_channels'):
        try:
            validated = type(request).model_validate({
                **current.model_dump(mode='python'), 'channels': prefs['preferred_channels']})
        except ValueError:
            pass
        else:
            current = current.model_copy(update={'channels': validated.channels})
            applied.append('channels')
    return current, applied, {'output_length': length, 'sources': sources,
                              'conflicts': list(dict.fromkeys(conflicts))}


def program_catalog(compilation):
    if not compilation or not compilation.get('ready'):return []
    profile=(compilation.get('profiles') or {}).get('planner') or {}
    if not profile.get('ready'):return []
    return [{key:row[key] for key in ('skill_id','version','name')} for row in profile.get('entries',[])
        if row.get('research_program') and row.get('activation') in {'explicit_user_selection','registered_metadata_match'}]


def invoke_registered_programs(compilation,invocations,question):
    catalog={(row['skill_id'],row['version']) for row in program_catalog(compilation)}
    profile=(compilation or {}).get('profiles',{}).get('planner') or {}
    if not isinstance(invocations,list) or len(invocations)>3:raise ValueError('workflow_invocations_invalid')
    nodes=[];seen=set()
    for index,call in enumerate(invocations):
        if not isinstance(call,dict) or set(call)!={'skill_id','version'}:raise ValueError('workflow_reference_not_frozen')
        key=(call['skill_id'],call['version'])
        if key not in catalog or key in seen:raise ValueError('workflow_reference_not_frozen')
        seen.add(key)
        entry=next(row for row in profile['entries'] if (row['skill_id'],row['version'])==key)
        nodes.extend(instantiate_program(entry['research_program'],question,allowed_tools=profile['effective_tools'],prefix=f'wf{index}'))
    return nodes


async def save_workflow_candidate(state,owner_id,candidate_id,*,get_existing=None,create=None):
    """An explicit owner action creates one disabled, versioned registry entry."""
    from app.query_understanding import identity
    from app.skills.parser import parse_skill_markdown
    progress=(state.get('method_workflow') or {}).get('learning') or {}
    if str((state.get('session') or {}).get('owner_id'))!=str(owner_id) or progress.get('binding')!=_scope(state):
        raise ValueError('learning_owner_binding_changed')
    if state.get('status') not in {'completed','paused','failed','canceled'}:raise ValueError('workflow_save_requires_stopped_task')
    candidate=next((item for item in progress.get('candidates',[]) if item['candidate_id']==candidate_id),None)
    if candidate is None:raise ValueError('workflow_candidate_not_found')
    sources={item['evidence_id']:identity(item) for item in state.get('collected_evidence') or []}
    if not candidate.get('source_versions') or any(sources.get(key)!=version for key,version in candidate['source_versions'].items()):
        raise ValueError('workflow_source_access_changed')
    markdown=candidate['markdown_content']
    metadata,_,_=parse_skill_markdown(markdown)
    if metadata.enabled or metadata.version!=1 or metadata.research_program is None:raise ValueError('workflow_candidate_registration_invalid')
    if get_existing is None:
        from app.skills.service import get_skill_meta_by_slug,get_skill_by_id
        async def get_existing(slug,owner):
            meta=await get_skill_meta_by_slug(slug,owner)
            return await get_skill_by_id(meta.id,owner) if meta else None
    if create is None:
        from app.skills.service import create_skill
        create=create_skill
    old=await get_existing(metadata.slug,owner_id)
    if old:
        if old.content.markdown_content!=markdown:raise ValueError('workflow_saved_method_changed')
        return {'skill_id':old.id,'version':old.meta.metadata.version,'enabled':old.meta.metadata.enabled,'replayed':True}
    try:
        record=await create(markdown,owner_id)
    except Exception as error:
        # Resolve a lost response/concurrent same-slug create without another
        # write. A different existing revision is never overwritten.
        old=await get_existing(metadata.slug,owner_id)
        if old and old.content.markdown_content==markdown:
            return {'skill_id':old.id,'version':old.meta.metadata.version,'enabled':old.meta.metadata.enabled,'replayed':True}
        raise error
    return {'skill_id':record.id,'version':record.meta.metadata.version,'enabled':record.meta.metadata.enabled,'replayed':False}
