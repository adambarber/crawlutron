"""Cancelling a job stops its runner and releases the lease (#1782).

The CAS owns the row; the task must be cancelled with it, and the claim must not
survive on a terminal row, or boot recovery skips a fresh claim nobody renews.
"""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_runner
from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from tests._clocks import HANG_GUARD_SECONDS, await_until, bounded_join
from tests._job_drivers import _seed_job
from tests._job_harnesses import ScriptedExecute, _wait_status

ROOT = "http://example.test/root"
GRACE = Grace(0.1)
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}


def _store(tmp_path) -> JobStore:
    from tests._job_harnesses import make_job_store

    return make_job_store(tmp_path)


def _start_hung(store: JobStore):
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    hang = asyncio.Event()
    scripted = ScriptedExecute(results=[], hang=hang)
    job_runner.install_execute_crawl(scripted)
    task = job_runner.start_job(job.job_id, store, CrawlerSettings.from_mapping({}), asyncio.Event())
    return job, hang, task, scripted


async def _row(store: JobStore, job_id: str):
    state = await store.aload(job_id)
    assert state is not None
    return state


async def test_cancel_stops_the_runner_so_no_batch_runs_after_the_row_says_cancelled(tmp_path):
    """The delete door cancelled the task; cancel left it crawling a whole batch.

    Mutations: drop the task cancel -> the awaited stop never arrives; let the batch
    finish instead of cancelling it -> the engine reports no cancelled batch.
    """
    store = _store(tmp_path)
    job, hang, task, scripted = _start_hung(store)
    try:
        await _wait_status(store, job.job_id, {"running"})
        await await_until(scripted.started.is_set, "the scripted crawl to start")
        await job_runner.cancel_job(job.job_id, store)
        cancelled = await _row(store, job.job_id)
        assert cancelled.status is JobStatus.CANCELLED
        assert cancelled.claimed_by is None, "a terminal row must not carry a live runner's claim"
        await await_until(task.done, "the cancelled runner to stop")
        assert task.cancelled(), "the stop must be a cancellation, not a finished batch"
        assert hang.is_set() is False, "the scripted crawl was never released, so it was cancelled"
        assert scripted.cancelled_batches == 1, "the batch in flight must be cancelled, not left to run"
        await bounded_join(hang, task)
        assert scripted.finished_batches == 0, "no batch may finish after the row says cancelled"
        assert scripted.attempts == {}, "no page of the cancelled batch may be executed"
    finally:
        await bounded_join(hang, task)
        store.close()


async def _never() -> None:
    await asyncio.Event().wait()


async def _stops_when_released(release: asyncio.Event) -> None:
    await release.wait()
    raise asyncio.CancelledError


async def _joining(entered: asyncio.Event, release: asyncio.Event, target: asyncio.Task[None]) -> None:
    entered.set()
    await bounded_join(release, target)


def _process(limit: int) -> TaskScope:
    """A lease-free scope with its own bounded named registry."""
    return TaskScope.process(
        registry=NamedRegistry("process:join", Count(limit), Duration(0.25)), grace=GRACE
    )


async def test_the_join_door_absorbs_a_task_that_stopped_by_cancellation() -> None:
    """Mutant: drop bounded_join's CancelledError arm -> this row errors instead of passing."""
    release = asyncio.Event()
    async with _process(1) as scope:
        stopping = await scope.spawn(lambda: _stops_when_released(release))
        await bounded_join(release, stopping.task)
        assert stopping.task.cancelled(), "the door must absorb the stop it was asked to join"


async def test_the_join_door_propagates_a_cancelled_joiner() -> None:
    """Mutant: return on every CancelledError -> the joiner finishes instead of being cancelled."""
    entered, release = asyncio.Event(), asyncio.Event()
    async with _process(2) as scope:
        parked = await scope.spawn(_never)
        joiner = await scope.spawn(lambda: _joining(entered, release, parked.task))
        await await_until(entered.is_set, "the joiner to start awaiting its target")
        await scope.stop(joiner, GRACE)
        assert joiner.task.cancelled(), "the join door swallowed its joiner's own cancellation"
        release.set()
        await asyncio.wait({parked.task}, timeout=HANG_GUARD_SECONDS)
