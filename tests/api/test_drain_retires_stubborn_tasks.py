"""The crawl_api drain retires the task, not just the job's status row."""

import asyncio
import contextlib
import gc
import io

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service import job_lifecycle
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import allow_on_loop
from tests._app_factory import service_app
from tests._clocks import HANG_GUARD_SECONDS, await_signalled

#: The cancellations the stubborn crawl swallows (the arrangement), stated once.
_STUBBORN_CANCELS = 2


def _stubborn_factory(started: asyncio.Event):
    """A crawl that parks on an Event and swallows two cancellations before exiting.

    The hold is an Event, never a duration: the drain's grace can only be outlived
    because the task refuses a cancellation, and the second cancellation ends it.
    """

    async def stubborn_crawl():
        started.set()
        hold = asyncio.Event()
        ignored = 0
        while ignored < _STUBBORN_CANCELS:
            try:
                await hold.wait()
            except asyncio.CancelledError:
                ignored += 1
        return None

    return stubborn_crawl


def _hanging_row(url: str) -> str:
    """Plant a RUNNING job row in the singleton store for the drain to find."""
    job_store = service_app().state.job_store
    with allow_on_loop():
        job = job_store.create(url, CrawlPolicy())
        job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
    return job.job_id


async def _plant_task(job_id: str) -> asyncio.Event:
    """Register the stuck crawl as the job's live runner task; return its start signal."""
    started = asyncio.Event()
    job_lifecycle.start_tracked_task(job_id, _stubborn_factory(started))
    await await_signalled(started, "the stubborn crawl to start running")
    return started


async def _drain_bounded() -> None:
    """Run the fixture's drain with a hang guard: a drain that never returns is a
    FAILURE naming what it left running, never a test that sits until the global timeout."""
    from tests._async_harnesses import _drain_running_crawls

    try:
        await asyncio.wait_for(_drain_running_crawls(guard=0.05), timeout=HANG_GUARD_SECONDS)
    except TimeoutError as exc:
        raise AssertionError(
            f"the drain never returned within {HANG_GUARD_SECONDS}s: it is not cancelling"
            " the stubborn crawl, so nothing can be awaited to completion"
        ) from exc


async def _retire(job_id: str, task: asyncio.Task[object]) -> None:
    """Retire the crawl through the lifecycle door, delivering the exact cancellations
    the arrangement swallows: the count ends it, never a wall-clock window."""
    for _ in range(_STUBBORN_CANCELS):
        if task.done():
            return
        job_lifecycle.cancel_job_task(job_id)
        await asyncio.sleep(0)
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


def _retire_on_loop(loop: asyncio.AbstractEventLoop, job_id: str, live: asyncio.Task[object] | None) -> None:
    """Teardown for the foreign-loop test: deliver the swallowed cancellations, then
    await under the hang guard so a red run releases its task."""
    if live is None:
        return
    for _ in range(_STUBBORN_CANCELS):
        if live.done():
            return
        job_lifecycle.cancel_job_task(job_id)
        loop.run_until_complete(asyncio.sleep(0))
    with contextlib.suppress(asyncio.CancelledError, Exception):
        loop.run_until_complete(asyncio.wait_for(live, timeout=HANG_GUARD_SECONDS))


async def test_drain_cancels_and_awaits_the_live_task():
    job_id = _hanging_row("https://drain-task.test/")
    await _plant_task(job_id)
    task = job_lifecycle.tracked_task(job_id)
    assert task is not None, "precondition: the stuck crawl is registered"
    try:
        await _drain_bounded()

        assert task.done(), "the drain changed the row but left the crawl task running"
        assert not job_lifecycle.is_running(job_id)
        job_store = service_app().state.job_store
        assert (await job_store.aload(job_id)).status is JobStatus.CANCELLED
    finally:
        if not task.done():
            job_lifecycle.cancel_job_task(job_id)
            await _retire(job_id, task)


def _refusing_door(monkeypatch) -> None:
    """Make every door stop refuse: the shape of a crawl that outlives the drain's budget."""
    from crawlutron_admit import task_scope

    def refuse(_self, _handle, _grace):
        raise task_scope.ScopeRefused(
            reason=task_scope.RefusalReason.RESOURCE_PRESSURE,
            limit=task_scope.Count(1),
            retry_after=task_scope.Duration(0.25),
        )

    monkeypatch.setattr(task_scope.TaskScope, "stop", refuse)


async def test_drain_retires_the_task_when_the_door_keeps_refusing(monkeypatch):
    job_id = _hanging_row("https://drain-refused.test/")
    await _plant_task(job_id)
    task = job_lifecycle.tracked_task(job_id)
    assert task is not None, "precondition: the stuck crawl is registered"
    _refusing_door(monkeypatch)
    try:
        await _drain_bounded()

        assert task.done(), "the drain changed the row but left the crawl task running"
        assert not job_lifecycle.is_running(job_id)
    finally:
        if not task.done():
            job_lifecycle.cancel_job_task(job_id)
            await _retire(job_id, task)


def test_loop_teardown_has_no_pending_task_after_drain():
    job_id = _hanging_row("https://drain-loop.test/")

    async def scenario():
        await _plant_task(job_id)
        await _drain_bounded()
        return job_lifecycle.tracked_task(job_id)

    loop = asyncio.new_event_loop()
    err = io.StringIO()
    live = None
    with contextlib.redirect_stderr(err):
        try:
            live = loop.run_until_complete(asyncio.wait_for(scenario(), timeout=3.0))
            left_pending = live is not None and not live.done()
        finally:
            _retire_on_loop(loop, job_id, live)
            loop.close()
            # Drop the last reference first: a pending task is then destroyed
            # and named inside this redirect, not whenever GC next runs.
            live = None
            gc.collect()
    assert "Task was destroyed but it is pending" not in err.getvalue()
    assert not left_pending, "the drain left the crawl task pending at loop teardown"
