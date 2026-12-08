"""Shutdown drains runners through the pause door instead of a bare cancel (#1673)."""

from __future__ import annotations

import asyncio
import contextlib
import logging

import pytest
import yaml

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_recovery, job_runner
from crawlutron.service.job_lifecycle import (
    SHUTDOWN_GRACE_SECONDS,
    tracked_task,
)
from crawlutron.storage.job_store import DEFAULT_JOB_CLAIM_SECONDS, CrawlJobState, JobStatus, JobStore
from tests._app_factory import wired_app
from tests._clocks import HANG_GUARD_SECONDS, await_until
from tests._job_drivers import _seed_job
from tests._job_harnesses import _execution_payload, _wait_status, _wait_until, make_job_store
from tests._log_sink import ESCAPED_FIELD, HOSTILE_FIELD
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}
SETTINGS = CrawlerSettings.from_mapping({})


async def test_a_registered_runner_observes_shutdown_before_teardown_cancels_it(monkeypatch, tmp_path):
    """Teardown sets the event first, so a runner reaches its pause point, not a cancel.

    Mutation: set the event only after the runner step (the old order) -> the
    runner is cancelled before it observes the event and this test reds.
    """
    from crawlutron.service import job_lifecycle

    app = wired_app(monkeypatch, tmp_path)
    observed: list[str] = []

    async def _runner() -> None:
        await app.state.shutdown_event.wait()
        observed.append("observed")

    async with app.router.lifespan_context(app):
        job_lifecycle.start_tracked_task("ordering-probe", _runner)

    assert observed == ["observed"]


async def test_a_startup_failure_after_job_recovery_still_signals_and_drains(monkeypatch, tmp_path):
    """A failed startup unwinds with the event set AND the runner drain registered.

    Mutation: register the drain after start_sweeps -> a raise there leaves the
    recovered runners signalled but never awaited, and this test reds.
    """
    from crawlutron.service import job_runner as job_runner_mod
    from crawlutron_rest import main as main_mod

    app = wired_app(monkeypatch, tmp_path)
    drained: list[bool] = []
    real_shutdown = job_runner_mod.shutdown_job_runner

    async def _recording_shutdown(*args, **kwargs):
        drained.append(app.state.shutdown_event.is_set())
        await real_shutdown(*args, **kwargs)

    monkeypatch.setattr(job_runner_mod, "shutdown_job_runner", _recording_shutdown)

    async def _explode(*args, **kwargs):
        raise RuntimeError("sweeps failed")

    monkeypatch.setattr(main_mod, "start_sweeps", _explode)
    with pytest.raises(RuntimeError, match="sweeps failed"):
        async with app.router.lifespan_context(app):
            pass

    assert app.state.shutdown_event.is_set()
    assert drained == [True], "the runner drain never ran, or ran before the event was set"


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
    grace_seconds: float = SHUTDOWN_GRACE_SECONDS,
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
    drain = asyncio.create_task(job_runner.shutdown_job_runner(grace_seconds=grace_seconds))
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

    Mutation: drop the failure naming -> the exception is never retrieved and the
    caplog assertion reds.
    """
    from crawlutron.service import job_lifecycle

    async def _boom() -> None:
        raise RuntimeError("boom")

    task = job_lifecycle.start_tracked_task(HOSTILE_FIELD, _boom)
    with caplog.at_level(logging.WARNING):
        await job_runner.shutdown_job_runner()
    record = next(r for r in caplog.records if r.getMessage() == "job_runner_shutdown_task_error")
    assert record.__dict__["job_id"] == ESCAPED_FIELD
    assert task.done()


async def test_a_mid_batch_runner_pauses_its_row_before_the_drain_cancels_it(tmp_path):
    """The runner observes the event and persists PAUSED; it is not cancelled.

    Mutation: cancel before the grace wait -> the row stays RUNNING and this reds.
    """
    store = make_job_store(tmp_path)
    try:
        _claimed, after, task = await _drain_mid_batch(store, None)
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

        assert (
            await job_recovery.recover_and_start_pending_jobs(store, SETTINGS, asyncio.Event(), _start) == 1
        )
        assert started == [claimed.job_id]
    finally:
        job_runner.reset_execute_crawl()
        store.close()


async def test_a_runner_that_suppresses_cancellation_is_named_and_abandoned(caplog):
    """A task ignoring its cancel is named at the settle bound, never waited forever.

    Mutation: await the cancelled task unbounded -> the hang guard reds the test
    instead of the 120s global timeout.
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

    task = job_lifecycle.start_tracked_task(HOSTILE_FIELD, _stubborn)
    await started.wait()
    try:
        with caplog.at_level(logging.WARNING):
            await asyncio.wait_for(
                job_runner.shutdown_job_runner(grace_seconds=0, settle_seconds=0),
                timeout=HANG_GUARD_SECONDS,
            )
        record = next(r for r in caplog.records if r.getMessage() == "job_runner_shutdown_task_abandoned")
        assert record.__dict__["job_id"] == ESCAPED_FIELD
    finally:
        release.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_runner_registered_while_draining_is_taken_by_the_next_pass():
    """Every chained late registration is drained, not erased by the registry clear.

    Mutation: clear the registry after one pass -> the chain's tail keeps running
    and this test reds because the drain never finished it.
    """
    from crawlutron.service import job_lifecycle

    spawner_started = asyncio.Event()
    registered: list[asyncio.Task[None]] = []

    async def _chained(level: int) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if level < 3:
                registered.append(
                    job_lifecycle.start_tracked_task(f"late-{level}", lambda: _chained(level + 1))
                )
            raise

    async def _spawner() -> None:
        spawner_started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            registered.append(job_lifecycle.start_tracked_task("late-0", lambda: _chained(1)))

    job_lifecycle.start_tracked_task("spawner-runner", _spawner)
    await spawner_started.wait()
    try:
        await job_runner.shutdown_job_runner(grace_seconds=0)
        assert len(registered) == 3, "the chain never registered all its runners"
        assert all(task.done() and task.cancelled() for task in registered)
    finally:
        while registered:
            batch = list(registered)
            registered.clear()
            for task in batch:
                task.cancel()
            for task in batch:
                with contextlib.suppress(asyncio.CancelledError):
                    await task


