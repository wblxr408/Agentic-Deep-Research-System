"""
BGE Reranker: cross-encoder reranking for improved relevance.

Uses BAAI/bge-reranker-v2-m3 for cross-encoder scoring.
"""

from __future__ import annotations

import logging
import asyncio
from threading import Lock
from typing import TYPE_CHECKING, Any

import torch

if TYPE_CHECKING:
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

from app.config import get_settings

logger = logging.getLogger(__name__)
_SHARED_LOCK = Lock()
_SHARED_RERANKERS: dict[tuple[str, str, int], "Reranker"] = {}


def _resolve_device(configured: str | None) -> str:
    if configured and configured != "auto":
        if configured == "cuda" and not torch.cuda.is_available():
            return "cpu"
        if configured == "mps" and not (hasattr(torch.backends, "mps") and torch.backends.mps.is_available()):
            return "cpu"
        return configured
    if torch.cuda.is_available():
        return "cuda"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def get_shared_reranker(
    model_name: str | None = None,
    device: str | None = None,
    max_length: int | None = None,
) -> "Reranker":
    """Return a process-wide cached Reranker singleton."""
    settings = get_settings()
    resolved_model = model_name or settings.rag.rerank_model
    resolved_device = _resolve_device(device or getattr(settings.rag, "rerank_device", "auto"))
    resolved_max_len = int(max_length or getattr(settings.rag, "rerank_max_length", 2048))
    key = (resolved_model, resolved_device, resolved_max_len)
    with _SHARED_LOCK:
        inst = _SHARED_RERANKERS.get(key)
        if inst is None:
            inst = Reranker(model_name=resolved_model, device=resolved_device, max_length=resolved_max_len)
            _SHARED_RERANKERS[key] = inst
        return inst


