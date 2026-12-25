"""Bounded candidate organization. Fusion relevance never establishes a fact."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Literal

from pydantic import Field, model_validator
from app.research_scope import ScopeRecord

VERSION = 'adrs-candidate-fusion-v1'
ROUTES = {'literal', 'bm25', 'fts', 'dense', 'structure', 'stem', 'learned_sparse', 'paired_dense', 'late_interaction', 'multimodal', 'beam', 'web', 'platform'}


class FusionPolicy(ScopeRecord):
    method: Literal['rrf', 'borda', 'min_max', 'z_score', 'calibrated_convex'] = 'rrf'
    set_mode: Literal['union', 'intersection'] = 'union'
    per_route_top_k: int = Field(default=40, ge=1, le=100)
    global_top_k: int = Field(default=30, ge=1, le=100)
    route_minimum: int = Field(default=1, ge=0, le=3)
    rrf_k: int = Field(default=60, ge=1, le=1000)
    convex_alpha: float = Field(default=0.65, ge=0.0, le=1.0)
    weights: dict[str, float] = Field(default_factory=dict, max_length=16)
    query_aware: bool = True
    diversity: Literal['none', 'mmr'] = 'mmr'
    relevance_weight: float = Field(default=.8, ge=0, le=1)
    near_duplicate_threshold: float = Field(default=.92, ge=.5, le=1)
    suppress_near_duplicates: bool = True

    @model_validator(mode='after')
    def bounded_weights(self):
        if any(key not in ROUTES or not math.isfinite(value) or not 0 < value <= 10
               for key, value in self.weights.items()):
            raise ValueError('fusion_weights_require_known_routes_and_positive_finite_values')
        return self


def freeze_policy(policy: FusionPolicy | dict | None) -> dict:
    from app.query_understanding import identity
    value = policy if isinstance(policy, FusionPolicy) else FusionPolicy.model_validate(policy or {})
    body = {'version': VERSION, 'policy': value.model_dump(mode='json')}
    return {**body, 'policy_id': identity(body), 'learning_to_rank': {
        'status': 'not_enabled', 'reason': 'no_versioned_authorized_query_candidate_relevance_labels_or_trained_model'}}


def frozen_policy(snapshot: dict | None) -> dict:
    if not snapshot:
        return FusionPolicy().model_dump(mode='json')
    if snapshot.get('version') != VERSION:
        raise ValueError('unsupported_frozen_fusion_version')
    frozen = freeze_policy(snapshot.get('policy'))
    if frozen['policy_id'] != snapshot.get('policy_id'):
        raise ValueError('frozen_fusion_identity_mismatch')
    return frozen['policy']


def _tokens(text):
    # Bounded lexical overlap with CJK bigrams + alphanumeric tokens, not semantic equivalence.
    raw = str(text or '')[:4000].casefold()
    out: set[str] = set()
    for span in re.findall(r'[a-z0-9_]+|[\u3400-\u9fff]+', raw):
        if span[0] >= '\u3400':
            if len(span) == 1:
                out.add(span)
            else:
                for i in range(len(span) - 1):
                    out.add(span[i : i + 2])
                    if len(out) >= 512:
                        return out
        else:
            out.add(span)
            if len(out) >= 512:
                return out
    return out


def _overlap(left, right):
    return len(left & right) / len(left | right) if left and right else 0.


_EXACT_QUERY_RE = re.compile(
    r'["“”`]|(?:arxiv|cve|rfc|iso|ieee|doi)[:/\s-]?\d|\b[a-z]+_[a-z0-9_]+\b|\b[A-Z][a-z]+[A-Z][A-Za-z0-9]+\b|\b\d{4}\.\d{4,5}\b'
)
_ANALYTICAL_QUERY_RE = re.compile(
    r'\b(?:benchmark|compare|comparison|vs\.?|latency|throughput|ablation|metric|table|sota|eval\w*|percent|cost)\b|对比|比较|评测|基准|延迟|吞吐|指标|表格|消融',
    re.I,
)
_CONCEPTUAL_QUERY_RE = re.compile(
    r'\b(?:why|how|explain|overview|survey|mechanism|architecture|trade[- ]?offs?|principles?|implications?)\b|为什么|如何|原理|机制|综述|架构|权衡|演进|趋势',
    re.I,
)


def classify_query_fusion_profile(query: str, query_type: str | None = None) -> str:
    """Classify query modality to drive query-adaptive lexical vs. dense/multivector convex weights."""
    q = str(query or '').strip()
    if not q:
        return 'balanced'
    if q.startswith(('chunk:', 'source:', 'entity:', 'phrase:', '"', '“')) or _EXACT_QUERY_RE.search(q):
        return 'exact_lexical'
    if query_type == 'aggregate' or _ANALYTICAL_QUERY_RE.search(q):
        return 'analytical_numeric'
    has_cjk = bool(re.search(r'[\u3400-\u9fff]', q))
    has_en = bool(re.search(r'[A-Za-z]{3,}', q))
    if (has_cjk and has_en) or _CONCEPTUAL_QUERY_RE.search(q):
        return 'conceptual_crosslingual'
    return 'balanced'


def _sigmoid(val: float) -> float:
    clamped = max(-20.0, min(20.0, float(val)))
    return 1.0 / (1.0 + math.exp(-clamped))


def calibrated_convex_rrf_fuse(
    channels: dict[str, list[dict]],
    *,
    query: str = '',
    query_type: str | None = None,
    policy: dict | None = None,
    route_status: dict | None = None,
) -> tuple[list[dict], dict]:
    """Convenience entry for calibrated score-normalized Convex Combination + RRF rank-stability fusion."""
    merged = {'method': 'calibrated_convex', 'query_aware': True, **(policy or {})}
    return fuse_candidates(channels, merged, query=query, query_type=query_type, route_status=route_status)


def fuse_candidates(channels: dict[str, list[dict]], policy: dict | None = None, *,
                    query: str = '', query_type: str | None = None,
                    route_status: dict | None = None) -> tuple[list[dict], dict]:
    """Each input carries scoped id, raw score/direction, content and source key.

    ID coalescing preserves every membership; similar bodies retain their own IDs.
    No retrieval, model, authority widening, cross-owner state, or mutation here.
    """
    cfg = FusionPolicy.model_validate(policy or {})
    if len(channels) > 32 or any(len(rows) > 100 for rows in channels.values()):
        raise ValueError('fusion_input_exceeds_bounded_route_capacity')
    candidates = {}; memberships = defaultdict(list); routes = {}; rules = []
    query_profile = classify_query_fusion_profile(query, query_type) if cfg.query_aware else 'balanced'
    for route, input_rows in channels.items():
        family = route.split(':', 1)[0]
        if family not in ROUTES:
            raise ValueError('fusion_unknown_route_family')
        weight = cfg.weights.get(family, 1.)
        if cfg.query_aware:
            if query.strip().startswith(('chunk:', 'source:', 'entity:', 'phrase:', '"', '“')) and family == 'literal':
                weight *= 2; rules.append({'route': route, 'rule': 'explicit_literal_selector', 'multiplier': 2})
            elif query_type == 'aggregate' and family in {'literal', 'structure'}:
                weight *= 1.5; rules.append({'route': route, 'rule': 'aggregate_structured_route', 'multiplier': 1.5})
            elif cfg.method == 'calibrated_convex':
                if query_profile == 'exact_lexical':
                    if family in {'literal', 'bm25', 'fts', 'learned_sparse'}:
                        weight *= 1.45; rules.append({'route': route, 'rule': 'exact_lexical_boost', 'multiplier': 1.45})
                    elif family in {'dense', 'paired_dense'}:
                        weight *= 0.75; rules.append({'route': route, 'rule': 'exact_lexical_dense_dampen', 'multiplier': 0.75})
                elif query_profile == 'conceptual_crosslingual':
                    if family in {'dense', 'paired_dense', 'late_interaction', 'multimodal'}:
                        weight *= 1.40; rules.append({'route': route, 'rule': 'conceptual_dense_boost', 'multiplier': 1.40})
                    elif family in {'bm25', 'fts'}:
                        weight *= 0.80; rules.append({'route': route, 'rule': 'conceptual_lexical_dampen', 'multiplier': 0.80})
                elif query_profile == 'analytical_numeric':
                    if family in {'bm25', 'fts', 'structure', 'late_interaction', 'learned_sparse'}:
                        weight *= 1.25; rules.append({'route': route, 'rule': 'analytical_numeric_boost', 'multiplier': 1.25})
        unique = []; seen = set(); rejected = 0
        for original_rank, row in enumerate(input_rows, 1):
            key = row.get('id')
            if not isinstance(key, str) or not key or len(key) > 2500:
                raise ValueError('fusion_requires_bounded_scoped_candidate_id')
            if key in seen: continue
            seen.add(key)
            if len(unique) >= cfg.per_route_top_k: break
            raw = row.get('score'); direction = row.get('score_direction', 'higher')
            if direction not in {'higher', 'lower', 'unscored'}:
                raise ValueError('fusion_unknown_score_direction')
            usable = isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw) and abs(raw)<=1e12 and direction != 'unscored'
            if raw is not None and not usable: rejected += 1
            item = {'id': key, 'rank': original_rank, 'raw_score': raw if usable else None,
                'provider_rank':row.get('provider_rank',original_rank),
                'score_direction': direction, 'score_meaning': row.get('score_meaning'),
                'aligned_score': float(raw) * (-1 if direction == 'lower' else 1) if usable else None}
            unique.append(item)
            existing = candidates.get(key)
            if existing is None:
                candidates[key] = dict(row)
            else:
                # Merge richer non-empty metadata/content from subsequent routes instead of dropping.
                for rk, rv in row.items():
                    if rk in ('score', 'score_direction', 'score_meaning', 'provider_rank'):
                        continue
                    if rv and not existing.get(rk):
                        existing[rk] = rv
                    elif rk == 'metadata' and isinstance(rv, dict) and isinstance(existing.get(rk), dict):
                        merged_meta = dict(existing[rk])
                        for mk, mv in rv.items():
                            if mv is not None and mk not in merged_meta:
                                merged_meta[mk] = mv
                        existing[rk] = merged_meta
        values = [item['aligned_score'] for item in unique if item['aligned_score'] is not None]
        low, high = (min(values), max(values)) if values else (None, None)
        mean = sum(values)/len(values) if values else None
        sigma = math.sqrt(sum((value-mean)**2 for value in values)/len(values)) if values else None
        effective = cfg.method
        if effective in {'min_max', 'z_score', 'calibrated_convex'} and len(values) != len(unique): effective = 'rrf'
        routes[route] = {'family': family, 'status': (route_status or {}).get(route, {}).get('status', 'completed' if unique else 'empty'),
            'input_count': len(input_rows), 'retained_count': len(unique), 'weight': weight,
            'requested_method': cfg.method, 'effective_method': effective,
            'query_profile': query_profile,
            'fallback_reason': 'unscored_or_invalid_route_uses_rank_only' if effective != cfg.method else None,
            'score_statistics': {'n': len(values), 'minimum': low, 'maximum': high, 'mean': mean, 'population_stddev': sigma},
            'rejected_scores': rejected, 'per_route_top_k': cfg.per_route_top_k}
        for position, item in enumerate(unique):
            rank = item['rank']
            rrf_norm = (cfg.rrf_k+1)/(cfg.rrf_k+rank)
            # Rank normalization gives each route comparable maximum mass.
            if effective == 'rrf': normalized = rrf_norm
            elif effective == 'borda': normalized = (len(unique)-position)/max(1, len(unique))
            elif effective == 'min_max': normalized = (item['aligned_score']-low)/(high-low) if high != low else (0.85 if len(unique) == 1 else 0.75)
            elif effective == 'calibrated_convex':
                minmax = (item['aligned_score']-low)/(high-low) if high != low else (0.85 if len(unique) == 1 else 0.75)
                z = (item['aligned_score']-mean)/sigma if sigma and sigma > 1e-12 else 0.0
                z_sig = _sigmoid(z)
                calibrated = 0.5 * minmax + 0.5 * z_sig
                item['z_score'] = round(z, 6)
                item['calibrated_score'] = round(calibrated, 6)
                item['rrf_component'] = round(rrf_norm, 6)
                normalized = cfg.convex_alpha * calibrated + (1.0 - cfg.convex_alpha) * rrf_norm
            else:
                z = (item['aligned_score']-mean)/sigma if sigma else 0.
                item['z_score'] = z
                normalized = .5*(1+math.erf(z/math.sqrt(2)))
            item.update(route=route, normalized_score=normalized, weighted_score=normalized*weight)
            memberships[item['id']].append(item)
    required = set(channels)
    admitted = [key for key, entries in memberships.items()
        if cfg.set_mode == 'union' or {entry['route'] for entry in entries} == required]
    # Normalize strictly across active (non-empty) routes so empty/failed routes do not dilute
    # fusion_score relative to MMR redundancy [0, 1].
    configured_weight = sum(route['weight'] for route in routes.values()) or 1.
    active_weight = sum(route['weight'] for route in routes.values() if route['retained_count'] > 0) or configured_weight
    for key in admitted:
        row = candidates[key]
        row['fusion_score'] = sum(item['weighted_score'] for item in memberships[key])/active_weight
        row['fusion_routes'] = memberships[key]
    ordered = sorted((candidates[key] for key in admitted), key=lambda row: (-row['fusion_score'], row['id']))
    # Work only over the bounded global candidate pool for lexical diversity.
    reserved = []; reserved_ids = set()
    for position in range(cfg.route_minimum):
        for route in routes:
            matches = [row for row in ordered if any(entry['route'] == route for entry in row['fusion_routes'])]
            if position < len(matches) and matches[position]['id'] not in reserved_ids and len(reserved) < cfg.global_top_k:
                reserved.append(matches[position]); reserved_ids.add(matches[position]['id'])
    pool = (reserved + [row for row in ordered if row['id'] not in reserved_ids])[:cfg.global_top_k]
    signatures = {row['id']: _tokens(row.get('content')) for row in pool}
    duplicate_groups = []; assigned = set(); suppressed_ids = set()
    for index, row in enumerate(pool):
        if row['id'] in assigned: continue
        peers = [other['id'] for other in pool[index+1:] if other['id'] not in assigned
            and _overlap(signatures[row['id']], signatures[other['id']]) >= cfg.near_duplicate_threshold]
        if peers:
            group = [row['id'], *peers]; assigned.update(group)
            if cfg.suppress_near_duplicates:
                suppressed_ids.update(peers)
            duplicate_groups.append({'representative_id': row['id'], 'candidate_ids': group,
                'meaning': 'bounded_lexical_overlap_not_same_document_or_independent_corroboration',
                'automatic_removal': bool(cfg.suppress_near_duplicates)})
    selected = []; remaining = [row for row in pool if row['id'] not in suppressed_ids]; covered = defaultdict(int); selections = []
    while remaining:
        outstanding = [route for route in routes if covered[route] < cfg.route_minimum
            and any(any(entry['route'] == route for entry in row['fusion_routes']) for row in remaining)]
        eligible = [row for row in remaining if not outstanding
            or any(entry['route'] in outstanding for entry in row['fusion_routes'])]
        def value(row):
            redundancy = max((_overlap(signatures[row['id']], signatures[prior['id']]) for prior in selected), default=0.)
            score = (cfg.relevance_weight*row['fusion_score']-(1-cfg.relevance_weight)*redundancy
                if cfg.diversity == 'mmr' else row['fusion_score'])
            return score, redundancy
        chosen = min(eligible, key=lambda row: (-value(row)[0], row['id']))
        score, redundancy = value(chosen)
        selections.append({'id': chosen['id'], 'position': len(selected)+1, 'selection_score': score,
            'lexical_redundancy': redundancy, 'route_quota_applied': bool(outstanding)})
        selected.append(chosen); remaining.remove(chosen)
        for entry in chosen['fusion_routes']: covered[entry['route']] += 1
    summary = {'version': VERSION, 'policy': cfg.model_dump(mode='json'), 'routes': routes, 'weight_rules': rules,
        'union_count': len(memberships), 'set_candidate_count': len(admitted), 'global_candidate_count': len(pool),
        'active_route_weight': active_weight, 'configured_route_weight': configured_weight,
        'suppressed_duplicate_count': len(suppressed_ids),
        'set_mode': cfg.set_mode, 'intersection_incomplete_routes': [name for name, route in routes.items() if route['status'] in {'failed','not_attempted','partial'}],
        'near_duplicate_groups': duplicate_groups, 'selection': selections, 'route_coverage': dict(covered),
        'source_groups': [{'source_key': key, 'candidate_ids': [row['id'] for row in pool if str(row.get('source_key') or row['id']) == key]}
            for key in sorted({str(row.get('source_key') or row['id']) for row in pool})],
        'independence': 'route_agreement_and_body_overlap_do_not_prove_independent_sources',
        'learning_to_rank': {'status': 'not_enabled', 'reason': 'requires_versioned_authorized_labels_and_model'},
        'diversity_scope': 'bounded_lexical_candidate_pool_before_optional_cross_encoder_not_semantic_deduplication'}
    return selected, summary


def post_rerank_mmr(
    ranked_pairs: list[tuple[float, str]],
    rows_by_id: dict[str, dict],
    *,
    top_n: int,
    lambda_relevance: float = 0.82,
    max_per_source: int | None = None,
) -> list[tuple[float, str]]:
    """Preserve cross-encoder relevance while preventing single-source/near-duplicate domination."""
    if not ranked_pairs or top_n <= 0:
        return []
    ordered = sorted(ranked_pairs, key=lambda pair: (-float(pair[0]), pair[1]))
    scores = [float(pair[0]) for pair in ordered]
    lo, hi = min(scores), max(scores)
    norm_map = {
        doc_id: ((float(sc) - lo) / (hi - lo) if hi > lo else 1.0)
        for sc, doc_id in ordered
    }
    sigs = {doc_id: _tokens((rows_by_id.get(doc_id) or {}).get('content')) for _, doc_id in ordered}
    source_cap = max_per_source if max_per_source is not None else max(2, top_n // 3)
    selected: list[tuple[float, str]] = []
    source_counts: dict[str, int] = defaultdict(int)
    remaining = list(ordered)
    deferred: list[tuple[float, str]] = []

    def source_key_of(doc_id: str) -> str:
        row = rows_by_id.get(doc_id) or {}
        return str(row.get('document_source_id') or row.get('source_key') or doc_id)

    while remaining and len(selected) < top_n:
        best_idx = 0
        best_val = -1e9
        found_under_cap = False
        for idx, (raw_score, doc_id) in enumerate(remaining):
            skey = source_key_of(doc_id)
            if source_counts[skey] >= source_cap:
                continue
            found_under_cap = True
            rel = norm_map[doc_id]
            red = max((_overlap(sigs[doc_id], sigs[prior_id]) for _, prior_id in selected), default=0.0)
            mmr = lambda_relevance * rel - (1.0 - lambda_relevance) * red
            if mmr > best_val:
                best_val = mmr
                best_idx = idx
        if not found_under_cap:
            deferred.extend(remaining)
            break
        chosen = remaining.pop(best_idx)
        selected.append(chosen)
        source_counts[source_key_of(chosen[1])] += 1

    # Backfill from deferred if strict per-source cap left fewer than top_n items
    if len(selected) < top_n and deferred:
        for pair in deferred:
            if len(selected) >= top_n:
                break
            selected.append(pair)
    return selected
