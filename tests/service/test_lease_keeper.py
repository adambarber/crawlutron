"""One lease keeper renews a claim for the job's whole life (#2218).

The claim bound exists so a dead runner's row becomes claimable, never so live work is
reaped: a batch may outlive it twentyfold, and a storage hiccup is not a lost claim.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import pytest

from crawlutron.service.job_lease_keeper import LeaseKeeper, keeper_interval_seconds
from crawlutron.service.job_recovery import recover_orphaned_running_jobs
from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron.storage.safe_db import StorageBusy, StoreClosed, allow_on_loop
from tests._clocks import advance_clock, arrange_clock, await_until
from tests._job_drivers import job_limits
from tests._job_store_doubles import make_job_store

JOB_ID = "job-lease-keeper"
ROOT = "http://keeper.test/root"
POLICY = job_limits(max_depth=0, max_pages=1, respect_robots=False)
TOKEN = "keeper-token"
CLAIM_SECONDS = 300.0


class _RenewalStore(JobStore):
    """A real store whose renewals fail or refuse on a scripted schedule."""

    def __init__(
        self,
        store: JobStore,
        *,
        busy_calls: int = 0,
        terminal_calls: int = 0,
        crash_calls: int = 0,
        refuse: bool = False,
    ) -> None:
        self._real = store
        self._busy = busy_calls
        self._terminal = terminal_calls
        self._crash = crash_calls
        self._refuse = refuse
        self.attempts = 0
        self.renewals = 0

    def close(self) -> None:
        """Own nothing: the real store's life belongs to the test that built it."""
        self._real.close()

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)

    async def arenew_job_claim(self, job_id: str, token: str, *, now: float) -> bool:
        self.attempts += 1
        if self._busy > 0:
            self._busy -= 1
            raise StorageBusy("database is locked")
        if self._terminal > 0:
            self._terminal -= 1
            raise StoreClosed("the store is closed")
        if self._crash > 0:
            self._crash -= 1
            raise RuntimeError("a keeper crashed")
        if self._refuse:
            return False
        self.renewals += 1
        with allow_on_loop():
            return bool(self._real.renew_job_claim(job_id, token, now=now))


def _claimed(tmp_path, *, now: float) -> JobStore:
    """A real row claimed RUNNING by ``TOKEN`` at ``now``."""
    store = make_job_store(tmp_path)
    with allow_on_loop():
        store.create_single_shot(JOB_ID, ROOT, POLICY)
        claimed = store.set_status(
            JOB_ID,
            JobStatus.RUNNING,
            expected=JobStatus.PENDING,
            claimed_by=TOKEN,
            claim_now=now,
            claim_seconds=CLAIM_SECONDS,
        )
    assert claimed, "the seeded row refused the initial claim"
    return store


async def _sweep_reaps(store: JobStore, clock) -> bool:
    """Whether the recovery sweep retires the row: the sweep's own decision."""
    reaped = await recover_orphaned_running_jobs(store, now=clock(), claim_seconds=CLAIM_SECONDS)
    return reaped > 0


def _renewals_reached(ledger: _RenewalStore, target: int) -> Callable[[], bool]:
    """Whether ``ledger`` has renewed at least ``target`` times."""
    return lambda: ledger.renewals >= target


def _renewing_rig(tmp_path):
    """A claimed row with its renewal-counting store and live keeper."""
    state, clock = arrange_clock(1_000.0)
    store = _claimed(tmp_path, now=clock())
    renewing = _RenewalStore(store)
    keeper = LeaseKeeper(renewing, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, clock=clock)
    return state, clock, store, renewing, keeper


def _blocked_store(tmp_path):
    """A claimed row whose renewal view is permanently busy."""
    state, clock = arrange_clock(1_000.0)
    store = _claimed(tmp_path, now=clock())
    return state, clock, store, _RenewalStore(store, busy_calls=10**9)