class Reranker:
    """
    Cross-encoder reranking using BGE Reranker v2 M3 (long-context aware, thread-safe).
    """

    def __init__(self, model_name: str | None = None, device: str | None = None, max_length: int | None = None):
        settings = get_settings()
        self.model_name = model_name or settings.rag.rerank_model
        self.device = _resolve_device(device or getattr(settings.rag, "rerank_device", "auto"))
        self.max_length = int(max_length or getattr(settings.rag, "rerank_max_length", 2048))
        self._model: Any = None
        self._tokenizer: Any = None
        self._load_lock = Lock()
        logger.info(f"Reranker: using model={self.model_name}, device={self.device}, max_length={self.max_length}")

    @property
    def model(self) -> Any:
        with self._load_lock:
            if self._model is None:
                from transformers import AutoModelForSequenceClassification
                self._model = AutoModelForSequenceClassification.from_pretrained(
                    self.model_name,
                    torch_dtype=torch.float16 if self.device == "cuda" else torch.float32,
                )
                self._model.to(self.device)
                self._model.eval()
                logger.info("Reranker: model loaded successfully")
            return self._model

    @property
    def tokenizer(self) -> Any:
        with self._load_lock:
            if self._tokenizer is None:
                from transformers import AutoTokenizer
                self._tokenizer = AutoTokenizer.from_pretrained(self.model_name)
            return self._tokenizer

    async def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int = 10,
        batch_size: int = 16,
    ) -> list[float]:
        """
        Rerank documents using cross-encoder scores.
        """
        if not documents:
            return []

        logger.info(f"Reranker: reranking {len(documents)} documents for query '{query[:50]}'")

        return await asyncio.to_thread(self._score_pairs,query,documents,batch_size)

    def _effective_max_length(self) -> int:
        tok_max = getattr(self.tokenizer, "model_max_length", None)
        if isinstance(tok_max, int) and 256 <= tok_max <= 16384:
            return min(self.max_length, tok_max)
        return self.max_length

    def _score_pairs(
        self,
        query: str,
        documents: list[str],
        batch_size: int,
        *,
        aggregation: str = "maxp_blend",
        max_windows_per_doc: int = 8,
    ) -> list[float]:
        """One score per input, in original order; uses Sliding-Window MaxP when a doc exceeds window."""
        effective_max_len = self._effective_max_length()
        model = self.model
        tokenizer = self.tokenizer

        # Reserve tokens for query + special tokens; split oversized docs into 50%-stride overlapping windows
        query_ids = tokenizer.encode(query or "", add_special_tokens=False)
        doc_token_budget = max(128, effective_max_len - min(len(query_ids), effective_max_len // 3) - 16)
        # Approximate char window aligned with token budget (conservative for mixed CJK/ASCII)
        approx_char_window = max(480, int(doc_token_budget * 2.4))

        flat_windows: list[str] = []
        doc_window_slices: list[tuple[int, int]] = []
        for doc in documents:
            doc_text = str(doc or "")
            if len(doc_text) <= approx_char_window:
                start_idx = len(flat_windows)
                flat_windows.append(doc_text)
                doc_window_slices.append((start_idx, start_idx + 1))
            else:
                windows = split_sliding_windows(
                    doc_text,
                    max_chars=approx_char_window,
                    stride_ratio=0.5,
                    max_windows=max_windows_per_doc,
                )
                start_idx = len(flat_windows)
                flat_windows.extend(windows)
                doc_window_slices.append((start_idx, len(flat_windows)))

        flat_scores: list[float] = []
        step = max(1, int(batch_size))
        with torch.no_grad():
            for i in range(0, len(flat_windows), step):
                batch_docs = flat_windows[i : i + step]
                inputs = tokenizer(
                    [query] * len(batch_docs),
                    batch_docs,
                    padding=True,
                    truncation=True,
                    max_length=effective_max_len,
                    return_tensors="pt",
                )
                inputs = {k: v.to(self.device) for k, v in inputs.items()}
                outputs = model(**inputs)
                if outputs.logits.ndim != 2 or outputs.logits.shape[-1] != 1:
                    raise ValueError("reranker_requires_one_logit_per_query_document_pair")
                probs = torch.sigmoid(outputs.logits.squeeze(-1).float()).cpu().tolist()
                if isinstance(probs, float):
                    probs = [probs]
                flat_scores.extend(float(p) for p in probs)

        return [
            aggregate_window_scores(flat_scores[s:e], mode=aggregation)
            for s, e in doc_window_slices
        ]


def split_sliding_windows(
    text: str,
    *,
    max_chars: int = 2400,
    stride_ratio: float = 0.5,
    max_windows: int = 8,
) -> list[str]:
    """Split a long passage into overlapping windows (default 50% stride) without truncating its tail."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return [""]
    win = max(128, int(max_chars))
    if len(cleaned) <= win:
        return [cleaned]
    stride = max(64, int(win * max(0.15, min(0.85, float(stride_ratio)))))
    windows: list[str] = []
    pos = 0
    total = len(cleaned)
    while pos < total and len(windows) < max(1, int(max_windows)):
        end = min(total, pos + win)
        # Prefer snapping window end cleanly to a newline/sentence boundary in the last 15%
        if end < total:
            snap_floor = pos + int(win * 0.82)
            for sep in ("\n\n", "。", ". ", "\n", " "):
                idx = cleaned.rfind(sep, snap_floor, end)
                if idx != -1:
                    end = idx + len(sep)
                    break
        chunk = cleaned[pos:end].strip()
        if chunk:
            windows.append(chunk)
        if end >= total:
            break
        pos += stride
    # Guarantee the tail is represented even if max_windows cap was hit
    if pos < total and windows:
        tail = cleaned[max(0, total - win) :].strip()
        if tail and tail != windows[-1]:
            if len(windows) >= max_windows:
                windows[-1] = tail
            else:
                windows.append(tail)
    return windows or [cleaned[:win]]


def aggregate_window_scores(window_scores: list[float], *, mode: str = "maxp_blend") -> float:
    """Aggregate per-window cross-encoder probabilities via MaxP or 0.85*max + 0.15*mean."""
    vals = [float(s) for s in (window_scores or [])]
    if not vals:
        return 0.0
    if len(vals) == 1:
        return vals[0]
    peak = max(vals)
    avg = sum(vals) / len(vals)
    if mode == "maxp":
        return peak
    if mode == "mean":
        return avg
    return 0.85 * peak + 0.15 * avg


def score_long_document_maxp(
    query: str,
    document: str,
    scorer,
    *,
    max_chars: int = 2400,
    stride_ratio: float = 0.5,
    max_windows: int = 8,
    aggregation: str = "maxp_blend",
) -> tuple[float, list[float]]:
    """Score an arbitrary-length document with any window scorer callable `(query, windows) -> list[float]`."""
    windows = split_sliding_windows(
        document,
        max_chars=max_chars,
        stride_ratio=stride_ratio,
        max_windows=max_windows,
    )
    scores = [float(s) for s in scorer(query, windows)]
    return aggregate_window_scores(scores, mode=aggregation), scores
