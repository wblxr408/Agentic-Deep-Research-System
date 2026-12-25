"""LATS tree-search adaptation inside the existing root DAG executor.

Reference: andyz245/LanguageAgentTreeSearch at
853d81614607dd27433faf17c7b0a7d660f95d22. Planner/source-followup supplies
bounded action expansion; root-admitted observations supply material-gain
rewards. UCT traversal and backpropagation never authorize tools or prove claims.
Multi-dependency actions retain every root gate; the deepest declared dependency
is their deterministic tree parent, not a replacement for the DAG constraints.
"""
from __future__ import annotations

import math
from copy import deepcopy
from pydantic import BaseModel, Field

VERSION = 'adrs-lats-material-search-v1'
READ_TOOLS = {'search', 'browser', 'rag'}


class LatsPolicy(BaseModel):
    max_iterations: int = Field(default=12, ge=1, le=64)
    max_depth: int = Field(default=6, ge=1, le=16)
    max_nodes: int = Field(default=128, ge=2, le=512)
    exploration_weight: float = Field(default=1.4, ge=0, le=4)
    semantic_value_weight: float = Field(default=0.5, ge=0.0, le=0.7)
    model_config = {'extra': 'forbid', 'frozen': True}


def bm25_value_scorer(question: str, novel_items: list[dict]) -> float:
    """Zero-cost bounded relevance scorer over newly admitted passages using bm25s."""
    if not question or not novel_items:
        return 0.0
    from app.rag.retriever import bm25s_rank

    docs = [(str(idx), str(item.get('content') or '')[:4000]) for idx, item in enumerate(novel_items)]
    ranked = bm25s_rank(question, docs, top_k=min(5, len(docs)))
    if not ranked:
        return 0.0
    avg_score = sum(score for _, score in ranked) / len(ranked)
    return min(1.0, avg_score / (avg_score + 2.0))


def configured(state):
    return ((state.get('query_understanding') or {}).get('research_methods') or {}).get('lats')


def _binding(state, policy):
    from app.query_understanding import identity
    owner=(state.get('session') or {}).get('owner_id')
    if not owner: raise ValueError('lats_owner_required')
    return identity({'version':VERSION,'owner_id':owner,'task_id':state['task_id'],
        'interpretation_id':(state.get('query_understanding') or {}).get('interpretation_id'),
        'policy':policy.model_dump()})


def _public(tree):
    return {'status': tree['status'], 'iterations': tree['iterations'],
        'iteration_limit': tree['policy']['max_iterations'], 'node_count': len(tree['nodes'])-1,
        'selected_node_id': (tree.get('selected') or {}).get('node_id'),
        'stop_reason': tree.get('stop_reason'), 'reward_semantics': 'material_gain_not_truth',
        'observations': list(tree['observations'].values())[-12:]}


def _update(state, tree):
    workflow = deepcopy(state.get('method_workflow') or {})
    workflow['lats'] = tree
    workflow.setdefault('public', {})['lats'] = _public(tree)
    return {'method_workflow': workflow, 'research_method_status': deepcopy(workflow['public'])}


def choose_action(state, dag, eligible):
    """Choose only among actions already admitted by the root's dependency gate."""
    configuration = configured(state)
    if configuration is None or not eligible: return eligible, {}
    from app.query_understanding import identity
    from app.planning_control import dependency_batches
    policy = LatsPolicy.model_validate(configuration)
    binding = _binding(state, policy)
    prior = (state.get('method_workflow') or {}).get('lats')
    if prior and prior.get('binding') != binding: raise ValueError('lats_binding_changed')
    tree = deepcopy(prior) if prior else {'schema_version': VERSION, 'binding': binding,
        'policy': policy.model_dump(), 'status': 'searching', 'iterations': 0,
        'nodes': {'root': {'parent': None, 'depth': 0, 'visits': 0, 'value_sum': 0}},
        'observations': {}, 'selected': None}
    by_id = {node.node_id: node for node in dag.nodes}
    # Side-effect-capable MCP actions keep their existing serial approval flow;
    # they are never speculative rollouts or a material-gain reward target.
    outside = [key for key in eligible if by_id[key].node_type not in READ_TOOLS]
    if outside:
        tree['selected'] = None
        return outside[:1], _update(state, tree)
    if tree['iterations'] >= policy.max_iterations:
        tree.update(status='stopped', stop_reason='iteration_limit', selected=None)
        return [], _update(state, tree)
    actions = {}
    for batch in dependency_batches(dag.nodes):
        for node_id in sorted(batch):
            node = by_id[node_id]
            if node.node_type not in READ_TOOLS: continue
            dependencies = [actions[key] for key in node.depends_on if key in actions]
            parent = max(dependencies, key=lambda key: (tree['nodes'][key]['depth'], key), default='root')
            action = identity({'node_id': node_id, 'type': node.node_type, 'query': node.query,
                'source_ids': node.source_ids, 'condition': node.condition,
                'dependencies': sorted(dependencies), 'parent': parent})
            if action not in tree['nodes']:
                if len(tree['nodes'])-1 >= policy.max_nodes: continue
                tree['nodes'][action] = {'node_id': node_id, 'parent': parent,
                    'depth': tree['nodes'][parent]['depth']+1, 'visits': 0, 'value_sum': 0}
            actions[node_id] = action
    candidates = {actions[key] for key in eligible if key in actions
                  and tree['nodes'][actions[key]]['depth'] <= policy.max_depth}
    if not candidates:
        tree.update(status='stopped', stop_reason='tree_capacity_limit', selected=None)
        return [], _update(state, tree)
    paths = {}
    for key in candidates:
        path = [key]
        while tree['nodes'][path[-1]]['parent'] is not None:
            path.append(tree['nodes'][path[-1]]['parent'])
        paths[key] = list(reversed(path))
    current = 'root'
    while current not in candidates:
        choices = {path[path.index(current)+1] for path in paths.values() if current in path and path[-1] != current}
        parent_visits = max(1, tree['nodes'][current]['visits'])
        def priority(key):
            node = tree['nodes'][key]
            uct = (node['value_sum']/node['visits'] + policy.exploration_weight *
                   math.sqrt(math.log(parent_visits+1)/node['visits'])) if node['visits'] else float('inf')
            return (-uct, node['node_id'])
        current = min(choices, key=priority)
        paths = {key:path for key,path in paths.items() if current in path}
    selected = tree['nodes'][current]['node_id']
    tree.update(status='searching', stop_reason=None, selected={'node_id': selected, 'action_id': current,
        'plan_version': (state.get('plan_manifest') or {}).get('plan_version')})
    return [selected], _update(state, tree)


