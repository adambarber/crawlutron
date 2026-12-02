"""Resume's predecessor retire must fail into a named outcome, never strand the row.

Issue #1642: the wedge wait caught only ``TimeoutError``, so a predecessor whose
terminal write raised re-raised out of ``resume_job`` behind a dead claim.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service import job_lifecycle, job_runner
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import StorageError
from tests._clocks import HANG_GUARD_SECONDS, await_signalled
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
