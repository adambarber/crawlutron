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
    """A cancellation after the claim write committed still returns the row."""
    token = "resume-owner"
    if preclaimed:
        job = _paused_row(job_store)
        with allow_on_loop():
            assert job_store.set_status(
                job.job_id,
                JobStatus.RUNNING,
                expected=JobStatus.PAUSED,
                claimed_by=token,
                claim_now=1000.0,
            )
    else:
        job = job_store.create(GRAPH_ROOT, CrawlPolicy())
    committed = asyncio.Event()
    armed = True

    async def _block_after_commit(write):
        nonlocal armed
        result = await write
        if armed:
            armed = False
            committed.set()
            await asyncio.Event().wait()
        return result

    real_status = job_store.aset_status
    real_renew = job_store.arenew_job_claim

    async def status_after_commit(*args, **kwargs):
        return await _block_after_commit(real_status(*args, **kwargs))

    async def renew_after_commit(*args, **kwargs):
        return await _block_after_commit(real_renew(*args, **kwargs))

    monkeypatch.setattr(job_store, "aset_status", status_after_commit)
    monkeypatch.setattr(job_store, "arenew_job_claim", renew_after_commit)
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
    await await_signalled(committed, "the claim write to commit")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    claim = await job_store.arunning_claim(job.job_id)
    assert claim is not None and claim[0] is None and claim[2] == restore.value, (
        f"a cancellation after the claim write left {claim}; it must return the row to {restore.value}"
    )


async def test_a_resume_cancelled_during_its_claim_write_returns_the_row(job_store, monkeypatch):
    """A cancellation after resume's claim CAS committed still returns the row."""
    job = _paused_row(job_store)
    committed = asyncio.Event()
    calls = 0
    real_status = job_store.aset_status

    async def _status_then_wait(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = await real_status(*args, **kwargs)
        if calls == 1:
            committed.set()
            await asyncio.Event().wait()
        return result

    monkeypatch.setattr(job_store, "aset_status", _status_then_wait)
    resume = asyncio.create_task(
        job_runner.resume_job(job.job_id, job_store, CrawlerSettings.from_mapping({}), asyncio.Event())
    )
    await await_signalled(committed, "resume's claim write to commit")
    resume.cancel()
    with pytest.raises(asyncio.CancelledError):
        await resume
    claim = await job_store.arunning_claim(job.job_id)
    assert claim is not None and claim[0] is None and claim[2] == JobStatus.PAUSED.value, (
        f"a cancellation after resume's claim CAS left {claim}"
    )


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
    """Poll after the write thread exited: the claim must be gone."""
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
    second_write_started = threading.Event()
    after_cancel = threading.Event()
    real_sync = job_store.set_status

    def _second_write_then_run(*args, **kwargs):
        if after_cancel.is_set():
            second_write_started.set()
        return real_sync(*args, **kwargs)

    monkeypatch.setattr(job_store, "set_status", _second_write_then_run)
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
            after_cancel.set()
            await await_until(second_write_started.is_set, "the hand-back write to start")
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        task.cancel()
        held.release.set()
    assert any("claim_hand_back_await_cancelled" in r.message for r in caplog.records), (
        "the second cancel must be absorbed and named, not replace the original"
    )
    await await_until(held.exited.is_set, "the claim write thread to exit")
    await _await_claim_restored(job_store, job.job_id, restore)
