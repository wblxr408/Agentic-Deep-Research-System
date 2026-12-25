"""Task-scoped local embedding/clustering, with killable resource ownership.

Only trusted, fixed operations execute here; no model-generated code, shell
commands, remote-code models, or background daemon. One root owns the process.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

MAX_MESSAGE_BYTES = 64*1024*1024


class RaptorWorker:
    def __init__(self, *, model_name=None, revision=None, deadline=None):
        self.model_name, self.revision, self.deadline = model_name, revision, deadline
        self.process = None
        self.last_profile = None
        self.last_batch_coverage = []
        self.dispatched = asyncio.Event()
        self._lock = asyncio.Lock()
        self._closed = False

    async def __aenter__(self): return self

    async def __aexit__(self, error_type, *args): await self.close(abort=error_type is not None)

    async def close(self, *, abort=False):
        self._closed = True
        process = self.process
        if process is None or process.returncode is not None: return
        try:
            if abort: process.kill()
            elif process.stdin: process.stdin.close()
            await asyncio.wait_for(process.wait(), timeout=2)
        except TimeoutError:
            if process.returncode is None: process.kill()
            await asyncio.shield(process.wait())
        except asyncio.CancelledError:
            if process.returncode is None: process.kill()
            await asyncio.shield(process.wait())
            raise
        except ProcessLookupError:
            await process.wait()

    async def _exchange(self, message):
        if self._closed: raise ValueError('raptor_worker_closed')
        remaining = None if self.deadline is None else self.deadline-time.monotonic()
        if remaining is not None and remaining <= 0: raise TimeoutError('raptor_worker_deadline')
        data = json.dumps(message, ensure_ascii=False, allow_nan=False).encode('utf-8')+b'\n'
        if len(data) > MAX_MESSAGE_BYTES: raise ValueError('raptor_worker_input_limit')
        async with self._lock:
            try:
                if self._closed: raise ValueError('raptor_worker_closed')
                remaining = None if self.deadline is None else max(0, self.deadline-time.monotonic())
                async with asyncio.timeout(remaining):
                    if self.process is None:
                        environment = dict(os.environ)
                        environment.update(OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1',
                            NUMBA_NUM_THREADS='1', TOKENIZERS_PARALLELISM='false', HF_HUB_OFFLINE='1',
                            TRANSFORMERS_OFFLINE='1', PYTHONUTF8='1')
                        launch = asyncio.create_task(asyncio.create_subprocess_exec(sys.executable, '-X', 'utf8',
                            '-m', 'app.rag.raptor_worker', cwd=str(Path(__file__).resolve().parents[2]),
                            env=environment, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL, limit=MAX_MESSAGE_BYTES,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0))
                        try:
                            self.process = await asyncio.shield(launch)
                        except asyncio.CancelledError:
                            self.process = await launch
                            raise
                    self.process.stdin.write(data)
                    await self.process.stdin.drain()
                    self.dispatched.set()
                    output = await self.process.stdout.readline()
                    if not output: raise ValueError('raptor_worker_exited_without_result')
                    response = json.loads(output)
                    if not isinstance(response, dict) or not response.get('ok'):
                        raise ValueError(response.get('error', 'raptor_worker_failed') if isinstance(response, dict) else 'raptor_worker_protocol')
                    return response
            except BaseException:
                await self.close(abort=True)
                raise

    async def cluster(self, vectors, policy):
        response = await self._exchange({'operation': 'cluster', 'vectors': vectors, 'policy': policy.model_dump()})
        return response['result']

    async def embed_batch(self, texts):
        response = await self._exchange({'operation': 'embed', 'texts': texts,
            'model_name': self.model_name, 'revision': self.revision})
        self.last_profile = response['profile']
        self.last_batch_coverage = response['coverage']
        return response['result']


def _serve():
    encoder = None
    while True:
        line = sys.stdin.buffer.readline(MAX_MESSAGE_BYTES+1)
        if not line: return
        if len(line) > MAX_MESSAGE_BYTES: raise ValueError('raptor_worker_input_limit')
        try:
            request = json.loads(line)
            with contextlib.redirect_stdout(sys.stderr):
                if request['operation'] == 'cluster':
                    from app.rag.raptor import RaptorPolicy, soft_clusters
                    policy = RaptorPolicy.model_validate(request['policy'])
                    vectors = request['vectors']
                    if (len(vectors) > policy.max_nodes or any(len(row) > 8192 for row in vectors)):
                        raise ValueError('raptor_worker_input_limit')
                    response = {'ok': True, 'result': soft_clusters(vectors, policy)}
                elif request['operation'] == 'embed':
                    texts = request['texts']
                    if (len(texts) > 2048 or any(not isinstance(text, str) or len(text) > 24000 for text in texts)):
                        raise ValueError('raptor_worker_input_limit')
                    if encoder is None:
                        from app.rag.embedder import Embedder
                        encoder = Embedder(model_name=request['model_name'], local_files_only=True)
                        encoder.revision = request.get('revision')
                    elif encoder.model_name != request['model_name'] or encoder.revision != request.get('revision'):
                        raise ValueError('raptor_embedding_model_changed')
                    response = {'ok': True, 'result': asyncio.run(encoder.embed_batch(texts)),
                        'profile': encoder.last_profile, 'coverage': encoder.last_batch_coverage}
                else:
                    raise ValueError('raptor_worker_operation_not_allowed')
        except Exception as error:
            reason = str(error) if isinstance(error, ValueError) and str(error).startswith('raptor_') else 'raptor_model_or_dependency_unavailable'
            response = {'ok': False, 'error': reason, 'error_type': type(error).__name__}
        sys.stdout.write(json.dumps(response, ensure_ascii=False, allow_nan=False)+'\n')
        sys.stdout.flush()


if __name__ == '__main__':
    _serve()
