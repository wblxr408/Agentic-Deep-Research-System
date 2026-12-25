"""Current feature: bounded hierarchical navigation returns original evidence."""
from copy import deepcopy

import pytest

from app.rag.raptor import RaptorPolicy, build_tree, retrieve


SOURCES = [
    {'evidence_id': 'a', 'content': 'Alpha method uses one GPU.', 'source_url': 'https://a.example/paper'},
    {'evidence_id': 'b', 'content': 'Beta experiment uses two GPUs.', 'source_url': 'https://b.example/paper'},
    {'evidence_id': 'c', 'content': 'Gamma studies plant growth.', 'source_url': 'https://c.example/paper'},
    {'evidence_id': 'd', 'content': 'Delta measures soil moisture.', 'source_url': 'https://d.example/paper'},
]


async def embeddings(texts):
    # Test provider: the parent expresses a concept absent from leaf vocabulary.
    return [[1., 0., 0.] if text.startswith('GPU synthesis') else
        [0., 0., 1.] if text.startswith(('Gamma', 'Delta', 'Plant synthesis')) else
        [0., 1., 0.] for text in texts]


def clusters(vectors, policy):
    return [[0, 1], [2, 3]] if len(vectors) == 4 else [list(range(len(vectors)))]


@pytest.mark.asyncio
async def test_parent_retrieval_expands_to_literal_leaf_sources_without_summary_citations():
    calls = []
    async def summarize(text, unit):
        calls.append(unit)
        return 'GPU synthesis: accelerator reproducibility.' if 'Alpha' in text else 'Plant synthesis.'
    tree = await build_tree(SOURCES, owner_id='owner', task_id='task',
        policy=RaptorPolicy(max_layers=1), embed=embeddings, summarize=summarize, cluster=clusters)
    hits = retrieve(tree, [1., 0., 0.], SOURCES, owner_id='owner', task_id='task', top_k=2)
    assert {hit['evidence_id'] for hit in hits} == {'a', 'b'}
    assert len(calls) == 2
    assert tree['status'] == 'ready'
    assert tree['layers'] == 1
    assert all(hit['text'] == SOURCES[i]['content'][hit['start']:hit['end']]
        for i, hit in enumerate(hits))
    assert all(hit['navigation_node_id'] != hit['leaf_id'] for hit in hits)
    assert all(hit['semantic_support'] == 'not_established' for hit in hits)


@pytest.mark.asyncio
async def test_resume_reuses_completed_summaries_but_never_replays_an_unknown_paid_call():
    snapshots = []
    calls = []
    async def save(tree): snapshots.append(deepcopy(tree))
    async def interrupted(text, unit):
        calls.append(unit)
        if len(calls) == 2: raise RuntimeError('transport_lost_after_dispatch')
        return 'GPU synthesis: accelerator reproducibility.'
    with pytest.raises(RuntimeError, match='transport_lost'):
        await build_tree(SOURCES, owner_id='owner', task_id='task', policy=RaptorPolicy(max_layers=1),
            embed=embeddings, summarize=interrupted, cluster=clusters, save=save)
    assert snapshots[-1]['pending_summary']
    with pytest.raises(ValueError, match='summary_recovery_required'):
        await build_tree(SOURCES, owner_id='owner', task_id='task', policy=RaptorPolicy(max_layers=1),
            embed=embeddings, summarize=interrupted, cluster=clusters, save=save, previous=snapshots[-1])
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_retrieval_rejects_wrong_owner_and_changed_or_removed_source():
    async def summarize(text, unit): return 'GPU synthesis.'
    tree = await build_tree(SOURCES, owner_id='owner', task_id='task', policy=RaptorPolicy(max_layers=1),
        embed=embeddings, summarize=summarize, cluster=clusters)
    for sources, owner, task in [(SOURCES, 'other', 'task'), (SOURCES, 'owner', 'other'),
                                 (SOURCES[:-1], 'owner', 'task'),
                                 ([{**SOURCES[0], 'content': 'Changed'}, *SOURCES[1:]], 'owner', 'task')]:
        with pytest.raises(ValueError, match='binding_changed'):
            retrieve(tree, [1., 0., 0.], sources, owner_id=owner, task_id=task, top_k=2)


@pytest.mark.asyncio
async def test_input_overflow_is_explicit_without_partial_tree_or_model_calls():
    calls = []
    async def summarize(text, unit): calls.append(unit); return 'summary'
    with pytest.raises(ValueError, match='leaf_limit'):
        await build_tree(SOURCES, owner_id='owner', task_id='task', policy=RaptorPolicy(max_leaves=3),
            embed=embeddings, summarize=summarize, cluster=clusters)
    assert calls == []


