"""Bounded RAPTOR navigation over one owner's retained material.

Independent adaptation of global/local UMAP, BIC-selected soft GMM, recursive
summaries and collapsed-tree retrieval from parthsarthi03/raptor, revision
7da1d48a7e1d7dec61a63c9d9aae84e2dfaa5767. Summaries route to original passages;
they never become evidence. The caller owns models, budget and persistence.
"""
from __future__ import annotations

import asyncio
import math
import inspect
from copy import deepcopy

from pydantic import BaseModel, Field, model_validator

VERSION = 'adrs-raptor-evidence-tree-v1'


class RaptorPolicy(BaseModel):
    max_layers: int = Field(default=3, ge=1, le=6)
    max_leaves: int = Field(default=256, ge=2, le=1024)
    leaf_chars: int = Field(default=1800, ge=128, le=4000)
    max_nodes: int = Field(default=512, ge=4, le=2048)
    max_cluster_chars: int = Field(default=12000, ge=512, le=24000)
    summary_chars: int = Field(default=1200, ge=128, le=2000)
    reduction_dimensions: int = Field(default=10, ge=2, le=20)
    max_clusters: int = Field(default=12, ge=1, le=32)
    membership_threshold: float = Field(default=.1, gt=0, lt=1)
    seed: int = 42
    model_config = {'extra': 'forbid', 'frozen': True}

    @model_validator(mode='after')
    def usable_capacity(self):
        if self.max_cluster_chars < max(self.leaf_chars, self.summary_chars):
            raise ValueError('raptor_cluster_capacity_below_leaf_or_summary')
        if self.max_nodes < self.max_leaves:
            raise ValueError('raptor_node_limit_below_leaf_limit')
        return self


def _vectors(values, count=None, dimension=None):
    # Query planning needs the policy only. Keep native array libraries out
    # of both public-only API and worker processes until a vector is used.
    import numpy as np

    matrix = np.asarray(values, dtype=float)
    if (matrix.ndim != 2 or matrix.shape[1] == 0 or not np.isfinite(matrix).all()
            or count is not None and len(matrix) != count
            or dimension is not None and matrix.shape[1] != dimension
            or np.any(np.linalg.norm(matrix, axis=1) == 0)):
        raise ValueError('raptor_invalid_embedding')
    return matrix


def raptor_dependencies_available() -> bool:
    try:
        import sklearn  # noqa: F401
        import umap  # noqa: F401
        return True
    except ImportError:
        return False


def soft_clusters(vectors, policy):
    """Overlapping membership by input position, including identical vectors."""
    import numpy as np
    from sklearn.decomposition import PCA
    from sklearn.mixture import GaussianMixture
    matrix = _vectors(vectors)

    def partition(values, *, local=False):
        if len(values) <= policy.reduction_dimensions+1:
            return [list(range(len(values)))]
        n_comp = min(policy.reduction_dimensions, len(values)-2)
        try:
            from umap import UMAP
            reduced = UMAP(n_components=n_comp,
                n_neighbors=min(len(values)-1, 10 if local else max(2, int(math.sqrt(len(values)-1)))),
                metric='cosine', random_state=policy.seed, transform_seed=policy.seed,
                n_jobs=1, init='random').fit_transform(values)
        except (ValueError, RuntimeError):
            reduced = PCA(n_components=min(n_comp, values.shape[1]), random_state=policy.seed).fit_transform(values)
        if not np.isfinite(reduced).all(): raise ValueError('raptor_nonfinite_projection')
        candidates = [GaussianMixture(n_components=count, random_state=policy.seed,
            reg_covar=1e-5).fit(reduced) for count in range(1, min(policy.max_clusters, len(values)-1)+1)]
        model = min(candidates, key=lambda candidate: candidate.bic(reduced))
        probabilities = model.predict_proba(reduced)
        membership = probabilities >= policy.membership_threshold
        membership[np.arange(len(values)), probabilities.argmax(axis=1)] = True
        return [list(np.flatnonzero(membership[:, index])) for index in range(model.n_components)
                if membership[:, index].any()]

    result = []
    for global_members in partition(matrix):
        for local_members in partition(matrix[global_members], local=True):
            result.append([int(global_members[index]) for index in local_members])
    return [list(group) for group in dict.fromkeys(tuple(sorted(group)) for group in result)]


def _binding(evidence, owner_id, task_id, policy, embedding_identity):
    from app.query_understanding import identity
    if not owner_id or not task_id: raise ValueError('raptor_owner_and_task_required')
    return identity({'version': VERSION, 'owner_id': owner_id, 'task_id': task_id,
        'evidence': evidence, 'policy': policy, 'embedding_identity': embedding_identity})


def _snap_end(text: str, start: int, target_end: int) -> int:
    if target_end >= len(text):
        return len(text)
    floor = start + max(64, int((target_end - start) * 0.78))
    segment = text[floor:target_end]
    for sep in ('\n\n', '\n', '。', '！', '？', '. ', '! ', '? ', '；', '; '):
        pos = segment.rfind(sep)
        if pos != -1:
            return floor + pos + len(sep)
    return target_end


