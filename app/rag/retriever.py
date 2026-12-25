"""
Hybrid Retriever: combines vector search + BM25 + RRF fusion.

Implements the complete hybrid retrieval pipeline.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import OrderedDict
from threading import Lock
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)
_BM25_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+|[a-z0-9]+(?:[-_.][a-z0-9]+)*", re.IGNORECASE)
_CJK_SPAN_RE = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff]+$")
_BM25_INDEX_CACHE: OrderedDict[tuple[str, float, float], tuple[Any, list[str]]] = OrderedDict()
_BM25_CACHE_LOCK = Lock()
_BM25_CACHE_MAX = 32


def _tokenize_one(text: str) -> list[str]:
    tokens: list[str] = []
    for match in _BM25_RUN_RE.findall(text or ""):
        if _CJK_SPAN_RE.match(match):
            if len(match) == 1:
                tokens.append(match)
            else:
                # Emit CJK bigrams for phrase precision plus short-word intact forms
                for idx in range(len(match) - 1):
                    tokens.append(match[idx : idx + 2])
                if len(match) <= 4:
                    tokens.append(match)
        else:
            low = match.lower()
            tokens.append(low)
            if "-" in low or "_" in low or "." in low:
                for sub in re.split(r"[-_.]+", low):
                    if len(sub) >= 2 and sub != low:
                        tokens.append(sub)
    return tokens


def bm25s_tokenize(texts: list[str]) -> list[list[str]]:
    """Bilingual CJK-bigram + ASCII compound tokenizer for Okapi/Lucene BM25 scoring."""
    return [_tokenize_one(text or "") for text in texts]


def _corpus_fingerprint(documents: list[tuple[str, str]]) -> str:
    h = hashlib.blake2b(digest_size=16)
    for doc_id, text in documents:
        h.update(str(doc_id).encode("utf-8", "ignore"))
        h.update(b"\x00")
        h.update(str(text or "").encode("utf-8", "ignore"))
        h.update(b"\x01")
    return h.hexdigest()


def bm25s_rank(
    query: str,
    documents: list[tuple[str, str]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
    top_k: int = 20,
) -> list[tuple[str, float]]:
    """Rank (doc_id, text) candidates using `bm25s` Okapi/Lucene BM25 with bounded index caching."""
    if not query or not documents or top_k <= 0:
        return []
    q_tokens = bm25s_tokenize([query])
    if not q_tokens[0]:
        return []
    cache_key = (_corpus_fingerprint(documents), round(float(k1), 4), round(float(b), 4))
    with _BM25_CACHE_LOCK:
        cached = _BM25_INDEX_CACHE.get(cache_key)
        if cached is not None:
            _BM25_INDEX_CACHE.move_to_end(cache_key)
    if cached is not None:
        retriever, doc_ids = cached
    else:
        corpus_tokens = bm25s_tokenize([text for _, text in documents])
        if not any(corpus_tokens):
            return []
        import bm25s

        retriever = bm25s.BM25(k1=k1, b=b, method="lucene")
        retriever.index(corpus_tokens, show_progress=False)
        doc_ids = [doc_id for doc_id, _ in documents]
        with _BM25_CACHE_LOCK:
            _BM25_INDEX_CACHE[cache_key] = (retriever, doc_ids)
            while len(_BM25_INDEX_CACHE) > _BM25_CACHE_MAX:
                _BM25_INDEX_CACHE.popitem(last=False)
    k = min(top_k, len(doc_ids))
    indices, scores = retriever.retrieve(q_tokens, k=k, show_progress=False)
    ranked: list[tuple[str, float]] = []
    for idx, score in zip(indices[0], scores[0]):
        val = float(score)
        if val > 0.0:
            ranked.append((doc_ids[int(idx)], val))
    return ranked


class HybridRetriever:
    """
    Hybrid retrieval combining pgvector ANN + PostgreSQL BM25 + RRF fusion.

    The RRF (Reciprocal Rank Fusion) formula:
        RRF(d) = Σ 1 / (k + rank(d))
    where k is a constant (default 60) and rank(d) is the rank of document d
    in each individual result list.
    """

    def __init__(self):
        settings = get_settings()
        self.rag_cfg = settings.rag

    @staticmethod
    def reciprocal_rank_fusion(
        result_lists: list[list[tuple[str, float]]],
        k: int = 60,
    ) -> list[tuple[str, float]]:
        """
        Fuse multiple ranked result lists using RRF.

        Args:
            result_lists: List of (doc_id, score) lists from different rankers
            k: RRF constant (higher = more weight to lower ranks)

        Returns:
            Fused list of (doc_id, rrf_score), sorted descending
        """
        scores: dict[str, float] = {}

        for result_list in result_lists:
            for rank, (doc_id, score) in enumerate(result_list, 1):
                if doc_id not in scores:
                    scores[doc_id] = 0.0
                scores[doc_id] += 1.0 / (k + rank)

        return sorted(scores.items(), key=lambda x: x[1], reverse=True)

    @staticmethod
    def normalize_scores(
        results: list[tuple[str, Any]],
        score_key: str = "score",
    ) -> list[tuple[str, float]]:
        """Normalize scores to [0, 1] range."""
        if not results:
            return []

        max_score = max(r[1].get(score_key, 0) if isinstance(r[1], dict) else getattr(r[1], score_key, 0) for r in results)
        min_score = min(r[1].get(score_key, 0) if isinstance(r[1], dict) else getattr(r[1], score_key, 0) for r in results)

        if max_score == min_score:
            return [(r[0], 1.0) for r in results]

        normalized = []
        for doc_id, result in results:
            score = result.get(score_key, 0) if isinstance(result, dict) else getattr(result, score_key, 0)
            normalized_score = (score - min_score) / (max_score - min_score)
            normalized.append((doc_id, normalized_score))

        return normalized

    @staticmethod
    def calibrated_hybrid_fuse(
        channels: dict[str, list[dict[str, Any]]],
        *,
        query: str = "",
        query_type: str | None = None,
        policy: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Score-calibrated query-adaptive Convex Combination + RRF cascade via candidate_fusion."""
        from app.candidate_fusion import calibrated_convex_rrf_fuse

        return calibrated_convex_rrf_fuse(channels, query=query, query_type=query_type, policy=policy)


