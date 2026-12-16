"""A fast restart leaves a PENDING row that something claims (#1673).

Boot recovery runs once. When the sweep rewinds a wedged RUNNING row afterwards,
nothing claimed PENDING, so the row waited for a human. One tick, one door.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_recovery, job_runner, retention_sweep
from crawlutron.service.job_lifecycle import start_tracked_task, tracked_task
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.storage.safe_db import allow_on_loop
from tests._clocks import Clock, advance_clock, arrange_clock
from tests._job_drivers import _seed_job
from tests._job_harnesses import (
    STORE_HANG_GUARD_SECONDS,
    ScriptedExecute,
    _next_store_edge,
    _wait_status,
    arm_claim_then_shutdown,
    make_job_store,
)
from tests._result_builders import engine_result
from tests._retention_sweep_support import NOW

ROOT = "http://example.test/root"
POLICY: dict[str, JsonValue] = {"limits": {"max_depth": 0, "max_pages": 0, "respect_robots": False}}
DEAD = "runner-process-that-restarted"
LIVE = "worker-foreign-and-alive"
CLAIM_SECONDS = 300.0


def _stores(tmp_path, clock: Clock):
    """A bussed job store plus the result store the sweep signature needs."""
    store = make_job_store(tmp_path)
    return store, CrawlResultStore(store.db_path, ttl_seconds=3600.0, clock=clock)


def _wedged(store, *, claimed_at: float | None = None, token: str = DEAD):
    """A resumable row, claimed for ``token`` when ``claimed_at`` names an instant."""
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT], running=claimed_at is not None)
    if claimed_at is not None:
        with allow_on_loop():
            assert store.claim_running(job.job_id, token, now=claimed_at, claim_seconds=CLAIM_SECONDS)
    return job


@asynccontextmanager
async def _sweep_scope(tmp_path):
    """A fake-clock store pair with the hanging runner always shut down on exit."""
    state, clock = arrange_clock(NOW)
    store, result_store = _stores(tmp_path, clock)
    try:
        yield state, clock, store, result_store
    finally:
        await job_runner.shutdown_job_runner()
        store.close()
        result_store.close()


def _assert_pending_unclaimed(row) -> None:
    assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None


@asynccontextmanager
async def _claimed_scope(tmp_path, *, seconds: float, token: str = DEAD):
    async with _sweep_scope(tmp_path) as (state, clock, store, result_store):
        job = _wedged(store, claimed_at=clock() - seconds, token=token)
        yield state, clock, store, result_store, job


async def _started_tick(monkeypatch, store, result_store, clock, job, message: str) -> None:
    entered = asyncio.Event()
    _install_hanging_engine(entered)
    started = await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
    assert started, message
    await _await_runner_parked(store, job.job_id, entered)


def _quiet_pass():
    """A retention pass whose work is done by the tick's recovery, not the sweep."""

    def one_pass(job_store, result_store, *, grace_seconds, terminal_retention_seconds, now):
        return 0

    return one_pass


async def _sweep_one_tick(
    monkeypatch, store, result_store, *, clock: Clock, stop_in_pass: bool = False
) -> list[asyncio.Task[object]]:
    """Run exactly one tick of the real sweep; return the runners it started.

    The runner gets its own shutdown event; ``stop_in_pass`` restores the coupled
    shape, where the maintenance pass sets the stop before recovery runs.
    """
    stop = asyncio.Event()
    runner_stop = asyncio.Event()
    started: list[asyncio.Task[object]] = []

    def start_runner(job_id, job_store, settings, _shutdown_event):
        started.append(job_runner.start_job(job_id, job_store, settings, runner_stop))
        return started[-1]

    if stop_in_pass:
        loop = asyncio.get_running_loop()

        def coupled_pass(job_store, result_store, *, grace_seconds, terminal_retention_seconds, now):
            loop.call_soon_threadsafe(stop.set)
            return 0

        monkeypatch.setattr(retention_sweep, "retention_maintenance_once", coupled_pass)
    else:
        real_recover = retention_sweep.recover_and_start_pending_jobs

        async def recover_then_stop(*args, **kwargs):
            try:
                return await real_recover(*args, **kwargs)
            finally:
                stop.set()

        monkeypatch.setattr(retention_sweep, "retention_maintenance_once", _quiet_pass())
        monkeypatch.setattr(retention_sweep, "recover_and_start_pending_jobs", recover_then_stop)
    await asyncio.wait_for(
        retention_sweep.sweep_retention_forever(
            store,
            result_store,
            stop,
            settings=CrawlerSettings.from_mapping({}),
            start_runner=start_runner,
            interval_seconds=0.0,
            clock=clock,
        ),
        timeout=30,
    )
    return started


