"""Resume's predecessor retire must fail into a named outcome, never strand the row.

Issue #1642: the wedge wait caught only ``TimeoutError``, so a predecessor whose
terminal write raised re-raised out of ``resume_job`` behind a dead claim.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service import job_lifecycle, job_runner
from crawlutron.service.job_liveness import predecessor_still_running
from crawlutron.storage import job_store_lease
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import StorageError, allow_on_loop
from tests._clocks import HANG_GUARD_SECONDS, await_signalled, await_until
from tests._job_harnesses import ScriptedExecute
from tests._result_builders import GRAPH_ROOT, engine_result

_STORAGE_FAILURE = "database is locked: 5s busy timeout exceeded on the terminal write"


def _paused_row(job_store):
    """A PAUSED row no live runner owns: the state a resume retries from."""
    job = job_store.create(GRAPH_ROOT, CrawlPolicy())
    assert job_store.set_status(job.job_id, JobStatus.RUNNING, expected=JobStatus.PENDING)
    assert job_store.set_status(job.job_id, JobStatus.PAUSED, expected=JobStatus.RUNNING)
    return job


def _register_failing_predecessor(job_id: str, release: asyncio.Event) -> asyncio.Task[object]:
    """A predecessor that dies on its terminal write once ``release`` is set."""

    async def terminal_write_fails() -> None:
        await release.wait()
        raise StorageError(_STORAGE_FAILURE)

    return job_lifecycle.start_tracked_task(job_id, terminal_write_fails)


def _die_when_looked_at(monkeypatch, release: asyncio.Event) -> list[int]:
    """Release the predecessor's failure on the exact lookup resume makes.

    Ordering is deterministic: the lookup only schedules the predecessor's
    wake-up, so resume is already awaiting it when the failure is raised.
    """
    real_tracked = job_lifecycle.tracked_task
    looks: list[int] = []

    def tracked_then_release(job_id: str) -> asyncio.Task[object] | None:
        task = real_tracked(job_id)
        if task is not None:
            looks.append(1)
            release.set()
        return task

    monkeypatch.setattr(job_runner, "tracked_task", tracked_then_release)
    return looks


class _WedgedPredecessor:
    """A predecessor that is still working when resume's wedge grace runs out."""

    def __init__(self) -> None:
        self.cancelled = asyncio.Event()

    async def __call__(self) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await asyncio.Event().wait()  # a first stop never retires this one


async def _kill(predecessor: asyncio.Task[object]) -> None:
    """Force a wedged predecessor down; a task that swallows one cancel needs another."""
    for _ in range(5):
        if predecessor.done():
            return
        predecessor.cancel()
        await asyncio.sleep(0)
    await asyncio.wait({predecessor}, timeout=HANG_GUARD_SECONDS)
    assert predecessor.done(), "a forced-down predecessor must not survive the kill"


async def test_a_predecessor_that_dies_on_its_terminal_write_does_not_strand_the_row(job_store, monkeypatch):
    """The StorageError predecessor is retired; the row ends with a live runner."""
    job = _paused_row(job_store)
    release = asyncio.Event()
    predecessor = _register_failing_predecessor(job.job_id, release)
    looks = _die_when_looked_at(monkeypatch, release)
    hang = asyncio.Event()
    job_runner.install_execute_crawl(
        ScriptedExecute(results=[engine_result(GRAPH_ROOT, "rendered")], hang=hang)
    )
    settings = CrawlerSettings.from_mapping({})
    try:
        outcome = await job_runner.resume_job(
            job.job_id, job_store, settings, asyncio.Event(), wedge_grace_seconds=5.0
        )
        assert looks, "resume never looked at the registered predecessor"
        assert outcome == "ok", f"resume returned {outcome!r} instead of retiring the dead predecessor"
        assert predecessor.done(), "the retired predecessor must have finished"
        row = await job_store.aload(job.job_id)
        assert row is not None and row.status is JobStatus.RUNNING
        assert job_runner.is_running(job.job_id), "the row is RUNNING but no runner task owns it"
    finally:
        hang.set()
        await job_runner.shutdown_job_runner()