async def _drive_backlog(
    store: JobStore,
    monkeypatch,
    shutdown: asyncio.Event,
    *,
    sets_event_on_start: bool = False,
) -> tuple[int, list[str]]:
    """Run one recovery pass over a widened page; return (started count, started ids).

    The start limit normally caps the scan, so a backlog cannot form; the
    drainer's own precondition is a page wider than the slots.
    """
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1"})
    started: list[str] = []
    real_list = store.alist_jobs

    async def _wider_page(statuses=(), *, limit=None, offset=0):
        return await real_list(statuses, limit=None, offset=offset)

    def _recording_runner(job_id, job_store, settings, shutdown_event):
        started.append(job_id)
        if sets_event_on_start:
            shutdown_event.set()
        return asyncio.create_task(asyncio.sleep(0))

    monkeypatch.setattr(store, "alist_jobs", _wider_page)
    _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    count = await job_recovery.recover_and_start_pending_jobs(store, settings, shutdown, _recording_runner)
    await await_until(
        lambda: tracked_task("_recovery_backlog_drain") is None,
        "the backlog drainer to finish",
    )
    return count, started


async def test_a_runner_registered_in_the_grace_is_cancelled_when_no_budget_remains():
    """A late runner with a spent settle budget is cancelled and named, never left.

    Mutation: drop the final cancel/name pass -> its cancellation is never requested.
    """
    from crawlutron.service import job_lifecycle

    registered: list[asyncio.Task[None]] = []

    async def _late() -> None:
        await asyncio.Event().wait()

    async def _spawner() -> None:
        registered.append(job_lifecycle.start_tracked_task("late-runner", _late))

    job_lifecycle.start_tracked_task("spawner-runner", _spawner)
    try:
        await job_runner.shutdown_job_runner(grace_seconds=HANG_GUARD_SECONDS, settle_seconds=0)
        assert registered, "the spawner never registered the late runner"
        # Requested by the drain's final pass; this test has not cancelled it yet.
        assert registered[0].cancelling() > 0
    finally:
        for task in registered:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_a_shutdown_recovery_pass_starts_no_runners(tmp_path, monkeypatch):
    """A shutdown recovery pass starts nothing and leaves the rows PENDING.

    Mutation: drop _start_pending's shutdown refusal -> it starts one runner and
    this reds (main's pass-record test reds on the stopped marker instead).
    """
    store = make_job_store(tmp_path)
    shutdown = asyncio.Event()
    shutdown.set()
    try:
        count, started = await _drive_backlog(store, monkeypatch, shutdown)
        assert count == 0 and started == [], "a recovery pass started runners after shutdown"
    finally:
        await job_runner.shutdown_job_runner()
        store.close()


