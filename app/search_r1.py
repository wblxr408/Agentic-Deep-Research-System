"""Bounded Search-R1 inference: native actions rejoin the existing root DAG.

No model training, new tool client, or publication of native reasoning/answers.
"""
from __future__ import annotations

import asyncio
import re
from copy import deepcopy

from openai import APIError
from pydantic import BaseModel, ConfigDict, Field
from app.llm_budget import TokenBudgetExceeded
from app.native_research import native_client, literal_material, _plain
from app.channels.models import ChannelError


class SearchR1Policy(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    max_rounds: int = Field(default=3, ge=1, le=8)
    max_new_tokens: int = Field(default=768, ge=128, le=2048)
    max_results: int = Field(default=5, ge=1, le=10)
    result_chars: int = Field(default=6000, ge=500, le=16000)


def parse_action(text):
    if not isinstance(text, str) or len(text) > 24000:
        raise ValueError('search_r1_invalid_action')
    value = text.strip().removesuffix('<|im_end|>').strip()
    # Standard Chat API structured JSON fallback compatibility
    if value.startswith('{') and value.endswith('}'):
        try:
            import json
            payload = json.loads(value)
            if isinstance(payload, dict):
                kind = str(payload.get('action') or payload.get('kind') or '').strip().lower()
                if kind == 'answer':
                    return {'kind': 'answer'}
                if kind == 'search':
                    q = str(payload.get('query') or '').strip()
                    if q and len(q) <= 1000 and not any(ord(c) < 32 for c in q):
                        return {'kind': 'search', 'query': q}
        except (ValueError, TypeError):
            pass
    if value.startswith('<think>'):
        end = value.find('</think>')
        if end < 0: raise ValueError('search_r1_invalid_action')
        value = value[end+len('</think>'):].strip()
    # Recover stop-string-stripped closing tag emitted by standard OpenAI-compatible Chat APIs
    if value.startswith('<search>') and '</search>' not in value:
        value = value + '</search>'
    elif value.startswith('<answer>') and '</answer>' not in value:
        value = value + '</answer>'
    match = re.fullmatch(r'<(search|answer)>(.*?)</\1>', value, re.S)
    if not match or any(mark in match[2] for mark in ('<search','<answer','<think','<information','</')):
        raise ValueError('search_r1_invalid_action')
    if match[1] == 'answer': return {'kind':'answer'}
    query = match[2].strip()
    if not query or len(query) > 1000 or any(ord(char) < 32 for char in query):
        raise ValueError('search_r1_invalid_action')
    return {'kind':'search','query':query}


def _append_search(state, query, round_number, remaining_seconds):
    from app.graph.state import deserialize_dag, serialize_dag, PlanNode, PlanEdge
    from app.planning_control import dependency_batches, PlanningPolicy
    from app.query_understanding import identity
    policy = PlanningPolicy.model_validate(state.get('planning_policy') or {})
    if policy.strategy == 'fixed' or policy.autonomy == 'single_pass':
        raise ValueError('search_r1_requires_bounded_planning')
    dag = deserialize_dag(state['dag']).model_copy(deep=True)
    manifest = deepcopy(state.get('plan_manifest') or {})
    if not manifest or len(dag.nodes) >= policy.max_plan_nodes:
        raise ValueError('search_r1_plan_capacity_exhausted')
    node_id = 'r1_'+identity({'task':state['task_id'],'query':query,'round':round_number})[:20]
    node = PlanNode(node_id=node_id,node_type='search',query=query,parallel=False,
        timeout_seconds=max(1,min(90,int(remaining_seconds))),max_retries=0)
    dag.nodes.append(node)
    for item in dag.nodes:
        if item.node_type == 'analyst': item.depends_on.append(node_id)
    dag.edges = [PlanEdge(from_node=dependency,to_node=item.node_id) for item in dag.nodes for dependency in item.depends_on]
    nodes = {item.node_id:item for item in dag.nodes}
    manifest['steps'] = [{**row,'depends_on':list(nodes[row['node_id']].depends_on)} for row in manifest.get('steps',[])] + [{
        'node_id':node_id,'node_type':'search','query':query,'depends_on':[],'parallel':False,
        'condition':'always','status':'pending','purpose':'专用检索模型提出的待取证问题'}]
    previous = manifest.pop('plan_version')
    manifest.update(parent_plan_version=previous,revision=int(manifest.get('revision',0))+1,
        reason='native_search_requested_evidence',dependency_batches=dependency_batches(dag.nodes),
        adjustments=[{'reason':'native_search_requested_evidence','node_ids':[node_id],'root_budget_changed':False}])
    manifest['plan_version'] = identity(manifest)
    return {'dag':serialize_dag(dag),'plan_manifest':manifest,
        'plan_history':[*state.get('plan_history',[]),deepcopy(manifest)][-32:]},node_id


async def advance_search_r1(state,budget,checkpoint,*,allowed_tools,remaining_calls,remaining_seconds,client=None):
    configuration = ((state.get('query_understanding') or {}).get('research_methods') or {}).get('search_r1')
    if configuration is None: return {}
    policy = SearchR1Policy.model_validate(configuration)
    workflow = state.get('method_workflow') or {}
    state['method_workflow'] = workflow
    public = workflow.setdefault('public',{}).setdefault('search_r1',{})
    def output():
        return {'method_workflow':workflow,'research_method_status':deepcopy(workflow['public'])}
    async def save():
        state['research_method_status'] = deepcopy(workflow['public'])
        await checkpoint()
    async def stop(reason):
        progress['completed'] = True
        public.update(status='ready',stop_reason=reason)
        await save()
        return output()
    owned = client is None
    try:
        if 'search' not in allowed_tools: raise ValueError('search_r1_search_not_authorized')
        if budget is None: raise TokenBudgetExceeded('search_r1_root_budget_required')
        client = client or native_client(state,budget,'search_r1')
        from app.query_understanding import identity
        binding = identity({'owner':(state.get('session') or {}).get('owner_id'),'task':state['task_id'],
            'question':state['user_query'],'interpretation':state.get('query_understanding'),
            'policy':policy.model_dump(),'route':client.route_info})
        previous = workflow.get('search_r1')
        if previous and previous['binding'] != binding: raise ValueError('search_r1_binding_changed')
        progress = workflow.setdefault('search_r1',{'binding':binding,'rounds':0,'turns':[],
            'responses':{},'pending':None,'waiting':None,'sources':{},'completed':False})
        sources = {item['evidence_id']:item for item in state.get('collected_evidence') or []}
        if any(key not in sources or identity(sources[key]) != value for key,value in progress['sources'].items()):
            raise ValueError('search_r1_source_access_changed')
        if progress['completed']: return output()
        if progress['pending']: raise ValueError('search_r1_response_recovery_required')
        public.update(status='running',rounds=progress['rounds'],round_limit=policy.max_rounds,
            semantics='native_acquisition_proposals_not_verified_answers')
        if progress['waiting']:
            waiting = progress['waiting']
            from app.graph.state import deserialize_dag
            node = next((item for item in deserialize_dag(state['dag']).nodes if item.node_id==waiting['node_id']),None)
            if node is None:
                if state['plan_manifest']['plan_version'] != waiting['base_plan_version']:
                    raise ValueError('search_r1_plan_changed_before_acquisition')
                public['status'] = 'awaiting_acquisition'
                return {**output(),**waiting['update']}
            if node.query != waiting['query'] or node.node_type != 'search': raise ValueError('search_r1_acquisition_changed')
            if node.status in {'pending','running'}:
                public['status'] = 'awaiting_acquisition'
                return output()
            handoff = (state.get('tool_handoffs') or {}).get(node.node_id) or {}
            receipt = (state.get('accepted_tool_operations') or {}).get(handoff.get('operation_id')) or {}
            keys = receipt.get('evidence_ids',[]) if (receipt.get('status')=='accepted'
                and receipt.get('node_id')==node.node_id and receipt.get('plan_version')==handoff.get('plan_version')) else []
            material,used = [],0
            for key in keys[:policy.max_results]:
                if key not in sources: continue
                source = sources[key]
                text = (source.get('content') or '')[:max(0,policy.result_chars-used)]
                if not text: continue
                used += len(text)
                material.append(literal_material(text))
                progress['sources'][key] = identity(source)
            progress['turns'].append('<information>'+('\n\n'.join(material) or 'No admissible source material returned. Tool outcome: '+node.status)+'</information>')
            progress['waiting'] = None
            public['accepted_sources'] = len(progress['sources'])
            await save()
        if progress['rounds'] >= policy.max_rounds: return await stop('round_limit')
        if remaining_calls < 1 or remaining_seconds < 1: return await stop('root_acquisition_budget_exhausted')
        unit = str(progress['rounds'])
        response = progress['responses'].get(unit)
        if response is None:
            # Qwen2.5 Search-R1's trained template; EOS belongs to the server's
            # pinned tokenizer, not hard-coded numeric token IDs here.
            prompt = '<|im_start|>system\nYou are a helpful assistant.<|im_end|>\n<|im_start|>user\nAnswer the question using the search tool when needed. '+\
                'Use <think> for private reasoning, <search>query</search> for one search, '+\
                'and <answer>answer</answer> when finished. Question: '+literal_material(state['user_query'])+\
                '<|im_end|>\n<|im_start|>assistant\n'+'\n\n'.join(progress['turns'])
            progress['pending'] = unit
            await save()
            result = await asyncio.to_thread(client.with_operation('search_r1',content_unit_id=f'search_r1:{binding}:{unit}').chat.completions.create,
                model=client.route_info['model'],messages=[{'role':'user','content':prompt}],
                temperature=0,max_tokens=policy.max_new_tokens,stop=['</search>','</answer>'])
            response = _plain(result)
            progress['responses'][unit] = response
            progress['pending'] = None
            await save()
        choice0 = (response.get('choices') or [{}])[0]
        text = choice0.get('text')
        if text is None and isinstance(choice0.get('message'), dict):
            text = choice0['message'].get('content')
        action = parse_action(text)
        if action['kind'] == 'answer': return await stop('native_answer_returned_for_root_analysis')
        query = action['query']
        from app.graph.state import deserialize_dag
        normalized = ' '.join(query.casefold().split())
        if any(' '.join(item.query.casefold().split()) == normalized for item in deserialize_dag(state['dag']).nodes if item.node_type=='search'):
            return await stop('repeated_query')
        from app.data_governance import authorize_network,network_context
        authorize_network(query,network_context(state),operation='search')
        update,node_id = _append_search(state,query,progress['rounds'],remaining_seconds)
        progress['turns'].append(text)
        progress['rounds'] += 1
        progress['waiting'] = {'node_id':node_id,'query':query,'base_plan_version':state['plan_manifest']['plan_version'],'update':deepcopy(update)}
        public.update(status='awaiting_acquisition',rounds=progress['rounds'],selected_query=query,stop_reason=None)
        await save()
        return {**output(),**update}
    except (TokenBudgetExceeded, ValueError, OSError, APIError, ChannelError) as error:
        reason = error.reason if isinstance(error,TokenBudgetExceeded) else (
            str(error) if isinstance(error,(ValueError,ChannelError)) else 'search_r1_provider_unavailable')
        public.update(status='paused',stop_reason=reason)
        await save()
        raise TokenBudgetExceeded(reason) from error
    finally:
        if owned and client is not None:
            close=getattr(client,'close',None)
            if close: await asyncio.to_thread(close)
