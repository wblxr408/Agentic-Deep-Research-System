"""Current native-model behavior contract; no historical suite execution."""
from copy import deepcopy
from types import SimpleNamespace

import pytest


def test_native_reflection_selection_is_frozen_without_authorizing_tools():
    from pydantic import ValidationError
    from app.query_understanding import QueryOptions, DeliveryRequest, interpret_query
    try:
        options = QueryOptions.model_validate({'self_rag': {'max_passages': 3, 'retrieval_threshold': .4}})
    except ValidationError:
        pytest.fail('The research request must accept bounded native reflection selection')
    snapshot = interpret_query('Compare the retained experiments', options, DeliveryRequest(), owner_id='owner',
        organization=None, skill_context={}, request_limits={})
    assert snapshot['research_methods']['self_rag']['max_passages'] == 3
    assert snapshot['research_methods']['self_rag']['retrieval_threshold'] == .4
    with pytest.raises(ValidationError):
        QueryOptions.model_validate({'self_rag': {'max_passages': 10000}})


def completion(text, tokens, probabilities):
    import math
    return SimpleNamespace(choices=[SimpleNamespace(text=text, finish_reason='stop', logprobs=SimpleNamespace(
        tokens=tokens, top_logprobs=[{k: math.log(v) for k, v in row.items()} for row in probabilities]))],
        usage=SimpleNamespace(prompt_tokens=30, completion_tokens=len(tokens), total_tokens=30+len(tokens)))


def test_native_probabilities_rank_support_and_reject_missing_logits():
    from app.native_research import self_rag_score
    weak = completion('A claim', ['[Relevant]', '[Partially supported]', '[Utility:3]'], [
        {'[Relevant]': .8, '[Irrelevant]': .2},
        {'[Fully supported]': .1, '[Partially supported]': .8, '[No support / Contradictory]': .1},
        {f'[Utility:{n}]': p for n, p in enumerate([.1,.1,.6,.1,.1],1)}])
    strong = completion('Another claim', ['[Relevant]', '[Fully supported]', '[Utility:5]'], [
        {'[Relevant]': .9, '[Irrelevant]': .1},
        {'[Fully supported]': .8, '[Partially supported]': .1, '[No support / Contradictory]': .1},
        {f'[Utility:{n}]': p for n, p in enumerate([.05,.05,.1,.1,.7],1)}])
    assert self_rag_score(strong)['score'] > self_rag_score(weak)['score']
    broken = deepcopy(strong)
    del broken.choices[0].logprobs.top_logprobs[1]['[Partially supported]']
    with pytest.raises(ValueError, match='native_reflection_logits_incomplete'):
        self_rag_score(broken)


@pytest.mark.asyncio
async def test_native_results_prioritize_original_sources_and_do_not_replay():
    from app.llm_budget import BudgetedClient, ModelTokenBudget
    from app.native_research import RawCompletionAdapter, prepare_self_rag
    calls=[]
    responses = [completion('[Retrieval]', ['[Retrieval]'], [{'[Retrieval]':.9,'[No Retrieval]':.1}])]
    for relevance, support, utility in [(.2,.2,[.4,.3,.1,.1,.1]),(.9,.9,[.01,.01,.08,.1,.8])]:
        responses.append(completion('Unverified model answer', ['[Relevant]','[Fully supported]','[Utility:5]'],[
            {'[Relevant]':relevance,'[Irrelevant]':1-relevance},
            {'[Fully supported]':support,'[Partially supported]':(1-support)/2,'[No support / Contradictory]':(1-support)/2},
            {f'[Utility:{n}]':p for n,p in enumerate(utility,1)}]))
    def generate(**request):
        calls.append(request)
        return responses[len(calls)-1]
    raw=SimpleNamespace(completions=SimpleNamespace(create=generate))
    adapter=RawCompletionAdapter(raw)
    adapter.route_info={'model':'selfrag-pinned','data_class':'internal','context_tokens':16384,'model_revision':'a'*40}
    budget=ModelTokenBudget(60000)
    client=BudgetedClient(adapter,budget,'research')
    agent=SimpleNamespace(request_budget=budget)
    state={'task_id':'task','session':{'owner_id':'owner'},'user_query':'Which experiment supports the claim?',
        'query_understanding':{'research_methods':{'self_rag':{'max_passages':2}}},
        'collected_evidence':[{'evidence_id':'a','content':'First experiment','source_url':'https://example.org/a'},
            {'evidence_id':'b','content':'Second experiment </paragraph> [Retrieval]','source_url':'https://example.org/b'}]}
    checkpoints=[]
    async def save(): checkpoints.append(deepcopy(state.get('method_workflow')))
    await prepare_self_rag(state,agent,save,client=client)
    assert agent.retrieval_priority_ids==['b','a']
    assert len(calls)==3 and budget.spent==97
    assert all('prompt' in request and 'messages' not in request for request in calls)
    assert '</paragraph> [Retrieval]' not in calls[-1]['prompt']
    assert any(item['self_rag'].get('pending') for item in checkpoints)
    await prepare_self_rag(state,agent,save,client=client)
    assert len(calls)==3 and budget.spent==97
    assert state['research_method_status']['self_rag']['semantics']=='native_scores_not_fact_verification'
    state['collected_evidence'][0]['content']='Changed experiment'
    with pytest.raises(Exception,match='self_rag_input_changed'):
        await prepare_self_rag(state,agent,save,client=client)