_HEADING_LINE_RE = re.compile(r"^(#{1,6}\s+.+)$", re.M)
_TABLE_HEADER_RE = re.compile(r"^(\|.+\|\r?\n\|[\s|:\-]+\|)", re.M)


def _chunk_field(chunk: Any, key: str, default: Any = None) -> Any:
    if isinstance(chunk, dict):
        if key in chunk and chunk[key] is not None:
            return chunk[key]
        meta = chunk.get("metadata")
        if isinstance(meta, dict) and key in meta and meta[key] is not None:
            return meta[key]
        return default
    val = getattr(chunk, key, None)
    if val is not None:
        return val
    meta = getattr(chunk, "metadata", None)
    if isinstance(meta, dict) and key in meta and meta[key] is not None:
        return meta[key]
    return default


def expand_hits_to_parent_window(
    hits: list[dict[str, Any]],
    corpus_chunks: list[dict[str, Any]] | dict[str, list[dict[str, Any]]],
    *,
    neighbor_radius: int = 1,
    max_window_bytes: int = 3200,
    include_heading: bool = True,
    include_table_header: bool = True,
) -> list[dict[str, Any]]:
    """Small-to-Big parent-window expansion preserving sibling context, parent headings, and table headers.

    Prevents amputating negations, experimental conditions, formulas, or table column units when
    a sharp retrieval hit lands inside a subsection or table body.
    """
    if not hits:
        return []

    by_doc: dict[str, list[dict[str, Any]]] = {}
    if isinstance(corpus_chunks, dict):
        for doc_id, chunks in corpus_chunks.items():
            by_doc[str(doc_id)] = sorted(
                list(chunks or []),
                key=lambda c: int(_chunk_field(c, "chunk_index", _chunk_field(c, "position", 0)) or 0),
            )
    else:
        for pos, ch in enumerate(corpus_chunks or []):
            doc_id = str(_chunk_field(ch, "document_id", _chunk_field(ch, "source_key", "default")))
            by_doc.setdefault(doc_id, []).append(ch)
        for doc_id, chunks in by_doc.items():
            chunks.sort(key=lambda c: int(_chunk_field(c, "chunk_index", _chunk_field(c, "position", 0)) or 0))

    expanded: list[dict[str, Any]] = []
    seen_windows: set[tuple[str, tuple[int, ...]]] = set()

    for hit in hits:
        row = dict(hit) if isinstance(hit, dict) else {"content": str(hit)}
        doc_id = str(_chunk_field(row, "document_id", _chunk_field(row, "source_key", "default")))
        hit_cid = str(_chunk_field(row, "chunk_id", _chunk_field(row, "id", "")))
        hit_content = str(_chunk_field(row, "content", "") or "")
        doc_chunks = by_doc.get(doc_id) or []

        center_pos: int | None = None
        if doc_chunks:
            hit_idx = _chunk_field(row, "chunk_index", _chunk_field(row, "position", None))
            for idx, ch in enumerate(doc_chunks):
                ch_id = str(_chunk_field(ch, "chunk_id", _chunk_field(ch, "id", "")))
                ch_idx = _chunk_field(ch, "chunk_index", _chunk_field(ch, "position", idx))
                if (hit_cid and ch_id == hit_cid) or (hit_idx is not None and int(ch_idx) == int(hit_idx)):
                    center_pos = idx
                    break

        if center_pos is None or not doc_chunks:
            trimmed = hit_content.encode("utf-8")[:max_window_bytes].decode("utf-8", errors="ignore").strip()
            row["expanded_content"] = trimmed
            row["parent_heading"] = _chunk_field(row, "heading", _chunk_field(row, "section_title", None))
            row["table_header"] = None
            row["window_chunk_indices"] = []
            row["expanded_bytes"] = len(trimmed.encode("utf-8"))
            expanded.append(row)
            continue

        # Locate nearest preceding section heading and table header across earlier chunks
        parent_heading = _chunk_field(doc_chunks[center_pos], "heading", _chunk_field(doc_chunks[center_pos], "section_title", None))
        table_header: str | None = None
        if include_heading and not parent_heading:
            for back in range(center_pos, max(-1, center_pos - 8), -1):
                txt = str(_chunk_field(doc_chunks[back], "content", "") or "")
                matches = _HEADING_LINE_RE.findall(txt)
                if matches:
                    parent_heading = matches[-1].strip()
                    break

        is_table_hit = "|" in hit_content
        if include_table_header and is_table_hit and not _TABLE_HEADER_RE.search(hit_content):
            for back in range(center_pos - 1, max(-1, center_pos - 5), -1):
                txt = str(_chunk_field(doc_chunks[back], "content", "") or "")
                tmatch = _TABLE_HEADER_RE.search(txt)
                if tmatch:
                    table_header = tmatch.group(1).strip()
                    break

        # Build bounded parent window starting from center chunk, then alternating left/right siblings
        budget = max(256, int(max_window_bytes))
        prefix_parts: list[str] = []
        if parent_heading and parent_heading not in hit_content:
            prefix_parts.append(str(parent_heading).strip())
        if table_header and table_header not in hit_content:
            prefix_parts.append(table_header)
        prefix_block = "\n".join(prefix_parts)
        used_bytes = len(prefix_block.encode("utf-8")) + (2 if prefix_block else 0)

        chosen_positions: list[int] = [center_pos]
        center_text = str(_chunk_field(doc_chunks[center_pos], "content", "") or "").strip()
        center_bytes = len(center_text.encode("utf-8"))
        if used_bytes + center_bytes > budget:
            avail = max(128, budget - used_bytes)
            center_text = center_text.encode("utf-8")[:avail].decode("utf-8", errors="ignore").rstrip()
            used_bytes += len(center_text.encode("utf-8"))
            texts_by_pos = {center_pos: center_text}
        else:
            used_bytes += center_bytes
            texts_by_pos = {center_pos: center_text}
            for step in range(1, max(0, int(neighbor_radius)) + 1):
                for cand_pos in (center_pos - step, center_pos + step):
                    if not (0 <= cand_pos < len(doc_chunks)):
                        continue
                    cand_txt = str(_chunk_field(doc_chunks[cand_pos], "content", "") or "").strip()
                    if not cand_txt:
                        continue
                    cand_bytes = len(cand_txt.encode("utf-8")) + 2
                    if used_bytes + cand_bytes <= budget:
                        chosen_positions.append(cand_pos)
                        texts_by_pos[cand_pos] = cand_txt
                        used_bytes += cand_bytes

        chosen_positions.sort()
        win_indices = tuple(
            int(_chunk_field(doc_chunks[p], "chunk_index", _chunk_field(doc_chunks[p], "position", p)) or p)
            for p in chosen_positions
        )
        dedup_key = (doc_id, win_indices)
        if dedup_key in seen_windows:
            continue
        seen_windows.add(dedup_key)

        body = "\n\n".join(texts_by_pos[p] for p in chosen_positions if texts_by_pos.get(p))
        combined = f"{prefix_block}\n\n{body}".strip() if prefix_block else body
        row["expanded_content"] = combined
        row["parent_heading"] = parent_heading
        row["table_header"] = table_header
        row["window_chunk_indices"] = list(win_indices)
        row["expanded_bytes"] = len(combined.encode("utf-8"))
        expanded.append(row)

    return expanded
