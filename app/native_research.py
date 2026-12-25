"""Native research protocols through the frozen root route, never new authority.

Independent adapters: trained Self-RAG reflection probabilities are selection
signals. They do not replace source evidence or the existing fact audit.
"""
from __future__ import annotations

import asyncio
import html
import math
from copy import deepcopy
from types import SimpleNamespace
from typing import Literal

from openai import APIError
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.llm_budget import BudgetedClient, TokenBudgetExceeded

RETRIEVAL = ('[No Retrieval]', '[Retrieval]')
RELEVANCE = ('[Irrelevant]', '[Relevant]')
SUPPORT = ('[Fully supported]', '[Partially supported]', '[No support / Contradictory]')
UTILITY = tuple(f'[Utility:{n}]' for n in range(1, 6))
REFLECTION_TOKENS = (*RETRIEVAL, '[Continue to Use Evidence]', *RELEVANCE, *SUPPORT, *UTILITY)


class SelfRagPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    max_passages: int = Field(default=8, ge=1, le=24)
    passage_chars: int = Field(default=1800, ge=128, le=4000)
    answer_tokens: int = Field(default=256, ge=64, le=512)
    retrieval_threshold: float = Field(default=.2, ge=0, le=1, allow_inf_nan=False)


class NativeProtocolProfile(BaseModel):
    """Operator declaration bound to the endpoint and immutable model revision."""
    model_config = ConfigDict(extra='forbid')
    method: Literal['self_rag', 'search_r1']
    model_revision: str = Field(pattern=r'^[0-9a-fA-F]{40}$')
    token_ids: dict[str, int] = Field(default_factory=dict, max_length=32)
    prompt_format: Literal['self_rag', 'qwen2_5_search_r1']

    @model_validator(mode='after')
    def compatible(self):
        if self.prompt_format != {'self_rag':'self_rag', 'search_r1':'qwen2_5_search_r1'}[self.method]:
            raise ValueError('native_model_prompt_protocol_mismatch')
        if self.method == 'self_rag' and set(self.token_ids) != set(REFLECTION_TOKENS):
            raise ValueError('native_model_requires_reflection_token_ids')
        if (len(set(self.token_ids.values())) != len(self.token_ids)
                or any(isinstance(n, bool) or n < 0 or n > 2000000 for n in self.token_ids.values())):
            raise ValueError('native_model_token_ids_invalid')
        return self


class RawCompletionAdapter:
    """Admit the whole prompt via root accounting, then use raw completions."""
    def __init__(self, client, profile=None):
        self._client, self.profile = client, profile
        self.route_info = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def with_options(self, **options):
        result = RawCompletionAdapter(self._client.with_options(**options)
            if hasattr(self._client, 'with_options') else self._client, self.profile)
        result.route_info = self.route_info
        return result

    def close(self):
        close = getattr(self._client, 'close', None)
        if close: close()

    def create(self, **request):
        messages = request.pop('messages', [])
        if (len(messages) != 1 or messages[0].get('role') != 'user'
                or not isinstance(messages[0].get('content'), str) or request.get('stream')
                or set(request)-{'model','max_tokens','temperature','stop','logprobs'}):
            raise ValueError('native_model_request_protocol_invalid')
        if self.route_info and request.get('model') != self.route_info['model']:
            raise ValueError('native_model_route_changed')
        request['prompt'] = messages[0]['content']
        request['extra_body'] = {'skip_special_tokens': False, 'include_stop_str_in_output': True}
        if self.profile and self.profile.token_ids:
            request['extra_body']['logprob_token_ids'] = list(self.profile.token_ids.values())
        from app.execution_control import current_control
        control = current_control()
        key = f'native-completion-{id(self)}'
        if control: control.add_closer(key, self.close)
        try:
            response = self._client.completions.create(**request)
        finally:
            if control: control.remove_closer(key)
        choice = response.choices[0]
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=choice.text),
            text=choice.text, logprobs=choice.logprobs, finish_reason=choice.finish_reason)], usage=response.usage)


def _plain(value):
    if hasattr(value, 'model_dump'): return value.model_dump(mode='json')
    if isinstance(value, dict): return {key:_plain(item) for key,item in value.items()}
    if isinstance(value, (list, tuple)): return [_plain(item) for item in value]
    if isinstance(value, SimpleNamespace): return _plain(vars(value))
    return value


def _probabilities(row, labels):
    if not isinstance(row, dict) or not all(label in row for label in labels):
        raise ValueError('native_reflection_logits_incomplete')
    logs = [row[label] for label in labels]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v > .00001 for v in logs):
        raise ValueError('native_reflection_logits_invalid')
    maximum = max(logs)
    weights = [math.exp(v-maximum) for v in logs]
    return dict(zip(labels, (v/sum(weights) for v in weights)))


def _reflection_rows(response):
    value = _plain(response)
    logs = value['choices'][0].get('logprobs') or {}
    tokens, rows = logs.get('tokens') or [], logs.get('top_logprobs') or []
    if len(tokens) != len(rows) or not tokens:
        raise ValueError('native_reflection_logits_incomplete')
    return tokens, rows


def self_rag_score(response):
    tokens, rows = _reflection_rows(response)
    def first(group):
        position = next((index for index,token in enumerate(tokens) if token in group), None)
        if position is None: raise ValueError('native_reflection_logits_incomplete')
        return _probabilities(rows[position], group)
    relevance, support, utility = first(RELEVANCE), first(SUPPORT), first(UTILITY)
    grounded = support['[Fully supported]'] + .5*support['[Partially supported]']
    usefulness = sum(utility[token]*weight for token,weight in zip(UTILITY, (-1,-.5,0,.5,1)))
    return {'score':relevance['[Relevant]']+grounded+usefulness,
        'relevance':relevance['[Relevant]'], 'support':grounded, 'utility':usefulness}