@pytest.mark.asyncio
async def test_runtime_bills_root_and_delivers_original_source_priorities_to_analyst():
    from types import SimpleNamespace
    from app.llm_budget import ModelTokenBudget, budgeted_client
    from app.research_methods import prepare_raptor
    budget = ModelTokenBudget(30000)
    calls, saved = [], []
    def generate(**request):
        calls.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='GPU synthesis: accelerator reproducibility.'))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120))
    class Encoder:
        model_name = 'fixture'; revision = '1'*40
        last_profile = {'encoding_profile_id': 'fixture-v1'}
        async def embed_batch(self, texts):
            return [[1., 0., 0.]] if texts == ['accelerator reproducibility'] else await embeddings(texts)
    agent = SimpleNamespace(request_budget=budget, model='fixture-model',
        client=budgeted_client(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=generate))),budget,'research'))
    state = {'task_id': 'task', 'user_query': 'accelerator reproducibility',
        'session': {'owner_id': 'owner'}, 'collected_evidence': SOURCES,
        'query_understanding': {'research_methods': {'raptor': {'max_layers': 1}}}}
    async def checkpoint(): saved.append(deepcopy(state['method_workflow']))
    await prepare_raptor(state, agent, checkpoint, embedder=Encoder(), cluster=clusters)
    assert getattr(agent, 'retrieval_priority_ids', [])[:2] == ['a', 'b']
    assert len(calls) == 2 and budget.spent == 240
    assert saved[-1]['raptor']['status'] == 'ready'
    assert state['method_workflow']['public']['raptor']['summary_role'] == 'navigation_only'
    assert 'nodes' not in state['method_workflow']['public']['raptor']
    # A root resume consumes the retained tree and does not pay for summaries twice.
    await prepare_raptor(state, agent, checkpoint, embedder=Encoder(), cluster=clusters)
    assert len(calls) == 2 and budget.spent == 240


def test_analyst_consumes_hierarchical_priority_without_renumbering_citations():
    from types import SimpleNamespace
    from app.agents.analyst import AnalystAgent
    from app.graph.state import Evidence
    requests = []
    def generate(**request):
        requests.append(request)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"analysis_text":"Soil measurements [citation:4]."}'), finish_reason='stop')],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120))
    agent = AnalystAgent()
    agent._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=generate)))
    agent.routed_fallback = None
    agent.retrieval_priority_ids = ['d']
    agent.retrieval_navigation = {'method': 'raptor', 'summary_role': 'navigation_only'}
    evidence = [Evidence(**source, collected_by='search') for source in SOURCES]
    result = agent.analyze('Compare the acquired experiments', evidence)
    assert agent.last_context_manifest['sources'][0]['evidence_id'] == 'd'
    assert agent.last_context_manifest['sources'][0]['citation_id'] == 4
    assert agent.last_context_manifest.get('hierarchical_navigation') == agent.retrieval_navigation
    assert '[citation:4]' in result


def test_public_query_choice_freezes_bounded_tree_policy_for_execution():
    from pydantic import ValidationError
    from app.query_understanding import QueryOptions, DeliveryRequest, interpret_query
    try:
        options = QueryOptions.model_validate({'raptor': {'max_layers': 2, 'max_leaves': 64}})
    except ValidationError:
        pytest.fail('The public query contract must accept the requested bounded hierarchical retrieval mode')
    snapshot = interpret_query('Compare the experiments', options, DeliveryRequest(), owner_id='owner',
        organization=None, skill_context={}, request_limits={})
    assert snapshot['research_methods']['raptor']['max_layers'] == 2
    assert snapshot['research_methods']['raptor']['max_leaves'] == 64
    with pytest.raises(ValidationError):
        QueryOptions.model_validate({'raptor': {'max_layers': 1000}})


def test_real_umap_gmm_retains_duplicate_passages_and_separates_unrelated_topics():
    import numpy as np
    from app.rag.raptor import soft_clusters
    rng = np.random.default_rng(7)
    technical = rng.normal(0, .015, (24, 6)) + np.array([1, 0, 0, 0, 0, 0])
    botanical = rng.normal(0, .015, (24, 6)) + np.array([0, 0, 0, 0, 1, 0])
    vectors = np.vstack([technical, botanical, technical[0]])
    groups = soft_clusters(vectors, RaptorPolicy(reduction_dimensions=2, max_clusters=4))
    assert {index for group in groups for index in group} == set(range(49))
    assert len(groups) > 1
    assert all(max(sum(index < 24 or index == 48 for index in group),
                   sum(24 <= index < 48 for index in group))/len(group) >= .85 for group in groups)


@pytest.mark.asyncio
async def test_runtime_refuses_mutable_embedding_reference_before_model_work():
    from types import SimpleNamespace
    from app.llm_budget import ModelTokenBudget, TokenBudgetExceeded
    from app.research_methods import prepare_raptor
    class MutableEncoder:
        model_name='fixture'; revision=None; last_profile={}
        async def embed_batch(self, texts): return [[1., 0.] for _ in texts]
    state={'task_id':'task','user_query':'example','session':{'owner_id':'owner'},
        'collected_evidence':SOURCES[:1], 'method_workflow':None,
        'query_understanding':{'research_methods':{'raptor':{'max_layers':1}}}}
    async def save(): pass
    agent=SimpleNamespace(request_budget=ModelTokenBudget(30000),model='fixture',client=None)
    with pytest.raises(TokenBudgetExceeded,match='raptor_embedding_revision_required'):
        await prepare_raptor(state,agent,save,embedder=MutableEncoder())
    assert state['research_method_status']['raptor']['status']=='paused'
