"""A fast restart leaves a PENDING row that something claims (#1673).

Boot recovery runs once. When the sweep rewinds a wedged RUNNING row afterwards,
nothing claimed PENDING, so the row waited for a human. One tick, one door.
"""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from crawlutron.service import job_recovery, job_runner, retention_sweep
from crawlutron.service.job_lifecycle import shutdown_job_runner, start_tracked_task
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.result_store import CrawlResultStore
from crawlutron.storage.safe_db import allow_on_loop
from tests._clocks import Clock, advance_clock, arrange_clock
from tests._job_drivers import _seed_job
from tests._job_harnesses import ScriptedExecute, _wait_status, make_job_store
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


def _one_pass_then_stop(loop, stop):
    """A retention pass that ends the sweep loop once its own work is done."""

    def one_pass(job_store, result_store, *, grace_seconds, terminal_retention_seconds, now):
        loop.call_soon_threadsafe(stop.set)
        return 0

    return one_pass


async def _sweep_one_tick(monkeypatch, store, result_store, *, clock: Clock):
    """Run exactly one tick of the real sweep over ``store``."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    monkeypatch.setattr(retention_sweep, "retention_maintenance_once", _one_pass_then_stop(loop, stop))
    await asyncio.wait_for(
        retention_sweep.sweep_retention_forever(
            store,
            result_store,
            stop,
            settings=CrawlerSettings.from_mapping({}),
            start_runner=job_runner.start_job,
            interval_seconds=0.0,
            clock=clock,
        ),
        timeout=30,
    )


def _install_hanging_engine():
    """The tick's runner must not finish: a hang keeps the row RUNNING."""
    hang = asyncio.Event()
    engine = ScriptedExecute(results=[engine_result(ROOT, "rendered")], hang=hang)
    job_runner.install_execute_crawl(engine)
    return engine


class TestFastRestartLeavesNoPENDINGOrphan:
    async def test_a_pending_row_left_by_a_finished_boot_is_claimed_by_the_tick(self, tmp_path, monkeypatch):
        """The #1673 dead state: boot already ran, a PENDING resumable row waits."""
        _state, clock = arrange_clock(NOW)
        store, result_store = _stores(tmp_path, clock)
        job = _wedged(store)
        _install_hanging_engine()
        try:
            await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert job_runner.is_running(job.job_id), (
                "the tick left the PENDING row with no runner: boot already ran, so only a "
                "manual resume could ever pick it up again"
            )
            await _wait_status(store, job.job_id, {"running"})
            claim = await store.arunning_claim(job.job_id)
            assert claim is not None and claim[0] not in (None, DEAD)
        finally:
            await job_runner.shutdown_job_runner()
            store.close()
            result_store.close()

    async def test_a_rewound_row_is_claimed_before_the_tick_returns(self, tmp_path, monkeypatch):
        """A stale RUNNING row is rewound and claimed in one pass, not left PENDING."""
        _state, clock = arrange_clock(NOW)
        store, result_store = _stores(tmp_path, clock)
        job = _wedged(store, claimed_at=clock() - 3600.0)
        _install_hanging_engine()
        try:
            await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert job_runner.is_running(job.job_id), "the tick rewound the row and never claimed it"
            await _wait_status(store, job.job_id, {"running"})
            claim = await store.arunning_claim(job.job_id)
            assert claim is not None and claim[0] not in (None, DEAD)
        finally:
            await job_runner.shutdown_job_runner()
            store.close()
            result_store.close()

    async def test_a_live_worker_claiming_fresh_is_never_stolen(self, tmp_path, monkeypatch):
        """A claim inside its window belongs to a possible live worker: hands off."""
        _state, clock = arrange_clock(NOW)
        store, result_store = _stores(tmp_path, clock)
        job = _wedged(store, claimed_at=clock() - 1.0, token=LIVE)
        _install_hanging_engine()
        try:
            await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert not job_runner.is_running(job.job_id), "a fresh foreign claim was stolen"
            row = await store.aload(job.job_id)
            assert row is not None and row.claimed_by == LIVE and row.status is JobStatus.RUNNING
        finally:
            await job_runner.shutdown_job_runner()
            store.close()
            result_store.close()

    async def test_a_restart_inside_the_window_resumes_once_the_window_passes(self, tmp_path, monkeypatch):
        """No manual resume: the first tick after the lease expires claims it."""
        state, clock = arrange_clock(NOW)
        store, result_store = _stores(tmp_path, clock)
        job = _wedged(store, claimed_at=clock() - 1.0)
        _install_hanging_engine()
        try:
            await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert not job_runner.is_running(job.job_id), "the fresh claim must survive the first tick"
            advance_clock(state, CLAIM_SECONDS + 1.0)
            await _sweep_one_tick(monkeypatch, store, result_store, clock=clock)
            assert job_runner.is_running(job.job_id), (
                "the lease expired and no tick claimed the row: it needed a manual resume"
            )
        finally:
            await job_runner.shutdown_job_runner()
            store.close()
            result_store.close()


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
            await shutdown_job_runner()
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