async def test_a_resume_cancelled_mid_retire_returns_the_row_to_paused(job_store):
    """A caller cancelled while retiring gets its claim back as PAUSED, not RUNNING."""
    job = _paused_row(job_store)
    wedged = _WedgedPredecessor()
    predecessor = job_lifecycle.start_tracked_task(job.job_id, wedged)
    settings = CrawlerSettings.from_mapping({})
    resume = asyncio.create_task(
        job_runner.resume_job(job.job_id, job_store, settings, asyncio.Event(), wedge_grace_seconds=0.01)
    )
    try:
        await await_signalled(wedged.cancelled, "the wedge retire cancelled the predecessor")
        resume.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(resume, timeout=HANG_GUARD_SECONDS)
    finally:
        await _kill(predecessor)

    row = await job_store.aload(job.job_id)
    assert row is not None and row.status is JobStatus.PAUSED, (
        "a resume cancelled mid-retire left the row "
        f"{row.status if row else None}; it must hand the claim back as PAUSED"
    )
    assert job_runner.is_running(job.job_id) is False, "no runner owns the reverted row"


async def test_a_cancelled_predecessor_reads_as_retired():
    """A predecessor cancelled before the probe answers "retired" instead of cancelling us."""
    old = asyncio.get_running_loop().create_task(asyncio.Event().wait())
    old.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old

    assert await predecessor_still_running(old, 5.0) is False


async def test_a_predecessor_cancelled_while_awaited_reads_as_retired():
    """A predecessor cancelled under a live probe answers "retired", not the prober's cancel."""
    old = asyncio.get_running_loop().create_task(asyncio.Event().wait())
    prober = asyncio.get_running_loop().create_task(predecessor_still_running(old, 5.0))
    try:
        await asyncio.sleep(0)
        assert not prober.done(), "the probe must be awaiting the predecessor before the cancel"
        old.cancel()
        assert await asyncio.wait_for(prober, timeout=HANG_GUARD_SECONDS) is False
    finally:
        await asyncio.wait({old, prober}, timeout=HANG_GUARD_SECONDS)


async def test_a_predecessor_that_finished_reads_as_retired():
    """A predecessor that ended normally is retired."""

    async def finished() -> None:
        return None

    old = asyncio.get_running_loop().create_task(finished())

    assert await predecessor_still_running(old, 5.0) is False


async def test_a_predecessor_that_outlives_the_grace_reads_as_running():
    """A predecessor still working past the grace still reads as running."""
    old = asyncio.get_running_loop().create_task(asyncio.Event().wait())
    try:
        assert await predecessor_still_running(old, 0.01) is True
    finally:
        old.cancel()
        await asyncio.wait({old}, timeout=5.0)


async def test_the_prober_cancelled_itself_still_propagates_cancelled_error():
    """Cancelling the prober is the prober's own cancellation, not a retired predecessor."""
    old = asyncio.get_running_loop().create_task(asyncio.Event().wait())

    async def probe() -> bool:
        return await predecessor_still_running(old, 60.0)

    prober = asyncio.get_running_loop().create_task(probe())
    try:
        await asyncio.sleep(0)
        prober.cancel()
        with pytest.raises(asyncio.CancelledError):
            await prober
    finally:
        old.cancel()
        await asyncio.wait({old}, timeout=5.0)