def _install_hanging_engine(entered: asyncio.Event | None = None):
    """The tick's runner must not finish: a hang keeps the row RUNNING."""
    hang = asyncio.Event()
    engine = ScriptedExecute(results=[engine_result(ROOT, "rendered")], hang=hang)

    async def _execute(payload, *, settings, shutdown_event):
        if entered is not None:
            entered.set()
        return await engine(payload, settings=settings, shutdown_event=shutdown_event)

    job_runner.install_execute_crawl(_execute)
    return engine


async def _await_runner_parked(
    store, job_id: str, entered: asyncio.Event, *, guard: float = STORE_HANG_GUARD_SECONDS
) -> None:
    """Wait until the started runner is parked in the engine, then pin its claim.

    A timeout on a PAUSED row with no claim is stranded; any other is a row nothing
    ever claimed. The claim is read from the witnessed store state, never mid-write.
    """
    try:
        await asyncio.wait_for(entered.wait(), guard)
    except TimeoutError:
        claim = await store.arunning_claim(job_id)
        status = (claim[2] if claim is not None else None) or "missing"
        if claim is None:
            raise AssertionError(f"job {job_id} was never claimed: no row") from None
        if claim[0] is None and status == JobStatus.PENDING.value:
            raise AssertionError(f"job {job_id} was never claimed: {status} with no claim") from None
        if claim[0] is None:
            raise AssertionError(f"job {job_id} is stranded: the claim was cleared in {status}") from None
        raise AssertionError(
            f"job {job_id} is claimed but its runner never parked: {claim} in {status}"
        ) from None
    bus = getattr(store, "status_bus", None)
    listener = bus.subscribe(job_id) if bus is not None else None
    try:
        claim = await store.arunning_claim(job_id)
        # A claim write still in flight is not a verdict: wait for the next store
        # edge instead of reading the row between its engine entry and its claim.
        while claim is not None and claim[0] is None and claim[2] == JobStatus.PENDING.value:
            assert listener is not None, "this job store has no status bus: build it with make_job_store()"
            await _next_store_edge(store, job_id, listener)
            claim = await store.arunning_claim(job_id)
    finally:
        if listener is not None:
            listener.close()
    assert claim is not None, f"job {job_id} reached the engine with no row"
    assert claim[0] not in (None, DEAD), f"job {job_id} carries no live runner claim: {claim}"
    assert claim[1] is not None, f"job {job_id} owns the row without a claim instant: {claim}"
    assert claim[2] == JobStatus.RUNNING.value, f"job {job_id} is not RUNNING under its claim: {claim}"


class TestFastRestartLeavesNoPENDINGOrphan:
    async def test_a_pending_row_left_by_a_finished_boot_is_claimed_by_the_tick(self, tmp_path, monkeypatch):
        """The #1673 dead state: boot already ran, a PENDING resumable row waits."""
        async with _sweep_scope(tmp_path) as (_state, clock, store, result_store):
            job = _wedged(store)
            await _started_tick(
                monkeypatch,
                store,
                result_store,
                clock,
                job,
                "the tick left the PENDING row with no runner: boot already ran, so only a "
                "manual resume could ever pick it up again",
            )

    async def test_a_stop_set_during_the_pass_starts_no_runner_and_leaves_the_row_pending(
        self, tmp_path, monkeypatch
    ):
        """Kills the mutant that drops the spawn guard: the stop is not a start order."""
        async with _sweep_scope(tmp_path) as (_state, clock, store, result_store):
            job = _wedged(store)
            _install_hanging_engine()
            started = await _sweep_one_tick(monkeypatch, store, result_store, clock=clock, stop_in_pass=True)
            assert started == [], "a runner was started after the sweep stopped"
            _assert_pending_unclaimed(await store.aload(job.job_id))

    async def test_a_rewound_row_is_claimed_before_the_tick_returns(self, tmp_path, monkeypatch):
        """A stale RUNNING row is rewound and claimed in one pass, not left PENDING."""
        async with _claimed_scope(tmp_path, seconds=3600.0) as (_state, clock, store, result_store, job):
            await _started_tick(
                monkeypatch,
                store,
                result_store,
                clock,
                job,
                "the tick rewound the row and never claimed it",
            )

    async def test_a_live_worker_claiming_fresh_is_never_stolen(self, tmp_path, monkeypatch):
        """A claim inside its window belongs to a possible live worker: hands off."""
        async with _claimed_scope(tmp_path, seconds=1.0, token=LIVE) as (
            _state,
            clock,
            store,
            result_store,
            job,
        ):
            _install_hanging_engine()
            started = await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert not started, "a fresh foreign claim was stolen"
            row = await store.aload(job.job_id)
            assert row is not None and row.claimed_by == LIVE and row.status is JobStatus.RUNNING

    async def test_a_restart_inside_the_window_resumes_once_the_window_passes(self, tmp_path, monkeypatch):
        """No manual resume: the first tick after the lease expires claims it."""
        async with _claimed_scope(tmp_path, seconds=1.0) as (state, clock, store, result_store, job):
            _install_hanging_engine()
            started = await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert not started, "the fresh claim must survive the first tick"
            advance_clock(state, CLAIM_SECONDS + 1.0)
            entered = asyncio.Event()
            _install_hanging_engine(entered)
            started = await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert started, "the lease expired and no tick claimed the row: it needed a manual resume"
            await _await_runner_parked(store, job.job_id, entered)


