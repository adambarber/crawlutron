"""Both runners renew through one keeper, so a long batch and a busy store are safe (#2218).

The claim bound exists so a dead runner's row becomes claimable, never so live work is
reaped; and one failed heartbeat must never fail a crawl that is still succeeding.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Generator

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.service import async_crawl_runner, job_runner
from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron.storage.safe_db import StorageBusy, allow_on_loop
from tests._clocks import await_until
from tests._job_drivers import _seed_job, job_limits
from tests._job_harnesses import ScriptedExecute
from tests._job_store_doubles import make_job_store
from tests._result_builders import engine_result

JOB_ID = "job-lease-wiring"
ROOT = "http://lease-wiring.test/root"
POLICY = job_limits(max_depth=0, max_pages=1, respect_robots=False)
BUSY_CALLS = 2
#: A lease short enough to renew on a real cadence inside a test's hang guard.
LEASE_SECONDS = 0.3


class _RenewalLedger(JobStore):
    """A real store that counts renewals landing while a batch is in flight.

    ``busy_before`` fails that many before it starts: the loop's own liveness renewal.
    """

    def __init__(self, store: JobStore, *, busy_calls: int = 0, busy_before: int = 0) -> None:
        self._real = store
        self._busy = busy_calls
        self._busy_before = busy_before
        self.entered = asyncio.Event()
        self.in_flight_attempts = 0
        self.in_flight_renewals = 0

    def close(self) -> None:
        """Own nothing: the real store's life belongs to the test that built it."""
        self._real.close()

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)

    async def arenew_job_claim(self, job_id: str, token: str, *, now: float) -> bool:
        if self.entered.is_set():
            self.in_flight_attempts += 1
        if self.entered.is_set() and self._busy > 0:
            self._busy -= 1
            raise StorageBusy("database is locked")
        if not self.entered.is_set() and self._busy_before > 0:
            self._busy_before -= 1
            raise StorageBusy("database is locked")
        with allow_on_loop():
            served = bool(self._real.renew_job_claim(job_id, token, now=now))
        if served and self.entered.is_set():
            self.in_flight_renewals += 1
        return served


def _holding(scripted: ScriptedExecute, ledger: _RenewalLedger, *, renewals: int):
    """The scripted engine, holding its batch open until the ledger counts renewals."""

    async def _execute(payload_dict, *, settings, shutdown_event):
        ledger.entered.set()
        await await_until(
            lambda: ledger.in_flight_renewals >= renewals, "a renewal inside the in-flight batch"
        )
        return await scripted(payload_dict, settings=settings, shutdown_event=shutdown_event)

    return _execute


@contextlib.contextmanager
def _installed(execute) -> Generator[None, None, None]:
    """Install ``execute`` on the whole-site runner's seam, restoring it afterwards."""
    job_runner.install_execute_crawl(execute)
    try:
        yield
    finally:
        job_runner.reset_execute_crawl()


def _ledger(tmp_path, *, busy_calls: int = 0, busy_before: int = 0) -> tuple[JobStore, _RenewalLedger, str]:
    """A real store with one seeded row, its renewal-counting view, and the job id."""
    store = make_job_store(tmp_path)
    job = _seed_job(store, ROOT, POLICY, frontier=[ROOT])
    return store, _RenewalLedger(store, busy_calls=busy_calls, busy_before=busy_before), job.job_id


async def test_a_whole_site_batch_is_renewed_while_it_is_in_flight(tmp_path):
    """Kills renewal only at batch boundaries: a batch past its lease is reaped mid-work."""
    store, ledger, job_id = _ledger(tmp_path)
    scripted = ScriptedExecute(results=[engine_result(ROOT, "rendered")])
    try:
        with _installed(_holding(scripted, ledger, renewals=2)):
            await job_runner.run_job(
                job_id,
                ledger,
                CrawlerSettings.from_mapping({}),
                asyncio.Event(),
                claim_seconds=LEASE_SECONDS,
            )
        assert ledger.in_flight_renewals >= 2, "the batch was renewed only at its boundaries"
        reloaded = await ledger.aload(job_id)
        assert reloaded is not None and reloaded.status is JobStatus.COMPLETED
    finally:
        store.close()


async def test_a_busy_store_never_fails_a_whole_site_job(tmp_path):
    """Kills an escaping busy heartbeat failing a whole-site job: the claim keeps renewing."""
    store, ledger, job_id = _ledger(tmp_path, busy_calls=BUSY_CALLS)
    scripted = ScriptedExecute(results=[engine_result(ROOT, "rendered")])
    try:
        with _installed(_holding(scripted, ledger, renewals=1)):
            await job_runner.run_job(
                job_id,
                ledger,
                CrawlerSettings.from_mapping({}),
                asyncio.Event(),
                claim_seconds=LEASE_SECONDS,
            )
        reloaded = await ledger.aload(job_id)
        assert reloaded is not None and reloaded.status is JobStatus.COMPLETED, (
            "a busy heartbeat failed a job whose crawl was still succeeding"
        )
        assert ledger.in_flight_attempts > ledger.in_flight_renewals, (
            "the busy heartbeat was never retried: the claim lapsed unobserved"
        )
    finally:
        store.close()


async def test_a_busy_store_never_fails_an_async_crawl(tmp_path, monkeypatch):
    """Kills the async runner's opposite policy: a busy heartbeat failed a live crawl."""
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(JOB_ID, ROOT, POLICY)
    ledger = _RenewalLedger(store, busy_calls=BUSY_CALLS)
    scripted = ScriptedExecute(results=[engine_result(ROOT, "rendered")])

    async def _execute(payload, *, settings, shutdown_event, url_pairs=None, spill_store=None):
        del url_pairs, spill_store
        return await _holding(scripted, ledger, renewals=1)(
            payload, settings=settings, shutdown_event=shutdown_event
        )

    monkeypatch.setattr(async_crawl_runner, "execute_crawl", _execute)
    monkeypatch.setattr(async_crawl_runner, "DEFAULT_JOB_CLAIM_SECONDS", LEASE_SECONDS)
    puts: list[str] = []

    class _ResultStore:
        async def aput(self, request_id: str, payload: dict[str, object], *, owner: str = "") -> None:
            del payload, owner
            puts.append(request_id)

    try:
        await async_crawl_runner.run_async_crawl(
            JOB_ID,
            CrawlRequest.model_validate({"url": ROOT}),
            None,
            CrawlerSettings.from_mapping({}),
            ledger,
            _ResultStore(),
            asyncio.Event(),
        )
        reloaded = await ledger.aload(JOB_ID)
        assert reloaded is not None and reloaded.status is JobStatus.COMPLETED, (
            "a busy heartbeat failed a crawl that was still succeeding"
        )
        assert puts == [JOB_ID], "the completed crawl never published its results"
    finally:
        store.close()


async def test_a_whole_site_job_survives_a_busy_loop_renewal(tmp_path):
    """Kills reading pressure at the loop's own renewal as a dead job: it pauses instead."""
    store, ledger, job_id = _ledger(tmp_path, busy_before=BUSY_CALLS)
    scripted = ScriptedExecute(results=[engine_result(ROOT, "rendered")])
    try:
        with _installed(_holding(scripted, ledger, renewals=1)):
            await job_runner.run_job(
                job_id,
                ledger,
                CrawlerSettings.from_mapping({}),
                asyncio.Event(),
                claim_seconds=LEASE_SECONDS,
            )
        reloaded = await ledger.aload(job_id)
        assert reloaded is not None and reloaded.status is JobStatus.COMPLETED, (
            "a busy store at the loop's own liveness renewal paused a healthy job"
        )
    finally:
        store.close()
