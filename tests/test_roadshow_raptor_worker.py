"""Real computation and resource lifetime for this method's new worker."""
import asyncio
import time

import numpy as np
import pytest

from app.rag.raptor import RaptorPolicy
from app.rag.raptor_worker import RaptorWorker


def vectors():
    rng = np.random.default_rng(7)
    return np.vstack([rng.normal(0, .015, (24, 6)) + [1, 0, 0, 0, 0, 0],
                      rng.normal(0, .015, (24, 6)) + [0, 0, 0, 0, 1, 0]]).tolist()


@pytest.mark.asyncio
async def test_scoped_worker_returns_real_topic_partition_and_releases_resources():
    worker = RaptorWorker(deadline=time.monotonic()+120)
    async with worker:
        groups = await worker.cluster(vectors(), RaptorPolicy(reduction_dimensions=2, max_clusters=4))
        assert len(groups) > 1
        assert all(max(sum(i < 24 for i in group), sum(i >= 24 for i in group))/len(group) >= .85 for group in groups)
    assert worker.process is None or worker.process.returncode is not None


@pytest.mark.asyncio
async def test_cancelling_a_real_computation_reaps_the_owned_process():
    worker = RaptorWorker(deadline=time.monotonic()+120)
    async with worker:
        operation = asyncio.create_task(worker.cluster(vectors(), RaptorPolicy(reduction_dimensions=2)))
        await asyncio.wait_for(worker.dispatched.wait(), timeout=15)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError): await operation
        assert worker.process.returncode is not None


@pytest.mark.asyncio
async def test_original_deadline_stops_computation_and_does_not_leave_a_worker():
    worker = RaptorWorker(deadline=time.monotonic()+.5)
    async with worker:
        with pytest.raises(TimeoutError):
            await worker.cluster(vectors(), RaptorPolicy(reduction_dimensions=2))
        assert worker.process is None or worker.process.returncode is not None