async def test_a_backlog_drainer_starts_the_queued_row_when_running(tmp_path, monkeypatch):
    """The control: with no shutdown the drainer really starts the queued row.

    Mutation: an unconditional return would pass the shutdown test above; this
    one reds it.
    """
    store = make_job_store(tmp_path)
    try:
        count, started = await _drive_backlog(store, monkeypatch, asyncio.Event())
        assert count == 1 and len(started) == 2
    finally:
        await job_runner.shutdown_job_runner()
        store.close()


async def test_a_drainer_spawned_before_shutdown_starts_nothing_after_it(tmp_path, monkeypatch):
    """A shutdown landing inside the start loop leaves the queued row unstarted.

    Mutation: dropping both shutdown checks starts the queued row and reds this.
    """
    store = make_job_store(tmp_path)
    try:
        _count, started = await _drive_backlog(store, monkeypatch, asyncio.Event(), sets_event_on_start=True)
        assert len(started) == 1
    finally:
        await job_runner.shutdown_job_runner()
        store.close()


async def test_a_backlog_drainer_stops_when_shutdown_lands_during_its_wait(tmp_path, monkeypatch):
    """A shutdown that lands while the drainer waits on a slot starts nothing new.

    The held runner sets the event as it finishes. Mutation: keep only the top
    check -> the queued row is started and this reds.
    """
    store = make_job_store(tmp_path)
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_GLOBAL_CONCURRENCY": "1"})
    shutdown = asyncio.Event()
    release = asyncio.Event()
    started: list[str] = []
    real_list = store.alist_jobs

    async def _wider_page(statuses=(), *, limit=None, offset=0):
        return await real_list(statuses, limit=None, offset=offset)

    def _held_runner(job_id, job_store, settings, shutdown_event):
        started.append(job_id)

        async def _finish() -> None:
            await release.wait()
            shutdown_event.set()

        return asyncio.create_task(_finish())

    monkeypatch.setattr(store, "alist_jobs", _wider_page)
    _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    try:
        pass_task = asyncio.create_task(
            job_recovery.recover_and_start_pending_jobs(store, settings, shutdown, _held_runner)
        )
        await await_until(lambda: tracked_task("_recovery_backlog_drain") is not None, "the drainer to start")
        await asyncio.sleep(0)  # _track_then_run yields once before the factory
        await asyncio.sleep(0)  # the factory then reaches its slot wait
        shutdown.set()
        release.set()
        await pass_task
        await await_until(lambda: tracked_task("_recovery_backlog_drain") is None, "the drainer to finish")
        assert len(started) == 1, "the drainer started a queued row after shutdown landed"
    finally:
        release.set()
        await job_runner.shutdown_job_runner()
        store.close()


async def test_a_rewind_still_runs_when_shutdown_is_set(tmp_path):
    """The guard sits AFTER the rewind: an expired orphan is reclaimed, nothing started.

    Mutation: move the guard before the rewind -> the row stays RUNNING and this reds.
    """
    from crawlutron.storage.safe_db import allow_on_loop

    store = make_job_store(tmp_path)
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT], running=True)
    with allow_on_loop():
        assert store.claim_running(job.job_id, "dead-worker", now=100.0, claim_seconds=300.0)
    shutdown = asyncio.Event()
    shutdown.set()
    started: list[str] = []

    def _start(job_id, *args, **kwargs):
        started.append(job_id)
        return asyncio.create_task(asyncio.sleep(0))

    try:
        count = await job_recovery.recover_and_start_pending_jobs(store, SETTINGS, shutdown, _start)
        row = await store.aload(job.job_id)
        assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None
        assert count == 0 and started == []
    finally:
        store.close()


def _duration_seconds(spec: str) -> float:
    """Docker's single-unit duration spelling (``90s``, ``2m``) as seconds."""
    return float(spec[:-1]) * {"s": 1.0, "m": 60.0, "h": 3600.0}[spec[-1]]


def test_the_container_stop_grace_covers_the_derived_shutdown_budget():
    """The compose stop grace is at least the derived worst-case teardown.

    Mutation: lower stop_grace_period below the budget -> this test reds.
    """
    from crawlutron_rest.sweep_lifecycle import shutdown_budget_seconds

    compose = yaml.safe_load(read_file_text(REPO_ROOT / "docker-compose.yml"))
    declared = compose["services"]["crawlutron"]["stop_grace_period"]
    assert _duration_seconds(declared) >= shutdown_budget_seconds()