async def test_a_cancelled_runner_still_hands_its_claim_back(job_store, monkeypatch):
    """A runner cancelled at the hand-back CAS still returns its claim."""
    job = job_store.create(GRAPH_ROOT, CrawlPolicy())
    shutdown = asyncio.Event()
    hand_back_started = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    real_status = job_store.aset_status

    async def _blocking_status(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            claimed = await real_status(*args, **kwargs)
            shutdown.set()
            return claimed
        hand_back_started.set()
        await release.wait()
        return await real_status(*args, **kwargs)

    monkeypatch.setattr(job_store, "aset_status", _blocking_status)
    task = job_runner.start_job(job.job_id, job_store, CrawlerSettings.from_mapping({}), shutdown)
    await await_signalled(hand_back_started, "the hand-back CAS to start")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + HANG_GUARD_SECONDS
    while True:
        claim = await job_store.arunning_claim(job.job_id)
        if claim is not None and claim[0] is None and claim[2] == JobStatus.PENDING.value:
            break
        assert loop.time() < deadline, f"the hand-back never landed after cancellation: {claim}"
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("preclaimed", "restore"),
    [(False, JobStatus.PENDING), (True, JobStatus.PAUSED)],
)
async def test_a_runner_cancelled_during_its_claim_write_returns_the_row(
    job_store, monkeypatch, preclaimed, restore
):
    """A cancellation while the claim write runs still returns the row."""
    token = "resume-owner"
    job = _seed_claim_door(job_store, "renew" if preclaimed else "claim", token)
    held = _HeldWrite(job_store_lease.txn_write)
    monkeypatch.setattr(job_store_lease, "txn_write", held)
    task = asyncio.create_task(
        job_runner.run_job(
            job.job_id,
            job_store,
            CrawlerSettings.from_mapping({}),
            asyncio.Event(),
            preclaimed=preclaimed,
            claim_token=token if preclaimed else None,
        )
    )
    await await_until(held.mid.is_set, "the claim write to reach its commit")
    task.cancel()
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await await_until(held.exited.is_set, "the claim write thread to exit")
    await _await_claim_restored(job_store, job.job_id, restore)


async def test_a_resume_cancelled_during_its_claim_write_returns_the_row(job_store, monkeypatch):
    """A cancellation while resume's claim CAS runs still returns the row."""
    job = _paused_row(job_store)
    held = _HeldWrite(job_store_lease.txn_write)
    monkeypatch.setattr(job_store_lease, "txn_write", held)
    resume = asyncio.create_task(
        job_runner.resume_job(job.job_id, job_store, CrawlerSettings.from_mapping({}), asyncio.Event())
    )
    await await_until(held.mid.is_set, "resume's claim write to reach its commit")
    resume.cancel()
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await resume
    await await_until(held.exited.is_set, "resume's claim write thread to exit")
    await _await_claim_restored(job_store, job.job_id, JobStatus.PAUSED)


async def test_a_cancel_before_the_claim_write_takes_the_lock_still_returns_the_row(job_store, monkeypatch):
    """The hand-back waits for a queued claim write instead of overtaking it."""
    job = job_store.create(GRAPH_ROOT, CrawlPolicy())
    write_entered = threading.Event()
    write_release = threading.Event()
    write_exited = threading.Event()
    real_sync = job_store.set_status
    first = True

    def _gated(*args, **kwargs):
        nonlocal first
        if first:
            first = False
            write_entered.set()
            write_release.wait()
        try:
            return real_sync(*args, **kwargs)
        finally:
            write_exited.set()

    monkeypatch.setattr(job_store, "set_status", _gated)
    task = asyncio.create_task(
        job_runner.run_job(job.job_id, job_store, CrawlerSettings.from_mapping({}), asyncio.Event())
    )
    await await_until(write_entered.is_set, "the claim write to queue")
    task.cancel()
    # The settled hand-back keeps waiting on the queued write; the overtaking mutant dies here.
    await asyncio.wait({task}, timeout=HANG_GUARD_SECONDS)
    write_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await await_until(write_exited.is_set, "the claim write thread to exit")
    await _await_claim_restored(job_store, job.job_id, JobStatus.PENDING)


def _seed_claim_door(job_store, door: str, token: str):
    """The row each door starts from: unclaimed, renewed or paused."""
    if door == "renew":
        job = _paused_row(job_store)
        with allow_on_loop():
            assert job_store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PAUSED,
                claimed_by=token,
                claim_now=1000.0,
            )
        return job
    if door == "resume":
        return _paused_row(job_store)
    return job_store.create(GRAPH_ROOT, CrawlPolicy())


