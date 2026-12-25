"""Bounded local SPLADE max-pooled masked-LM document representations (batched + warm --serve)."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys
from contextlib import redirect_stderr, redirect_stdout

MAX_CHUNKS = 200
_BATCH_SIZE = 16
_MODEL_CACHE: dict[tuple[str, str], tuple[object, object, int, str]] = {}


def _get_bundle(model_name: str, revision: str):
    key = (model_name, revision)
    cached = _MODEL_CACHE.get(key)
    if cached is not None:
        return cached
    from transformers import AutoModelForMaskedLM, AutoTokenizer
    _MODEL_CACHE.clear()
    tokenizer = AutoTokenizer.from_pretrained(model_name, revision=revision, local_files_only=True, trust_remote_code=False)
    model = AutoModelForMaskedLM.from_pretrained(
        model_name, revision=revision, local_files_only=True, trust_remote_code=False, use_safetensors=True,
    )
    model.eval()
    vocab = tokenizer.get_vocab()
    vocab_max_id = max(vocab.values(), default=-1)
    vocab_encoded = json.dumps(vocab, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    vocabulary_identity = hashlib.sha256(vocab_encoded).hexdigest()
    bundle = (tokenizer, model, vocab_max_id, vocabulary_identity)
    _MODEL_CACHE[key] = bundle
    return bundle


def _encode_chunks(chunks: list[str], options: dict) -> dict:
    import torch
    if not isinstance(chunks, list) or not 1 <= len(chunks) <= MAX_CHUNKS:
        raise ValueError('sparse_chunk_limit')
    if any(not isinstance(item, str) or len(item) > 4000 for item in chunks):
        raise ValueError('sparse_input_invalid')
    model_name, revision = options['model'], options['revision']
    tokenizer, model, vocab_max_id, vocabulary_identity = _get_bundle(model_name, revision)
    maximum = int(options['max_input_tokens']); top_k = int(options['top_k'])
    model_limit = getattr(model.config, 'max_position_embeddings', None)
    if isinstance(model_limit, int) and maximum > model_limit:
        raise ValueError('sparse_model_context_limit')

    # Length-sort chunks to minimize padding inside batch_size=16 passes, then restore order.
    order = sorted(range(len(chunks)), key=lambda idx: len(chunks[idx]))
    result: list[dict | None] = [None] * len(chunks)
    largest = 0; vocab_size = None

    with torch.inference_mode():
        for start in range(0, len(order), _BATCH_SIZE):
            batch_indices = order[start : start + _BATCH_SIZE]
            batch = [chunks[idx] for idx in batch_indices]
            # Single tokenization call returning padded tensors + exact token counts via attention_mask.
            inputs = tokenizer(batch, add_special_tokens=True, truncation=False, padding=True, return_tensors='pt')
            counts = inputs['attention_mask'].sum(dim=1).tolist()
            largest = max(largest, *counts)
            if any(count > maximum for count in counts):
                raise ValueError('sparse_input_exceeds_model_context')
            logits = model(**inputs).logits
            if logits.ndim != 3 or not torch.isfinite(logits).all():
                raise ValueError('sparse_model_invalid_output')
            values = torch.amax(torch.log1p(torch.relu(logits)) * inputs['attention_mask'].unsqueeze(-1), dim=1)
            vocab_size = int(values.shape[1]); limit = min(top_k, vocab_size)
            if vocab_max_id >= vocab_size:
                raise ValueError('sparse_vocabulary_mismatch')
            weights, indices = torch.topk(values, k=limit, dim=1, sorted=True)
            nonzero = (values > 0).sum(dim=1).tolist()
            for row, orig_idx in enumerate(batch_indices):
                terms = [
                    {'token_id': int(token), 'weight': float(weight)}
                    for token, weight in zip(indices[row].tolist(), weights[row].tolist())
                    if weight > 0
                ]
                result[orig_idx] = {
                    'terms': terms, 'input_tokens': int(counts[row]),
                    'nonzero_before_top_k': int(nonzero[row]), 'top_k_truncated': nonzero[row] > limit,
                }

    return {
        'profile': {
            'kind': 'splade_masked_lm_max_pool', 'model': model_name, 'revision': revision,
            'tokenizer_vocabulary_id': vocabulary_identity, 'vocabulary_size': vocab_size,
            'maximum_input_tokens': maximum, 'top_k': top_k, 'pooling': 'max_log1p_relu_masked_logits',
            'local_files_only': True, 'trust_remote_code': False, 'weights_format': 'safetensors_required',
            'transformers_version': importlib.metadata.version('transformers'), 'torch_version': str(torch.__version__),
        },
        'vectors': result,
        'coverage': {'chunk_count': len(chunks), 'largest_input_tokens': largest, 'truncated_inputs': 0},
    }


def run(path, options):
    payload = json.loads(path.read_text(encoding='utf-8'))
    return _encode_chunks(payload['chunks'], options)


def _serve() -> None:
    real_stdout = sys.stdout
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
            try:
                req = json.loads(line)
                result = _encode_chunks(req['chunks'], req['options'])
                payload = {'ok': True, 'result': result}
            except Exception as error:
                code = str(error)
                payload = {'ok': False, 'error': code if isinstance(error, ValueError) and code.startswith('sparse_') else 'sparse_local_model_unavailable'}
        real_stdout.write(json.dumps(payload, ensure_ascii=True, allow_nan=False) + '\n')
        real_stdout.flush()


if __name__ == '__main__':
    if len(sys.argv) >= 2 and sys.argv[1] == '--serve':
        _serve()
    else:
        with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
            try:
                payload = {'ok': True, 'result': run(Path(sys.argv[1]), json.loads(sys.argv[2]))}
            except Exception as error:
                code = str(error)
                payload = {'ok': False, 'error': code if isinstance(error, ValueError) and code.startswith('sparse_') else 'sparse_local_model_unavailable'}
        print(json.dumps(payload, ensure_ascii=True, allow_nan=False))
