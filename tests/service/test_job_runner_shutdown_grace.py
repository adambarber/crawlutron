"""Shutdown drains runners through the pause door instead of a bare cancel (#1673)."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_recovery, job_runner
from crawlutron.storage.job_store import DEFAULT_JOB_CLAIM_SECONDS, CrawlJobState, JobStatus, JobStore
from tests._clocks import await_until
from tests._job_drivers import _seed_job
from tests._job_harnesses import _execution_payload, _wait_status, _wait_until, make_job_store

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}
SETTINGS = CrawlerSettings.from_mapping({})


class _GateExecute:
    """The engine seam: blocks on ``gate`` (the shutdown event when omitted), then returns."""

    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self._gate = gate

    async def __call__(self, payload, *, settings, shutdown_event):
        await (self._gate or shutdown_event).wait()
        return _execution_payload([], 0)


async def _drain_mid_batch(
    store: JobStore,
    gate: asyncio.Event | None,
    *,
    grace_seconds: float,
    settle_seconds: float = 5.0,
) -> tuple[CrawlJobState, CrawlJobState | None, asyncio.Task[object]]:
    """Start a runner mid-batch, set the event, drain, return (claimed, after, task).

    The claim is asserted PRESENT first; the drain's own effect is awaited through
    the runner -- never a test-side timeout, which would cancel it and greenwash.
    """
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    shutdown = asyncio.Event()
    job_runner.install_execute_crawl(_GateExecute(gate))
    task = job_runner.start_job(job.job_id, store, SETTINGS, shutdown)
    await _wait_status(store, job.job_id, {"running"})
    await _wait_until(store, job.job_id, lambda row: bool(row.in_flight))
    claimed = await store.aload(job.job_id)
    assert claimed is not None and claimed.status is JobStatus.RUNNING and claimed.claimed_by is not None
    shutdown.set()
    drain = asyncio.create_task(
        job_runner.shutdown_job_runner(grace_seconds=grace_seconds, settle_seconds=settle_seconds)
    )
    try:
        await await_until(task.done, "the drain to finish the runner it owns")
    finally:
        if not drain.done():
            drain.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drain
    after = await store.aload(job.job_id)
    return claimed, after, task


async def test_a_failing_runner_is_named_and_does_not_block_the_drain(caplog):
    """A runner that dies during the grace is logged by id; the drain still clears.

    Mutation: drop the exception arm -> the failure escapes shutdown instead.
    """
    from crawlutron.service import job_lifecycle

    async def _boom() -> None:
        raise RuntimeError("boom")

    job_lifecycle.start_tracked_task("failing-runner", _boom)
    with caplog.at_level(logging.WARNING):
        await job_runner.shutdown_job_runner()
    assert "job_runner_shutdown_task_error" in caplog.text
    assert job_lifecycle.tracked_task("failing-runner") is None


async def test_a_mid_batch_runner_pauses_its_row_before_the_drain_cancels_it(tmp_path):
    """The runner observes the event and persists PAUSED; it is not cancelled.

    Mutation: cancel before the grace wait -> the row stays RUNNING and this reds.
    """
    store = make_job_store(tmp_path)
    try:
        _claimed, after, task = await _drain_mid_batch(store, None, grace_seconds=5.0)
        assert after is not None and after.status is JobStatus.PAUSED
        assert after.claimed_by is None and after.claimed_at is None
        assert task.done() and not task.cancelled()
    finally:
        job_runner.reset_execute_crawl()
        store.close()


async def test_a_straggler_is_cancelled_after_the_grace_leaving_its_live_claim(tmp_path):
    """A runner that ignores the event is cancelled, and its row keeps the same claim.

    Mutations: no cancel -> the drain never finishes the runner; a drain that
    clears the claim -> the claim equality reds.
    """
    store = make_job_store(tmp_path)
    never = asyncio.Event()
    try:
        claimed, after, task = await _drain_mid_batch(store, never, grace_seconds=0)
        assert task.cancelled()
        assert after is not None and after.status is JobStatus.RUNNING
        assert after.claimed_by == claimed.claimed_by
    finally:
        job_runner.reset_execute_crawl()
        store.close()


async def test_a_cancelled_claim_is_rewound_and_restarted_by_the_recovery_door(tmp_path):
    """A cancelled runner is resumable, never stranded: expiry rewinds, recovery starts.

    Mutation: clear the claim without rewinding the status -> the rewind CAS finds
    no RUNNING row, and the started list stays empty -> red.
    """
    store = make_job_store(tmp_path)
    never = asyncio.Event()
    try:
        claimed, after, _task = await _drain_mid_batch(store, never, grace_seconds=0)
        assert after is not None and after.status is JobStatus.RUNNING
        assert after.claimed_at is not None
        stale_at = after.claimed_at + DEFAULT_JOB_CLAIM_SECONDS + 1.0
        assert await job_recovery.recover_orphaned_running_jobs(store, now=stale_at) == 1
        pending = await store.aload(claimed.job_id)
        assert pending is not None and pending.status is JobStatus.PENDING
        assert pending.claimed_by is None

        started: list[str] = []

        def _start(job_id, *args, **kwargs):
            started.append(job_id)
            return asyncio.create_task(asyncio.sleep(0))

        shutdown = asyncio.Event()
        shutdown.set()
        assert await job_recovery.recover_and_start_pending_jobs(store, SETTINGS, shutdown, _start) == 1
        assert started == [claimed.job_id]
    finally:
        job_runner.reset_execute_crawl()
        store.close()


async def test_a_runner_that_suppresses_cancellation_is_named_and_abandoned(caplog):
    """A task ignoring its cancel is named at the settle bound, never waited forever.

    Mutation: await the cancelled task unbounded -> this test never returns, since
    the release event it waits on is only set after the drain.
    """
    from crawlutron.service import job_lifecycle

    started = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()

    task = job_lifecycle.start_tracked_task("stubborn-runner", _stubborn)
    await started.wait()
    try:
        with caplog.at_level(logging.WARNING):
            await job_runner.shutdown_job_runner(grace_seconds=0, settle_seconds=0)
        assert "job_runner_shutdown_task_abandoned" in caplog.text
        assert job_lifecycle.tracked_task("stubborn-runner") is None
    finally:
        release.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_runner_registered_during_the_drain_is_cancelled_too():
    """A task registered while draining is taken by the second pass, never erased.

    Mutation: clear the registry after one pass -> the late runner keeps running
    and this test reds because the drain never finished it.
    """
    from crawlutron.service import job_lifecycle

    spawner_started = asyncio.Event()
    registered: list[asyncio.Task[None]] = []

    async def _late() -> None:
        await asyncio.Event().wait()

    async def _spawner() -> None:
        spawner_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            registered.append(job_lifecycle.start_tracked_task("late-runner", _late))

    job_lifecycle.start_tracked_task("spawner-runner", _spawner)
    await spawner_started.wait()
    try:
        await job_runner.shutdown_job_runner(grace_seconds=0)
        assert registered, "the spawner never registered the late runner"
        assert registered[0].done() and registered[0].cancelled()
    finally:
        for task in registered:
            task.cancel()
        for task in registered:
            with contextlib.suppress(asyncio.CancelledError):
                await task