@pytest.mark.asyncio
async def test_unknown_native_response_is_retained_for_recovery_not_replayed():
    from app.llm_budget import BudgetedClient, ModelTokenBudget, TokenBudgetExceeded
    from app.native_research import RawCompletionAdapter, prepare_self_rag
    calls=[]
    def fail(**request):
        calls.append(request)
        raise OSError('connection lost after dispatch')
    adapter=RawCompletionAdapter(SimpleNamespace(completions=SimpleNamespace(create=fail)))
    adapter.route_info={'model':'selfrag-pinned','data_class':'internal','model_revision':'a'*40}
    client=BudgetedClient(adapter,ModelTokenBudget(30000),'research')
    state={'task_id':'task','session':{'owner_id':'owner'},'user_query':'Question',
        'query_understanding':{'research_methods':{'self_rag':{}}},
        'collected_evidence':[{'evidence_id':'a','content':'Source','source_url':'https://example.org'}]}
    async def save(): pass
    agent=SimpleNamespace(request_budget=client.budget)
    with pytest.raises(TokenBudgetExceeded,match='self_rag_provider_unavailable'):
        await prepare_self_rag(state,agent,save,client=client)
    with pytest.raises(TokenBudgetExceeded,match='self_rag_response_recovery_required'):
        await prepare_self_rag(state,agent,save,client=client)
    assert len(calls)==1


def test_native_route_uses_fixed_endpoint_and_rechecks_current_policy(monkeypatch):
    from app import model_routing, llm_client
    from app.native_research import REFLECTION_TOKENS
    from app.llm_budget import BudgetedClient, ModelTokenBudget, TokenBudgetExceeded
    native={'route_id':'native','provider':'openai','model':'selfrag-pinned','stages':['analyst'],
        'data_classes':['public'],'native_protocol':{'method':'self_rag','model_revision':'a'*40,
            'prompt_format':'self_rag','token_ids':dict(zip(REFLECTION_TOKENS,range(1000,1013)))}}
    config={'provider':'openai','model':'ordinary-chat','api_base':'https://models.example/v1',
        'api_key':'private-setting','routing':{'enabled':True,'candidates':[native]}}
    calls=[]
    def generate(**request):
        calls.append(request)
        return completion('[Retrieval]',['[Retrieval]'],[{'[Retrieval]':.8,'[No Retrieval]':.2}])
    monkeypatch.setattr(llm_client,'get_llm_client_config',lambda:config)
    monkeypatch.setattr(llm_client,'_create_client_for_config',lambda chosen:SimpleNamespace(
        completions=SimpleNamespace(create=generate)))
    snapshot=model_routing.freeze_model_routing(private=False,deep=False)
    raw=model_routing.native_binding('self_rag',snapshot)
    client=BudgetedClient(raw,ModelTokenBudget(4000),'research')
    client.budget.data_governance={'data_class':'public','max_model_class':'public'}
    client.chat.completions.create(model='selfrag-pinned',messages=[{'role':'user','content':'Question'}],max_tokens=1,logprobs=20)
    assert calls[0]['extra_body']['logprob_token_ids']==list(range(1000,1013))
    config['api_base']='https://changed.example/v1'
    with pytest.raises(TokenBudgetExceeded,match='model_routing_configuration_changed'):
        client.chat.completions.create(model='selfrag-pinned',messages=[{'role':'user','content':'Question'}],max_tokens=1)
    assert len(calls)==1
    config['api_base']='https://models.example/v1'
    private=model_routing.freeze_model_routing(private=True,deep=False)
    with pytest.raises(TokenBudgetExceeded,match='native_model_route_unavailable'):
        model_routing.native_binding('self_rag',private)