class _HeldWrite:
    """Hold the first store write inside its transaction until released."""

    def __init__(self, real_txn):
        self._real = real_txn
        self.mid = threading.Event()
        self.release = threading.Event()
        self.exited = threading.Event()
        self._first = True

    @contextmanager
    def __call__(self, conn, owner="job_store_lease"):
        with self._real(conn, owner=owner):
            yield
            if self._first:
                self._first = False
                self.mid.set()
                self.release.wait()
        self.exited.set()


async def _await_claim_restored(job_store, job_id: str, restore: JobStatus) -> None:
    """Poll, bounded, until the claim is gone: the poll orders the verdict."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + HANG_GUARD_SECONDS
    while True:
        claim = await job_store.arunning_claim(job_id)
        if claim is not None and claim[0] is None and claim[2] == restore.value:
            return
        assert loop.time() < deadline, f"the double-cancelled claim was not returned: {claim}"
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("door", "restore"),
    [("claim", JobStatus.PENDING), ("renew", JobStatus.PAUSED), ("resume", JobStatus.PAUSED)],
)
async def test_a_double_cancel_mid_claim_write_still_returns_the_row(
    job_store, monkeypatch, caplog, door, restore
):
    """The handler survives a second cancel: the shielded CAS restores the row.

    The write thread is held inside its transaction across both cancels; the verdict
    is read only after that thread exits.
    """
    token = "resume-owner"
    job = _seed_claim_door(job_store, door, token)
    held = _HeldWrite(job_store_lease.txn_write)
    monkeypatch.setattr(job_store_lease, "txn_write", held)
    settings = CrawlerSettings.from_mapping({})
    task: asyncio.Task[object]
    if door == "resume":
        task = asyncio.create_task(job_runner.resume_job(job.job_id, job_store, settings, asyncio.Event()))
    else:
        task = asyncio.create_task(
            job_runner.run_job(
                job.job_id,
                job_store,
                settings,
                asyncio.Event(),
                preclaimed=door == "renew",
                claim_token=token if door == "renew" else None,
            )
        )
    await await_until(held.mid.is_set, "the claim write to reach its commit")
    try:
        with caplog.at_level("WARNING", logger="crawlutron.service.job_liveness"):
            task.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        held.release.set()
    assert any("claim_hand_back_await_cancelled" in r.message for r in caplog.records), (
        "the second cancel must be absorbed and named, not replace the original"
    )
    await await_until(held.exited.is_set, "the claim write thread to exit")
    await _await_claim_restored(job_store, job.job_id, restore)


async def test_a_second_cancel_does_not_replace_resumes_original_error(job_store, monkeypatch, caplog):
    """A cancel during the hand-back keeps the error that started it."""
    job = _paused_row(job_store)
    predecessor = job_lifecycle.start_tracked_task(job.job_id, asyncio.Event().wait)
    hand_back_started = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    real_status = job_store.aset_status

    async def _hand_back_blocks(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return await real_status(*args, **kwargs)
        hand_back_started.set()
        await release.wait()
        return await real_status(*args, **kwargs)

    async def _retire_fails(old, grace_seconds):
        raise StorageError("predecessor retire failed")

    monkeypatch.setattr(job_runner, "retire_predecessor", _retire_fails)
    monkeypatch.setattr(job_store, "aset_status", _hand_back_blocks)
    resume = asyncio.create_task(
        job_runner.resume_job(
            job.job_id,
            job_store,
            CrawlerSettings.from_mapping({}),
            asyncio.Event(),
            wedge_grace_seconds=0.01,
        )
    )
    try:
        await await_signalled(hand_back_started, "the hand-back CAS to start")
        resume.cancel()
        with caplog.at_level("WARNING", logger="crawlutron.service.job_liveness"):
            with pytest.raises(StorageError):
                await resume
        assert any("claim_hand_back_await_cancelled" in r.message for r in caplog.records), (
            "the second cancel must be named while the original error survives"
        )
    finally:
        release.set()
        predecessor.cancel()
        await asyncio.wait({predecessor}, timeout=HANG_GUARD_SECONDS)
