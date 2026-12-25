"""Bounded, local document/query encoder for pooled and token-level features (batched + warm --serve)."""
from __future__ import annotations

import base64
from contextlib import redirect_stderr, redirect_stdout
import importlib.metadata
import json
import os
from pathlib import Path
import sys

_MODEL_CACHE: dict[tuple[str, str], object] = {}
_BATCH_SIZE = 16


def _get_model(model_name: str, revision: str):
    key = (model_name, revision)
    cached = _MODEL_CACHE.get(key)
    if cached is not None:
        return cached
    from sentence_transformers import SentenceTransformer
    _MODEL_CACHE.clear()
    model = SentenceTransformer(
        model_name,
        revision=revision,
        device='cpu',
        local_files_only=True,
        trust_remote_code=False,
        model_kwargs={'use_safetensors': True},
    )
    model.eval()
    _MODEL_CACHE[key] = model
    return model


def _encode_payload(chunks: list[str], prefix: str, options: dict) -> dict:
    import torch
    if not isinstance(chunks, list) or not 1 <= len(chunks) <= 200:
        raise ValueError('multivector_chunk_limit')
    if any(not isinstance(item, str) or len(item) > 4000 for item in chunks):
        raise ValueError('multivector_input_invalid')
    model = _get_model(options['model'], options['revision'])
    tokenizer = getattr(model, 'tokenizer', None)
    if tokenizer is None or not getattr(tokenizer, 'is_fast', False):
        raise ValueError('multivector_fast_tokenizer_required')
    maximum = int(options['max_input_tokens']); model_limit = getattr(model, 'max_seq_length', None)
    if not isinstance(model_limit, int) or model_limit < maximum:
        raise ValueError('multivector_model_context_limit')

    full_texts = [prefix + text for text in chunks]
    aligned = tokenizer(full_texts, add_special_tokens=True, truncation=False, return_offsets_mapping=True)
    all_ids = aligned['input_ids']
    all_offsets = aligned['offset_mapping']
    for ids, offsets in zip(all_ids, all_offsets, strict=True):
        if len(ids) > maximum:
            raise ValueError('multivector_input_exceeds_model_context')
        if len(offsets) != len(ids):
            raise ValueError('multivector_token_alignment_unavailable')

    # Sort indices by token length to minimize padding inside dynamic mini-batches.
    order = sorted(range(len(chunks)), key=lambda idx: len(all_ids[idx]))
    vectors: list[dict | None] = [None] * len(chunks)
    total_bytes = 0; token_dim = None; pooled_dim = None
    prefix_len = len(prefix)

    with torch.inference_mode():
        for batch_start in range(0, len(order), _BATCH_SIZE):
            batch_indices = order[batch_start : batch_start + _BATCH_SIZE]
            batch_full = [full_texts[idx] for idx in batch_indices]
            features = model.tokenize(batch_full)
            result = model.forward(features)
            token_batch = result['token_embeddings']
            pooled_batch = result['sentence_embedding']
            attention_batch = result['attention_mask']

            for row_pos, orig_idx in enumerate(batch_indices):
                ids = all_ids[orig_idx]
                offsets = all_offsets[orig_idx]
                full = full_texts[orig_idx]
                seq_len = len(ids)
                actual_ids = features['input_ids'][row_pos, :seq_len].tolist()
                attention = attention_batch[row_pos]
                if actual_ids != ids or int(attention.sum().item()) != seq_len or not bool(torch.all(attention[:seq_len] == 1)):
                    raise ValueError('multivector_token_alignment_unavailable')
                tokens = token_batch[row_pos, :seq_len]
                pooled = pooled_batch[row_pos]
                if tokens.ndim != 2 or pooled.ndim != 1 or len(tokens) != seq_len:
                    raise ValueError('multivector_model_invalid_output')
                if not torch.isfinite(tokens).all() or not torch.isfinite(pooled).all():
                    raise ValueError('multivector_model_invalid_output')
                norms = torch.linalg.vector_norm(tokens, dim=1, keepdim=True)
                pooled_norm = torch.linalg.vector_norm(pooled)
                if torch.any(norms <= 0) or pooled_norm <= 0:
                    raise ValueError('multivector_model_invalid_output')
                tokens_np = (tokens / norms).cpu().float().numpy().astype('<f4', copy=False)
                pooled_np = (pooled / pooled_norm).cpu().float().numpy().astype('<f4', copy=False)
                if token_dim is not None and (tokens_np.shape[1] != token_dim or pooled_np.shape[0] != pooled_dim):
                    raise ValueError('multivector_dimension_mismatch')
                token_dim = int(tokens_np.shape[1]); pooled_dim = int(pooled_np.shape[0])
                if not 1 <= token_dim <= 4096 or not 1 <= pooled_dim <= 4096:
                    raise ValueError('multivector_dimension_limit')
                token_bytes = tokens_np.tobytes(); pooled_bytes = pooled_np.tobytes()
                total_bytes += len(token_bytes) + len(pooled_bytes)
                if total_bytes > 12 * 1024 * 1024:
                    raise ValueError('multivector_source_budget_exceeded')
                locations = []
                for start, end in offsets:
                    if not 0 <= start <= end <= len(full):
                        raise ValueError('multivector_token_alignment_unavailable')
                    usable = end > start and start >= prefix_len
                    locations.append({'start': start - prefix_len, 'end': end - prefix_len} if usable else None)
                if not any(item is not None for item in locations):
                    raise ValueError('multivector_no_source_tokens')
                vectors[orig_idx] = {
                    'input_tokens': seq_len,
                    'locations': locations,
                    'tokens_f32le': base64.b64encode(token_bytes).decode('ascii'),
                    'pooled_f32le': base64.b64encode(pooled_bytes).decode('ascii'),
                }

    return {
        'vectors': vectors,
        'observed': {
            'token_dimension': token_dim, 'pooled_dimension': pooled_dim,
            'stored_bytes': total_bytes, 'input_chunks': len(chunks), 'truncated_inputs': 0,
            'sentence_transformers_version': importlib.metadata.version('sentence-transformers'),
            'transformers_version': importlib.metadata.version('transformers'), 'torch_version': str(torch.__version__),
            'maximum_sequence_tokens': model_limit, 'tokenizer': 'fast_offset_mapping_verified_against_model_input_ids',
            'normalization': 'l2_per_token_and_sentence', 'dtype': 'float32_little_endian',
        },
    }


def run(path, options):
    payload = json.loads(path.read_text(encoding='utf-8'))
    return _encode_payload(payload['chunks'], payload['prefix'], options)


def _serve() -> None:
    real_stdout = sys.stdout
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
            try:
                req = json.loads(line)
                result = _encode_payload(req['chunks'], req['prefix'], req['options'])
                payload = {'ok': True, 'result': result}
            except Exception as error:
                code = str(error)
                payload = {'ok': False, 'error': code if isinstance(error, ValueError) and code.startswith('multivector_') else 'multivector_local_model_unavailable'}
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
                payload = {'ok': False, 'error': code if isinstance(error, ValueError) and code.startswith('multivector_') else 'multivector_local_model_unavailable'}
        print(json.dumps(payload, ensure_ascii=True, allow_nan=False))