async def test_the_claim_outlives_a_batch_that_passes_the_bound_many_times(tmp_path):
    """Kills renewal on batch boundaries only: the sweep reaps a batch nobody renewed."""
    state, clock, store, renewing, keeper = _renewing_rig(tmp_path)
    try:
        for _ in range(3):
            settled = renewing.renewals + 1
            advance_clock(state, CLAIM_SECONDS)
            await await_until(_renewals_reached(renewing, settled), "a renewal after the interval passed")
            assert not keeper.lost, "a renewal that landed was reported as a lost claim"
            assert not await _sweep_reaps(store, clock), "a live keeper left the claim stale"
        assert renewing.renewals > 1, "the claim was stamped once, not on every interval"
    finally:
        await keeper.aclose()
        store.close()


async def test_a_busy_store_is_retried_and_never_read_as_a_lost_claim(tmp_path):
    """Kills promoting one StorageBusy to a lost claim: the lease survives the hiccup."""
    _state, clock = arrange_clock(1_000.0)
    store = _claimed(tmp_path, now=clock())
    busy = _RenewalStore(store, busy_calls=2)
    abort = asyncio.Event()
    keeper = LeaseKeeper(busy, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, clock=clock, abort=abort)
    try:
        await await_until(lambda: busy.renewals >= 1, "the keeper to retry past the busy store")
        assert busy.attempts >= 3, "the retry itself was not observed: two busy calls precede the win"
        assert not keeper.lost, "a retried storage error was read as a lost claim"
        assert not abort.is_set(), "a storage hiccup aborted a crawl that still owned its claim"
    finally:
        await keeper.aclose()
        store.close()


async def test_a_held_lock_costs_one_attempt_per_tick(tmp_path, monkeypatch):
    """One held lock costs one attempt per tick: the cadence is the retry, never a burst.

    Mutant: a retry budget derived from the interval (5000 attempts) reds the count below.
    """
    _state, clock, store, blocked = _blocked_store(tmp_path)
    parked = asyncio.Event()
    real_sleep = asyncio.sleep

    async def hold_the_cadence(delay: float) -> None:
        """Park the tick at its interval sleep: the attempt count is then final."""
        if delay < 1.0:
            await real_sleep(0)
            return
        parked.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "sleep", hold_the_cadence)
    keeper = LeaseKeeper(blocked, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, clock=clock)
    try:
        assert keeper.interval_seconds >= 1.0, (
            "the row parks on an interval sleep; a sub-second cadence cannot be held"
        )
        await await_until(lambda: parked.is_set(), "the first tick to reach its cadence")
        assert blocked.attempts == 1, f"one unconfirmed tick spent {blocked.attempts} attempts on a held lock"
        assert not keeper.lost, "a held lock inside one tick was read as a loss"
    finally:
        await keeper.aclose()
        store.close()


async def test_an_unconfirmed_renewal_past_a_whole_bound_is_a_lost_claim(tmp_path):
    """Kills reading a bound of silence as ownership: nobody renewed, so anyone may claim."""
    state, clock, store, blocked = _blocked_store(tmp_path)
    abort = asyncio.Event()
    keeper = LeaseKeeper(blocked, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, clock=clock, abort=abort)
    try:
        await await_until(lambda: blocked.attempts >= 1, "the keeper to attempt a renewal")
        assert not keeper.lost, "one unconfirmed tick on a live lease was read as a loss"
        advance_clock(state, CLAIM_SECONDS)
        await await_until(lambda: keeper.lost, "the keeper to report a whole bound of silence")
        assert abort.is_set(), "the runner was never told to stop work it could no longer claim"
    finally:
        await keeper.aclose()
        store.close()


