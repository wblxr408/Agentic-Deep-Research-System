"""Explicit paired local encoders; a shared space is operator-declared."""
from __future__ import annotations

import atexit
import base64
import binascii
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

from app.channels.execution import CommandRunner
from app.config import get_settings
from app.evidence_chunks import identity

_DEFAULT_COMMAND_RUNNER = CommandRunner
_WARM_WORKER_LOCK = threading.Lock()
_WARM_WORKERS: dict[tuple[str, str], _WarmStdioWorker] = {}
_MAX_WARM_WORKERS = 2
_WARM_IDLE_SECONDS = 300.0
_MAX_RESPONSE_BYTES = 18 * 1024 * 1024


class _WarmStdioWorker:
    """Persistent stdio worker avoiding repeated PyTorch/HF cold starts across requests."""

    def __init__(self, script_path: Path) -> None:
        self._script_path = script_path
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._last_used = 0.0

    def _spawn(self) -> subprocess.Popen[bytes]:
        try:
            from app.security.sandbox import build_sanitized_env, popen_isolation_kwargs
            env = build_sanitized_env("worker")
            iso = popen_isolation_kwargs()
        except Exception:
            env = None
            iso = {}
        return subprocess.Popen(
            [sys.executable, str(self._script_path), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            **iso,
        )

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                from app.security.sandbox import kill_process_tree
                kill_process_tree(proc.pid)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass

    def call(self, request: dict, *, timeout: float) -> str:
        line = (json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            now = time.monotonic()
            if self._proc is not None and (self._proc.poll() is not None or now - self._last_used > _WARM_IDLE_SECONDS):
                self.close()
            if self._proc is None:
                self._proc = self._spawn()
            proc = self._proc
            assert proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except Exception:
                self.close()
                raise
            result_box: list[bytes] = []
            err_box: list[BaseException] = []

            def _reader() -> None:
                try:
                    assert proc.stdout is not None
                    data = proc.stdout.readline(_MAX_RESPONSE_BYTES + 1)
                    result_box.append(data)
                except BaseException as exc:
                    err_box.append(exc)

            reader_thread = threading.Thread(target=_reader, daemon=True)
            reader_thread.start()
            reader_thread.join(timeout=timeout)
            if reader_thread.is_alive():
                self.close()
                raise TimeoutError("multivector_worker_timeout")
            if err_box:
                self.close()
                raise err_box[0]
            raw = result_box[0] if result_box else b""
            if not raw or len(raw) > _MAX_RESPONSE_BYTES:
                self.close()
                raise ValueError("multivector_local_model_unavailable")
            self._last_used = time.monotonic()
            return raw.decode("utf-8", errors="replace")


def close_warm_multivector_workers() -> None:
    with _WARM_WORKER_LOCK:
        workers = list(_WARM_WORKERS.values())
        _WARM_WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(close_warm_multivector_workers)


def _get_warm_worker(model: str, revision: str) -> _WarmStdioWorker:
    key = (model, revision)
    with _WARM_WORKER_LOCK:
        worker = _WARM_WORKERS.get(key)
        if worker is None:
            if len(_WARM_WORKERS) >= _MAX_WARM_WORKERS:
                oldest_key = next(iter(_WARM_WORKERS))
                oldest = _WARM_WORKERS.pop(oldest_key)
                oldest.close()
            worker = _WarmStdioWorker(Path(__file__).with_name("multivector_worker.py"))
            _WARM_WORKERS[key] = worker
        return worker


def validate_normalized_f32_block(block: bytes, dimension: int) -> None:
    """Vectorized NumPy validation of float32 finiteness and L2 unit norm (0.98..1.02)."""
    stride = dimension * 4
    if not block or dimension <= 0 or len(block) % stride != 0:
        raise ValueError("multivector_invalid_output")
    if np is not None:
        arr = np.frombuffer(block, dtype="<f4").reshape(-1, dimension)
        if not np.all(np.isfinite(arr)):
            raise ValueError("multivector_invalid_output")
        norms_sq = np.einsum("ij,ij->i", arr, arr, optimize=False)
        # Check in float64 bounds for parity with math.sqrt(sum(x*x)) in [0.98, 1.02].
        if not np.all(np.isfinite(norms_sq)):
            raise ValueError("multivector_invalid_output")
        norms = np.sqrt(norms_sq.astype(np.float64, copy=False))
        if np.any((norms < 0.98) | (norms > 1.02)):
            raise ValueError("multivector_invalid_output")
        return
    if any(not math.isfinite(item[0]) for item in struct.iter_unpack("<f", block)):
        raise ValueError("multivector_invalid_output")
    for offset in range(0, len(block), stride):
        norm = math.sqrt(sum(value[0] * value[0] for value in struct.iter_unpack("<f", block[offset : offset + stride])))
        if not 0.98 <= norm <= 1.02:
            raise ValueError("multivector_invalid_output")


def paired_configuration():
    cfg=get_settings().rag
    for model,revision in ((cfg.multivector_document_model,cfg.multivector_document_revision),
            (cfg.multivector_query_model,cfg.multivector_query_revision)):
        if (not model or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',model) or '..' in model
                or not revision or not re.fullmatch(r'[a-fA-F0-9]{40}',revision)):
            raise ValueError('multivector_requires_pinned_model_pair')
    if not cfg.multivector_space or not re.fullmatch(r'[A-Za-z0-9_.-]{1,120}',cfg.multivector_space):
        raise ValueError('multivector_requires_declared_shared_space')
    digest=lambda text:hashlib.sha256(text.encode('utf-8')).hexdigest()
    pair={'space':cfg.multivector_space,'space_compatibility':'operator_declared_not_inferred_from_dimension',
        'document_model':cfg.multivector_document_model,'document_revision':cfg.multivector_document_revision,
        'query_model':cfg.multivector_query_model,'query_revision':cfg.multivector_query_revision,
        'document_prefix_digest':digest(cfg.multivector_document_prefix),'query_prefix_digest':digest(cfg.multivector_query_prefix),
        'maximum_input_tokens':cfg.multivector_max_input_tokens,'local_files_only':True,'trust_remote_code':False,
        'normalization':'l2_per_token_and_sentence'}
    pair['pair_id']=identity(pair)
    return pair


def encode_paired_texts(chunks,*,role='document',timeout=180):
    if role not in {'document','query'}:raise ValueError('multivector_invalid_role')
    pair=paired_configuration();cfg=get_settings().rag
    if not 1<=len(chunks)<=200:raise ValueError('multivector_chunk_limit')
    if not isinstance(timeout,(int,float)) or not 0<timeout<=180:raise ValueError('multivector_deadline_unavailable')
    options={'model':pair[role+'_model'],'revision':pair[role+'_revision'],'max_input_tokens':pair['maximum_input_tokens']}
    prefix = getattr(cfg, 'multivector_' + role + '_prefix')
    raw = None
    if CommandRunner is _DEFAULT_COMMAND_RUNNER and os.getenv('ADRS_WARM_WORKERS', '1') != '0':
        try:
            worker = _get_warm_worker(options['model'], options['revision'])
            raw = worker.call({'chunks': chunks, 'prefix': prefix, 'options': options}, timeout=float(timeout))
        except Exception:
            raw = None
    if raw is None:
        with tempfile.TemporaryDirectory(prefix='adrs-multivector-') as directory:
            path=Path(directory)/'chunks.json';path.write_text(json.dumps({'chunks':chunks,'prefix':prefix},ensure_ascii=False),encoding='utf-8')
            raw=CommandRunner().run([sys.executable,str(Path(__file__).with_name('multivector_worker.py')),
                str(path),json.dumps(options,ensure_ascii=True)],timeout=timeout,max_bytes=_MAX_RESPONSE_BYTES)
    try:payload=json.loads(raw)
    except ValueError:raise ValueError('multivector_local_model_unavailable') from None
    if not isinstance(payload,dict) or not payload.get('ok'):
        raise ValueError(payload.get('error','multivector_local_model_unavailable') if isinstance(payload,dict) else 'multivector_local_model_unavailable')
    output=payload.get('result')
    if not isinstance(output,dict):raise ValueError('multivector_invalid_output')
    observed=output.get('observed');vectors=output.get('vectors')
    if not isinstance(observed,dict) or not isinstance(vectors,list) or len(vectors)!=len(chunks):raise ValueError('multivector_invalid_output')
    token_dim=observed.get('token_dimension');pooled_dim=observed.get('pooled_dimension')
    if not isinstance(token_dim,int) or not isinstance(pooled_dim,int) or not 1<=token_dim<=4096 or not 1<=pooled_dim<=4096:
        raise ValueError('multivector_invalid_output')
    decoded=[];total=0
    for text,vector in zip(chunks,vectors,strict=True):
        if not isinstance(vector,dict):raise ValueError('multivector_invalid_output')
        count=vector.get('input_tokens');locations=vector.get('locations')
        if not isinstance(count,int) or not 1<=count<=pair['maximum_input_tokens'] or not isinstance(locations,list) or len(locations)!=count:
            raise ValueError('multivector_invalid_output')
        if any(item is not None and (not isinstance(item,dict) or not isinstance(item.get('start'),int)
                or not isinstance(item.get('end'),int) or not 0<=item['start']<item['end']<=len(text)) for item in locations):
            raise ValueError('multivector_invalid_offsets')
        if not any(item is not None for item in locations):raise ValueError('multivector_no_source_tokens')
        try:token_bytes=base64.b64decode(vector['tokens_f32le'],validate=True);pooled_bytes=base64.b64decode(vector['pooled_f32le'],validate=True)
        except (KeyError,TypeError,ValueError,binascii.Error):raise ValueError('multivector_invalid_output') from None
        if len(token_bytes)!=count*token_dim*4 or len(pooled_bytes)!=pooled_dim*4:raise ValueError('multivector_invalid_output')
        validate_normalized_f32_block(token_bytes, token_dim)
        validate_normalized_f32_block(pooled_bytes, pooled_dim)
        total+=len(token_bytes)+len(pooled_bytes)
        decoded.append({'token_bytes':token_bytes,'pooled_bytes':pooled_bytes,'locations':locations,'input_tokens':count})
    if total>12*1024*1024 or observed.get('stored_bytes')!=total or observed.get('truncated_inputs')!=0:
        raise ValueError('multivector_invalid_output')
    return {'pair':pair,'observed':observed,'vectors':decoded}
