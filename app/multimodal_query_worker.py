"""One complete text query in the same local CLIP projection space as images (supports warm --serve)."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import sys

_MODEL_CACHE: dict[tuple[str, str], tuple[object, object, str, int]] = {}


def _get_clip_bundle(model_name: str, revision: str):
    key = (model_name, revision)
    cached = _MODEL_CACHE.get(key)
    if cached is not None:
        return cached
    from transformers import CLIPModel, CLIPProcessor
    _MODEL_CACHE.clear()
    processor = CLIPProcessor.from_pretrained(model_name, revision=revision, local_files_only=True, trust_remote_code=False)
    model = CLIPModel.from_pretrained(model_name, revision=revision, local_files_only=True, trust_remote_code=False, use_safetensors=True)
    model.eval()
    tokenizer = processor.tokenizer
    if not getattr(tokenizer, 'is_fast', False):
        raise ValueError('multimodal_fast_tokenizer_required')
    maximum = getattr(model.config.text_config, 'max_position_embeddings', None)
    if not isinstance(maximum, int) or not 3 <= maximum <= 1024:
        raise ValueError('multimodal_model_context_invalid')
    vocab = json.dumps(tokenizer.get_vocab(), sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    vocab_sha = hashlib.sha256(vocab).hexdigest()
    bundle = (processor, model, vocab_sha, maximum)
    _MODEL_CACHE[key] = bundle
    return bundle


def _encode_query(text: str, options: dict) -> dict:
    import torch
    if not text.strip() or len(text) > 4000:
        raise ValueError('multimodal_query_invalid')
    processor, model, vocab_sha, maximum = _get_clip_bundle(options['model'], options['revision'])
    tokenizer = processor.tokenizer
    inputs = tokenizer(text, add_special_tokens=True, truncation=False, return_tensors='pt')
    token_count = int(inputs['input_ids'].shape[1])
    if token_count > maximum:
        raise ValueError('multimodal_query_exceeds_model_context')
    with torch.inference_mode():
        vector = model.get_text_features(**{key: value for key, value in inputs.items() if key in {'input_ids', 'attention_mask', 'position_ids'}})[0]
        norm = torch.linalg.vector_norm(vector)
        if not torch.isfinite(vector).all() or norm <= 0:
            raise ValueError('multimodal_invalid_output')
        array = (vector / norm).cpu().float().numpy().astype('<f4', copy=False)
    return {
        'vector_f32le': base64.b64encode(array.tobytes()).decode('ascii'),
        'dimension': len(array), 'input_tokens': token_count,
        'profile': {
            'model': options['model'], 'revision': options['revision'], 'normalization': 'l2_image_and_text',
            'tokenizer_vocabulary_id': vocab_sha, 'text_context_tokens': maximum,
            'transformers_version': importlib.metadata.version('transformers'), 'torch_version': str(torch.__version__),
            'local_files_only': True, 'trust_remote_code': False, 'weights_format': 'safetensors_required',
            'dtype': 'float32_little_endian',
        },
    }


def run(path, options):
    return _encode_query(path.read_text(encoding='utf-8'), options)


def _serve() -> None:
    real_stdout = sys.stdout
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        with open(os.devnull, 'w') as sink, redirect_stdout(sink), redirect_stderr(sink):
            try:
                req = json.loads(line)
                result = _encode_query(req['text'], req['options']) if 'text' in req else run(Path(req['path']), req['options'])
                payload = {'ok': True, 'result': result}
            except Exception as error:
                code = str(error)
                payload = {'ok': False, 'error': code if isinstance(error, ValueError) and code.startswith('multimodal_') else 'multimodal_local_model_unavailable'}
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
                payload = {'ok': False, 'error': code if isinstance(error, ValueError) and code.startswith('multimodal_') else 'multimodal_local_model_unavailable'}
        print(json.dumps(payload, ensure_ascii=True, allow_nan=False))