async def test_a_deterministic_storage_refusal_is_not_a_lost_claim(tmp_path):
    """Kills treating StoreClosed as a lost claim: exactly one attempt retries it, on the next tick."""
    _state, clock = arrange_clock(1_000.0)
    store = _claimed(tmp_path, now=clock())
    closing = _RenewalStore(store, terminal_calls=1)
    abort = asyncio.Event()
    keeper = LeaseKeeper(closing, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, clock=clock, abort=abort)
    try:
        await await_until(lambda: closing.renewals >= 1, "the keeper to renew once the store recovered")
        assert closing.attempts == 2, "a deterministic refusal was retried at the busy cadence"
        assert not keeper.lost, "a storage refusal on our own side was read as a lost claim"
        assert not abort.is_set(), "a storage refusal aborted a crawl that still owned its claim"
    finally:
        await keeper.aclose()
        store.close()


async def test_a_refused_renewal_is_the_one_lost_verdict(tmp_path):
    """Kills reading a refusal as retryable: a genuinely lost claim must stop the work."""
    _state, clock = arrange_clock(1_000.0)
    store = _claimed(tmp_path, now=clock())
    refusing = _RenewalStore(store, refuse=True)
    abort = asyncio.Event()
    keeper = LeaseKeeper(refusing, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, clock=clock, abort=abort)
    try:
        await await_until(lambda: keeper.lost, "the keeper to report the lost claim")
        assert abort.is_set(), "the runner was never told to stop the work it no longer owns"
    finally:
        await keeper.aclose()
        store.close()


async def test_closing_a_keeper_keeps_the_claim_and_reports_no_loss(tmp_path):
    """Kills treating a normal close as a loss, and a close that forgot to stop renewal."""
    state, clock, store, renewing, keeper = _renewing_rig(tmp_path)
    try:
        before = renewing.renewals
        advance_clock(state, CLAIM_SECONDS)
        await await_until(lambda: renewing.renewals > before, "a renewal after the interval passed")
        await keeper.aclose()
        stopped = renewing.attempts
        await keeper.aclose()
        advance_clock(state, CLAIM_SECONDS)
        for _ in range(20):
            await asyncio.sleep(0)
        assert renewing.attempts == stopped, "a closed keeper kept renewing the claim"
        assert not keeper.lost, "a close was reported as a lost claim"
        assert not await _sweep_reaps(store, clock), "closing the keeper dropped the claim it owned"
        assert keeper.aborted() is False
    finally:
        store.close()


async def test_a_keeper_that_crashes_fails_closed(tmp_path, caplog):
    """Kills a silent keeper crash: a claim that cannot be renewed must stop its work."""
    state, clock = arrange_clock(1_000.0)
    store = _claimed(tmp_path, now=clock())
    crashing = _RenewalStore(store, crash_calls=1)
    abort = asyncio.Event()
    keeper = LeaseKeeper(crashing, JOB_ID, TOKEN, claim_seconds=CLAIM_SECONDS, abort=abort, clock=clock)
    try:
        advance_clock(state, CLAIM_SECONDS)
        with caplog.at_level(logging.ERROR, logger="crawlutron.service.job_lease_keeper"):
            await await_until(lambda: keeper.lost, "a crashed keeper to fail closed")
        traces = [r.message for r in caplog.records]
        assert "lease_keeper_crashed" in traces, "a keeper crash must leave a trace"
        assert abort.is_set(), "a crashed keeper must stop work whose results nobody may keep"
    finally:
        await keeper.aclose()
        store.close()


def test_the_cadence_is_a_third_of_the_lease() -> None:
    """Kills a cadence at or past the bound: two missed ticks must still leave it live."""
    assert keeper_interval_seconds(CLAIM_SECONDS) == CLAIM_SECONDS / 3
    assert keeper_interval_seconds(90.0) == 30.0
    assert keeper_interval_seconds(3.0) == 1.0


def test_a_non_positive_claim_bound_is_refused(tmp_path) -> None:
    """Kills clamping a zero bound to a tiny cadence: an unset lease is not a lease."""
    store = make_job_store(tmp_path)
    _state, clock = arrange_clock(1_000.0)
    try:
        for refused in (0.0, -1.0):
            with pytest.raises(ValueError, match="positive duration"):
                LeaseKeeper(store, JOB_ID, TOKEN, claim_seconds=refused, clock=clock)
    finally:
        store.close()