def _leaves(evidence, policy):
    result, seen = [], set()
    total_chars = sum(len(source.get('content') or '') for source in evidence)
    # Use ~15% overlap when corpus fits comfortably inside max_leaves; otherwise zero-overlap fallback
    overlap = int(policy.leaf_chars * 0.15) if total_chars <= int(policy.max_leaves * policy.leaf_chars * 0.8) else 0
    for source in evidence:
        key = source.get('evidence_id')
        if not isinstance(key, str) or not key or key in seen:
            raise ValueError('raptor_duplicate_or_missing_evidence_identity')
        seen.add(key)
        text = source.get('content') or ''
        if not text:
            continue
        start = 0
        while start < len(text):
            if len(result) >= policy.max_leaves:
                raise ValueError('raptor_leaf_limit_exceeded')
            raw_end = min(len(text), start + policy.leaf_chars)
            end = _snap_end(text, start, raw_end)
            if end <= start:
                end = raw_end
            result.append({'node_id': 'leaf-' + str(len(result)), 'layer': 0,
                'evidence_id': key, 'start': start, 'end': end, 'children': [],
                'text': text[start:end], 'vector': None})
            if end >= len(text):
                break
            next_start = max(start + 1, end - overlap)
            start = next_start
    return result


async def build_tree(evidence, *, owner_id, task_id, policy, embed, summarize,
                     cluster=None, save=None, previous=None, check=None,
                     embedding_identity='caller_supplied'):
    """Persist intent and each summary; never replay an unknown provider call.

    summarize must use the root's budgeted client; save persists under the
    current owner/execution lease. Local embeddings may be repeated, but an
    uncommitted provider response requires explicit recovery.
    """
    expected = _binding(evidence, owner_id, task_id, policy.model_dump(), embedding_identity)
    if previous and previous.get('binding') != expected: raise ValueError('raptor_binding_changed')
    tree = deepcopy(previous) if previous else {
        'schema_version': VERSION, 'binding': expected, 'owner_id': owner_id, 'task_id': task_id,
        'policy': policy.model_dump(), 'embedding_identity': embedding_identity,
        'status': 'building', 'layers': 0, 'nodes': _leaves(evidence, policy),
        'pending_summary': None, 'frontier': [], 'groups': None, 'next_frontier': [],
        'summary_semantics': 'navigation_only_not_evidence'}
    if tree.get('pending_summary'): raise ValueError('raptor_summary_recovery_required')
    if tree['status'] == 'ready': return tree

    async def checkpoint():
        if check: check()
        if save: await save(deepcopy(tree))

    async def encode_missing(nodes):
        missing = [node for node in nodes if node['vector'] is None]
        if not missing: return
        if check: check()
        vectors = _vectors(await embed([node['text'] for node in missing]), len(missing), tree.get('dimension'))
        tree['dimension'] = int(vectors.shape[1])
        for node, vector in zip(missing, vectors): node['vector'] = vector.tolist()
        await checkpoint()

    await encode_missing(tree['nodes'])
    if not tree['frontier']:
        tree['frontier'] = [node['node_id'] for node in tree['nodes'] if node['layer'] == 0]
        await checkpoint()
    cluster = cluster or soft_clusters
    while len(tree['frontier']) > 1 and tree['layers'] < policy.max_layers:
        if check: check()
        lookup = {node['node_id']: node for node in tree['nodes']}
        frontier = [lookup[key] for key in tree['frontier']]
        if tree['groups'] is None:
            vectors = [node['vector'] for node in frontier]
            raw = await cluster(vectors, policy) if inspect.iscoroutinefunction(cluster) else await asyncio.to_thread(cluster, vectors, policy)
            if (not raw or any(not group or any(type(i) is not int or i < 0 or i >= len(frontier)
                for i in group) for group in raw)
                    or set(index for group in raw for index in group) != set(range(len(frontier)))):
                raise ValueError('raptor_invalid_cluster_membership')
            groups = []
            for group in dict.fromkeys(tuple(sorted(set(group))) for group in raw):
                batch, size = [], 0
                for index in group:
                    node = frontier[index]
                    if batch and size+len(node['text'])+2 > policy.max_cluster_chars:
                        groups.append(batch); batch, size = [], 0
                    batch.append(node['node_id']); size += len(node['text'])+2
                if batch: groups.append(batch)
            if len(groups) >= len(frontier):
                tree['stop_reason'] = 'cluster_level_did_not_contract'; break
            if len(tree['nodes'])+len(groups) > policy.max_nodes:
                tree['stop_reason'] = 'node_limit'; break
            tree['groups'] = groups
            await checkpoint()
        def _trim_summary(raw_summary: str) -> tuple[str, bool]:
            cleaned = raw_summary.strip()
            if len(cleaned) <= policy.summary_chars:
                return cleaned, False
            end = _snap_end(cleaned, 0, policy.summary_chars)
            trimmed = cleaned[:end].rstrip()
            return (trimmed or cleaned[:policy.summary_chars].rstrip()), True

        layer_new_nodes = []
        if save is None and len(tree['groups']) > 1:
            sem = asyncio.Semaphore(4)
            async def _run_summary(idx, members):
                node_id = f"summary-{tree['layers']+1}-{idx}"
                text = '\n\n'.join(lookup[key]['text'] for key in members)
                async with sem:
                    if check: check()
                    summary = await summarize(text, expected + ':' + node_id)
                if not isinstance(summary, str) or not summary.strip():
                    raise ValueError('raptor_invalid_summary')
                final_text, was_trimmed = _trim_summary(summary)
                return {'node_id': node_id, 'layer': tree['layers']+1,
                    'children': members, 'text': final_text, 'vector': None,
                    **({'summary_trimmed': True} if was_trimmed else {})}
            pending_indices = [(idx, m) for idx, m in enumerate(tree['groups']) if idx >= len(tree['next_frontier'])]
            built = await asyncio.gather(*(_run_summary(idx, m) for idx, m in pending_indices))
            for node in built:
                tree['nodes'].append(node)
                tree['next_frontier'].append(node['node_id'])
                layer_new_nodes.append(node)
        else:
            for index, members in enumerate(tree['groups']):
                if index < len(tree['next_frontier']): continue
                node_id = f"summary-{tree['layers']+1}-{index}"
                text = '\n\n'.join(lookup[key]['text'] for key in members)
                tree['pending_summary'] = node_id
                await checkpoint()
                summary = await summarize(text, expected+':'+node_id)
                if not isinstance(summary, str) or not summary.strip():
                    raise ValueError('raptor_invalid_summary')
                final_text, was_trimmed = _trim_summary(summary)
                node = {'node_id': node_id, 'layer': tree['layers']+1,
                    'children': members, 'text': final_text, 'vector': None,
                    **({'summary_trimmed': True} if was_trimmed else {})}
                tree['nodes'].append(node)
                tree['next_frontier'].append(node_id)
                tree['pending_summary'] = None
                layer_new_nodes.append(node)
                await checkpoint()
        if layer_new_nodes:
            await encode_missing(layer_new_nodes)
        tree['frontier'] = tree['next_frontier']
        tree['next_frontier'], tree['groups'] = [], None
        tree['layers'] += 1
        await checkpoint()
    tree['status'] = 'ready'
    tree.setdefault('stop_reason', 'max_layers' if tree['layers'] == policy.max_layers else 'root_reached')
    await checkpoint()
    return tree