def finish_frontier(state, *, waiting=False):
    """Publish the root scheduler's actual end/wait state without a rollout."""
    prior=(state.get('method_workflow') or {}).get('lats')
    if not prior or prior.get('selected') or prior['status']=='stopped': return {}
    if prior.get('binding') != _binding(state,LatsPolicy.model_validate(configured(state) or {})):
        raise ValueError('lats_binding_changed')
    tree=deepcopy(prior)
    tree.update(status='waiting' if waiting else 'ready',
        stop_reason='deferred_root_retry' if waiting else 'no_eligible_read_actions')
    return _update(state,tree)


def observe_results(state, admitted, *, value_scorer=None):
    """Backpropagate a real root-admitted result once; no hypothetical evidence."""
    prior = (state.get('method_workflow') or {}).get('lats')
    if not prior or not prior.get('selected'): return {}
    policy = LatsPolicy.model_validate(configured(state) or {})
    if prior.get('binding') != _binding(state, policy):
        raise ValueError('lats_binding_changed')
    tree = deepcopy(prior)
    selected = tree['selected']
    if selected['plan_version']!=(state.get('plan_manifest') or {}).get('plan_version'): return {}
    expected = (state.get('tool_handoffs') or {}).get(selected['node_id']) or {}
    operation = expected.get('operation_id')
    receipt = (admitted.get('accepted_tool_operations') or {}).get(operation)
    if (not receipt or operation in tree['observations'] or receipt.get('node_id') != selected['node_id']
            or receipt.get('plan_version') != selected['plan_version']): return {}
    outcomes = [row for row in admitted.get('node_outcomes') or [] if row.get('operation_id') == operation]
    if any(row.get('status') == 'awaiting_approval' for row in outcomes): return {}
    from app.query_understanding import identity
    def material(item):
        return identity({'content': item.get('content'), 'source_url': item.get('source_url'),
            'source_type': item.get('source_type')})
    previous = {material(item) for item in state.get('collected_evidence') or []}
    references = set(receipt.get('evidence_ids') or []) if receipt.get('status') == 'accepted' else set()
    novel = []
    for item in admitted.get('collected_evidence') or []:
        key = material(item)
        if item.get('evidence_id') in references and item.get('content', '').strip() and key not in previous:
            novel.append(item); previous.add(key)
    full = sum((item.get('acquisition') or {}).get('coverage') == 'full_text' for item in novel)
    material_reward = min(1., .5*full + .1*(len(novel)-full))
    semantic_weight = float(policy.semantic_value_weight)
    semantic_value = None
    if semantic_weight > 0.0 and novel:
        scorer = value_scorer or bm25_value_scorer
        raw_val = float(scorer(state.get('user_query') or '', novel))
        if not math.isfinite(raw_val) or not 0.0 <= raw_val <= 1.0:
            raise ValueError('lats_semantic_value_invalid')
        semantic_value = raw_val
        reward = round((1.0 - semantic_weight) * material_reward + semantic_weight * semantic_value, 6)
    else:
        reward = material_reward
    key = selected['action_id']
    while key is not None:
        node = tree['nodes'][key]
        node['visits'] += 1; node['value_sum'] += reward
        key = node['parent']
    tree['observations'][operation] = {'node_id': selected['node_id'], 'new_materials': len(novel),
        'new_full_texts': full, 'material_reward': material_reward,
        **({'semantic_value': semantic_value} if semantic_value is not None else {}),
        'reward': reward, 'result_status': receipt.get('status'),
        'meaning': 'material_gain_and_relevance_not_truth' if semantic_value is not None else 'material_gain_not_truth'}
    tree['iterations'] += 1
    tree['selected'] = None
    return _update(state, tree)