class TestRecoveryPassContract:
    async def test_two_passes_in_quick_succession_run_one_batch(self, tmp_path):
        """Both passes see the PENDING row; exactly one runner claims and crawls it."""
        store = make_job_store(tmp_path)
        hang = asyncio.Event()
        engine = ScriptedExecute(results=[engine_result(ROOT, "rendered")], hang=hang)
        job_runner.install_execute_crawl(engine)
        passes: list[str] = []

        def _counting_runner(job_id, job_store, settings, shutdown_event):
            passes.append(job_id)
            return job_runner.start_job(job_id, job_store, settings, shutdown_event)

        job = _wedged(store)
        settings = CrawlerSettings.from_mapping({})
        try:
            await asyncio.gather(
                job_recovery.recover_and_start_pending_jobs(
                    store, settings, asyncio.Event(), _counting_runner
                ),
                job_recovery.recover_and_start_pending_jobs(
                    store, settings, asyncio.Event(), _counting_runner
                ),
            )
            assert job.job_id in passes, f"neither pass scanned the row, saw {passes}"
            await _wait_status(store, job.job_id, {"running"})
            claim = await store.arunning_claim(job.job_id)
            assert claim is not None and claim[0], "the row must carry one runner's claim"
            hang.set()
            await _wait_status(store, job.job_id, {"completed"})
            assert engine.attempts.get(ROOT, 0) == 1, "two passes ran the batch twice"
        finally:
            hang.set()
            await job_runner.shutdown_job_runner()
            store.close()

    async def test_a_queued_row_is_not_counted_as_started(self, tmp_path, monkeypatch):
        """The count is runners spawned; a backlog row is visible, not started."""
        store = make_job_store(tmp_path)
        started: list[str] = []

        def _recording_runner(job_id, job_store, settings, shutdown_event):
            started.append(job_id)
            return start_tracked_task(job_id, lambda: asyncio.sleep(0))

        monkeypatch.setattr(job_recovery, "recovery_start_limit", lambda settings: 1)
        _wedged(store)
        _wedged(store)
        try:
            count = await job_recovery.recover_and_start_pending_jobs(
                store, CrawlerSettings.from_mapping({}), asyncio.Event(), _recording_runner
            )
            assert len(started) == 1
            assert count == 1, "a queued backlog row is not a started runner"
        finally:
            store.close()

    async def test_a_pass_after_shutdown_leaves_the_row_pending_for_the_next_boot(self, tmp_path, caplog):
        """A runner started after shutdown would strand the row in PAUSED with no claim."""
        store = make_job_store(tmp_path)
        job = _wedged(store)
        shutdown = asyncio.Event()
        shutdown.set()

        def _refusing_runner(job_id, job_store, settings, shutdown_event):
            raise AssertionError(f"started {job_id} after shutdown")

        try:
            with caplog.at_level("INFO", logger="crawlutron.service.job_recovery"):
                count = await job_recovery.recover_and_start_pending_jobs(
                    store, CrawlerSettings.from_mapping({}), shutdown, _refusing_runner
                )
            assert count == 0
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None
            pass_record = next(r for r in caplog.records if r.message == "recovery_pass")
            assert getattr(pass_record, "stopped", None) is True
            assert getattr(pass_record, "queued", "absent") is None, (
                "a stopped pass queued nothing; it must not report an empty backlog"
            )
            assert getattr(pass_record, "unresumable_left", "absent") is None, (
                "a stopped pass classified nothing; it must not report zero unresumable"
            )
        finally:
            store.close()

    async def test_a_saturated_scan_is_named_in_the_log(self, tmp_path, caplog):
        """Both scans are bounded, and a saturated bound is loud."""
        store = make_job_store(tmp_path)
        _wedged(store, claimed_at=NOW - 3600.0)
        try:
            with caplog.at_level("WARNING", logger="crawlutron.service.job_recovery"):
                rewound = await job_recovery.recover_orphaned_running_jobs(store, scan_limit=1, now=NOW)
            assert rewound == 1
            assert any("recovery_running_scan_saturated" in r.message for r in caplog.records), (
                "a scan capped at its bound must say so, not look like a complete pass"
            )
        finally:
            store.close()