def literal_material(text):
    return html.escape(text, quote=False).replace('[','&#91;').replace(']','&#93;')


def native_client(state, budget, method):
    from app.model_routing import native_binding, data_bound_snapshot
    snapshot = state.get('model_routing')
    if not snapshot: raise TokenBudgetExceeded('native_model_route_unavailable')
    raw = native_binding(method, data_bound_snapshot(snapshot, budget.data_governance))
    return BudgetedClient(raw, budget, 'research', operation=method)


async def prepare_self_rag(state, agent, checkpoint, *, client=None):
    configured = ((state.get('query_understanding') or {}).get('research_methods') or {}).get('self_rag')
    if configured is None: return
    policy = SelfRagPolicy.model_validate(configured)
    budget = agent.request_budget
    if budget is None: raise TokenBudgetExceeded('self_rag_root_budget_required')
    workflow = state.get('method_workflow') or {}
    state['method_workflow'] = workflow
    public = workflow.setdefault('public', {}).setdefault('self_rag', {})
    async def save():
        state['research_method_status'] = deepcopy(workflow['public'])
        await checkpoint()
    owned = client is None
    try:
        client = client or native_client(state, budget, 'self_rag')
        from app.query_understanding import identity
        sources = deepcopy(state.get('collected_evidence') or [])
        if len({source['evidence_id'] for source in sources}) != len(sources):
            raise ValueError('self_rag_duplicate_source_ids')
        binding = identity({'owner_id':(state.get('session') or {}).get('owner_id'), 'task_id':state['task_id'],
            'query':state['user_query'], 'interpretation':state.get('query_understanding'),
            'sources':sources, 'policy':policy.model_dump(), 'route':client.route_info})
        previous = workflow.get('self_rag')
        if previous and previous['binding'] != binding: raise ValueError('self_rag_input_changed')
        progress = workflow.setdefault('self_rag', {'binding':binding, 'responses':{}, 'scores':[], 'pending':None})
        if progress.get('pending'): raise ValueError('self_rag_response_recovery_required')
        public.update(status='running', semantics='native_scores_not_fact_verification',
            model=client.route_info['model'], model_revision=client.route_info.get('model_revision'),
            considered_sources=0, available_sources=len(sources))

        async def generate(unit, prompt, maximum):
            if unit in progress['responses']: return progress['responses'][unit]
            progress['pending'] = unit
            await save()
            result = await asyncio.to_thread(client.with_operation('self_rag',content_unit_id=f'self_rag:{binding}:{unit}').chat.completions.create,
                model=client.route_info['model'], messages=[{'role':'user','content':prompt}],
                max_tokens=maximum, temperature=0, logprobs=20)
            progress['responses'][unit] = _plain(result)
            progress['pending'] = None
            await save()
            return progress['responses'][unit]

        if not sources: raise ValueError('self_rag_no_retained_sources')
        prompt = '### Instruction:\n'+literal_material(state['user_query'])+'\n\n### Response:\n'
        gate = await generate('retrieval-decision', prompt, 1)
        _, rows = _reflection_rows(gate)
        probability = _probabilities(rows[0], RETRIEVAL)['[Retrieval]']
        public['retrieval_probability'] = probability
        if probability >= policy.retrieval_threshold:
            priority = getattr(agent, 'retrieval_priority_ids', [])
            order = {key:index for index,key in enumerate(priority)}
            candidates = sorted(enumerate(sources), key=lambda pair:(order.get(pair[1]['evidence_id'],len(order)),pair[0]))[:policy.max_passages]
            scored = []
            for _, source in candidates:
                text = source.get('content') or ''
                if not text.strip(): continue
                response = await generate('source:'+source['evidence_id'], prompt+'[Retrieval]<paragraph>'+literal_material(text[:policy.passage_chars])+'</paragraph>', policy.answer_tokens)
                score = self_rag_score(response)
                scored.append({'evidence_id':source['evidence_id'], **score, 'start':0,
                    'end':min(len(text),policy.passage_chars), 'source_chars':len(text)})
                progress['scores'] = scored
                public['considered_sources'] = len(scored)
                await save()
            if not scored: raise ValueError('self_rag_no_retained_passages')
            agent.retrieval_priority_ids = [row['evidence_id'] for row in sorted(scored, key=lambda row:-row['score'])]
            agent.retrieval_navigation = {**getattr(agent,'retrieval_navigation',{}),
                'native_reflection':{'method':'self_rag','selected_evidence_ids':agent.retrieval_priority_ids,
                    'semantics':'native_scores_not_fact_verification'}}
        public.update(status='ready', stop_reason=None,
            retrieval_decision='score_retained_sources' if probability >= policy.retrieval_threshold else 'native_retrieval_declined')
        await save()
    except (TokenBudgetExceeded, ValueError, OSError, APIError) as error:
        reason = error.reason if isinstance(error,TokenBudgetExceeded) else (
            str(error) if isinstance(error,ValueError) else 'self_rag_provider_unavailable')
        public.update(status='paused', stop_reason=reason)
        await save()
        raise TokenBudgetExceeded(reason) from error
    finally:
        if owned and client is not None:
            close = getattr(client, 'close', None)
            if close: await asyncio.to_thread(close)