def retrieve(tree, vector, evidence, *, owner_id, task_id, top_k=12):
    """Collapse all layers, expand matching parents, return exact leaf passages."""
    if tree.get('binding') != _binding(evidence, owner_id, task_id, tree['policy'], tree['embedding_identity']):
        raise ValueError('raptor_binding_changed')
    if tree.get('status') != 'ready': raise ValueError('raptor_tree_not_ready')
    if not 1 <= top_k <= tree['policy']['max_leaves']: raise ValueError('raptor_invalid_top_k')
    if not tree['nodes']: return []
    import numpy as np

    query = _vectors([vector], 1, tree['dimension'])[0]
    nodes = tree['nodes']
    vectors = _vectors([node['vector'] for node in nodes], len(nodes), len(query))
    scores = vectors @ query / (np.linalg.norm(vectors, axis=1)*np.linalg.norm(query))
    lookup = {node['node_id']: node for node in nodes}
    score = dict(zip(lookup, scores.tolist()))
    sources = {source['evidence_id']: source for source in evidence}

    def leaves(key):
        node = lookup[key]
        if not node['children']: return [key]
        return list(dict.fromkeys(child for descendant in node['children'] for child in leaves(descendant)))

    # Cap leaves drawn from any single summary cluster on pass 1 to prevent cluster monopoly,
    # then backfill from overflow leaves if top_k slots remain.
    per_cluster_cap = max(2, (top_k + 2) // 3)
    selected, seen, overflow = [], set(), []
    for node in sorted(nodes, key=lambda row: (-score[row['node_id']], -row['layer'], row['node_id'])):
        taken_here = 0
        for key in sorted(leaves(node['node_id']), key=lambda ref: (-score[ref], ref)):
            if key in seen: continue
            leaf = lookup[key]
            source = sources[leaf['evidence_id']]
            entry = {'evidence_id': leaf['evidence_id'], 'start': leaf['start'], 'end': leaf['end'],
                'text': source['content'][leaf['start']:leaf['end']], 'leaf_id': key,
                'navigation_node_id': node['node_id'], 'navigation_score': score[node['node_id']],
                'semantic_support': 'not_established'}
            if node['layer'] > 0 and taken_here >= per_cluster_cap:
                overflow.append((key, entry))
                continue
            seen.add(key)
            taken_here += 1
            selected.append(entry)
            if len(selected) >= top_k: return selected
    for key, entry in overflow:
        if key in seen: continue
        seen.add(key)
        selected.append(entry)
        if len(selected) >= top_k: break
    return selected