class TestClaimWitnessDiagnostics:
    @pytest.mark.parametrize(
        ("status", "claimed", "message"),
        [
            (JobStatus.PAUSED, False, "stranded"),
            (JobStatus.PENDING, False, "never claimed"),
            (JobStatus.PAUSED, True, "never parked"),
        ],
    )
    async def test_the_witness_classifies_each_claim_gap(self, tmp_path, status, claimed, message):
        """Kills the mutant that folds every claim gap into one message."""
        store = make_job_store(tmp_path)
        job = _wedged(store, claimed_at=NOW if claimed else None, token="witness-token")
        with allow_on_loop():
            expected = JobStatus.RUNNING if claimed else JobStatus.PENDING
            assert store.set_status(job.job_id, status, expected=expected)
        try:
            with pytest.raises(AssertionError, match=message):
                await _await_runner_parked(store, job.job_id, asyncio.Event(), guard=0.01)
        finally:
            store.close()

    async def test_the_witness_names_a_row_that_does_not_exist(self, tmp_path):
        """Kills the mutant that derives a status for a row it never found."""
        store = make_job_store(tmp_path)
        try:
            with pytest.raises(AssertionError, match="no row"):
                await _await_runner_parked(store, "no-such-job", asyncio.Event(), guard=0.01)
        finally:
            store.close()


class TestTheClaimSiteOwnsTheShutdownInvariant:
    async def test_a_runner_started_after_shutdown_does_not_claim_the_pending_row(
        self, tmp_path, monkeypatch
    ):
        """Kills the mutant that claims before reading the shutdown event."""
        store = make_job_store(tmp_path)
        job = _wedged(store)
        shutdown = asyncio.Event()
        shutdown.set()
        writes: list[object] = []
        real_status = store.aset_status

        async def _counted(*args, **kwargs):
            writes.append(args)
            return await real_status(*args, **kwargs)

        monkeypatch.setattr(store, "aset_status", _counted)
        try:
            await job_runner.start_job(job.job_id, store, CrawlerSettings.from_mapping({}), shutdown)
            assert writes == [], "the runner wrote the row after shutdown at entry"
            row = await store.aload(job.job_id)
            assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None
        finally:
            store.close()

    @pytest.mark.parametrize(("stopped", "expected"), [(True, 1), (False, 2)])
    async def test_a_backlog_drain_starts_rows_only_while_live(
        self, tmp_path, monkeypatch, stopped, expected
    ):
        """The drain starts queued rows while live, and none once shutdown is set."""
        store = make_job_store(tmp_path)
        first = _wedged(store)
        second = _wedged(store)
        gate = asyncio.Event()
        started: list[str] = []

        def _gated_runner(job_id, job_store, settings, shutdown_event):
            started.append(job_id)
            return start_tracked_task(job_id, gate.wait)

        real_list = store.alist_jobs

        async def _unbounded_list(*, statuses, limit):
            return await real_list(statuses=statuses, limit=None)

        monkeypatch.setattr(job_recovery, "recovery_start_limit", lambda settings: 1)
        monkeypatch.setattr(store, "alist_jobs", _unbounded_list)
        shutdown = asyncio.Event()
        try:
            await job_recovery.recover_and_start_pending_jobs(
                store, CrawlerSettings.from_mapping({}), shutdown, _gated_runner
            )
            assert len(started) == 1, "one row starts, the other queues"
            queued = second if started[0] == first.job_id else first
            drain = tracked_task("_recovery_backlog_drain")
            assert drain is not None, "the queued row must start a drain"
            if stopped:
                shutdown.set()
            gate.set()
            await drain
            assert len(started) == expected
            if stopped:
                row = await store.aload(queued.job_id)
                assert row is not None and row.status is JobStatus.PENDING and row.claimed_by is None
        finally:
            store.close()

    async def test_a_shutdown_between_the_check_and_the_claim_hands_the_row_back(self, tmp_path, monkeypatch):
        """Kills the mutant that claims without re-reading the shutdown event."""
        store = make_job_store(tmp_path)
        job = _wedged(store)
        shutdown = asyncio.Event()
        arm_claim_then_shutdown(monkeypatch, store, shutdown)
        try:
            await job_runner.start_job(job.job_id, store, CrawlerSettings.from_mapping({}), shutdown)
            row = await store.aload(job.job_id)
            assert row is not None, "the seeded row vanished"
            assert row.status is JobStatus.PENDING and row.claimed_by is None, (
                f"a shutdown landing between the check and the claim left {row.status.value} "
                f"claimed by {row.claimed_by} with no runner"
            )
        finally:
            store.close()
