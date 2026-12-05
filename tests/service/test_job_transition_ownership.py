"""Job transitions answer for the row they actually own.

A stuck CAS now reports its own miss, and the store refuses a claim owner no
statement narrows on. Every test drives the real SQLite store, never a stub.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.service.job_liveness import revert_to_paused
from crawlutron.service.job_recovery import pause_for_recovery
from crawlutron.service.job_runner_state import mark_complete_if_empty, should_stop
from crawlutron.storage.job_store import JobStatus
from crawlutron.storage.safe_db import StorageError

_ROOT = "http://example.test/root"


def _running_row(job_store, claim_token: str):
    """A RUNNING row claimed by ``claim_token`` at a fixed clock."""
    job = job_store.create(_ROOT, CrawlPolicy())
    claimed = job_store.set_status(
        job.job_id,
        JobStatus.RUNNING,
        expected=JobStatus.PENDING,
        claimed_by=claim_token,
        claim_now=1000.0,
    )
    assert claimed, "the seed row must be claimed for the test to mean anything"
    return job


def _steal_claim(job_store, job_id: str, claim_token: str) -> None:
    """Give the lease to a successor: the first claim is stale at the later clock."""
    stolen = job_store.set_status(
        job_id,
        JobStatus.RUNNING,
        expected=JobStatus.RUNNING,
        claimed_by=claim_token,
        claim_now=2000.0,
    )
    assert stolen, "the successor claim must land for the test to mean anything"


async def test_revert_to_paused_leaves_a_row_a_successor_owns(job_store):
    """A resume that already lost its claim must not flip a live successor's row."""
    job = _running_row(job_store, "runner-a")
    _steal_claim(job_store, job.job_id, "runner-b")

    await revert_to_paused(job_store, job.job_id, "runner-a")

    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.RUNNING
    assert row.claimed_by == "runner-b"


async def test_revert_to_paused_hands_back_a_row_its_caller_owns(job_store):
    """The same door still pauses the row while the caller holds the lease."""
    job = _running_row(job_store, "runner-a")

    await revert_to_paused(job_store, job.job_id, "runner-a")

    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.PAUSED


def test_set_status_refuses_a_claim_owner_it_cannot_check(job_store):
    """A ``claimed_by`` that no statement narrows on is refused, not ignored."""
    job = job_store.create(_ROOT, CrawlPolicy())

    with pytest.raises(ValueError, match="claimed_by requires claim_now or require_owner"):
        job_store.set_status(
            job.job_id,
            JobStatus.RUNNING,
            expected=JobStatus.PENDING,
            claimed_by="runner-a",
        )


async def test_mark_complete_if_empty_reports_a_lost_cas(job_store):
    """A completion whose CAS never landed is not a completion."""
    job = _running_row(job_store, "runner-a")
    loaded = await job_store.aload(job.job_id)
    assert loaded is not None
    _steal_claim(job_store, job.job_id, "runner-b")

    completed = await mark_complete_if_empty(loaded, job.job_id, job_store, [], claim_token="runner-a")

    assert completed is False
    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.RUNNING


def _fail_status_writes(monkeypatch, job_store) -> None:
    """Make every status write raise so the caller's fail-safe branch runs."""

    async def _raise(*_args, **_kwargs):
        raise StorageError("database is locked on the pause write")

    monkeypatch.setattr(job_store, "aset_status", _raise)


async def test_pause_for_recovery_leaves_a_row_a_successor_owns(job_store):
    """A runner that lost its claim must not pause the live successor's row."""
    job = _running_row(job_store, "runner-a")
    _steal_claim(job_store, job.job_id, "runner-b")

    await pause_for_recovery(job_store, job.job_id, "runner-a", "batch timed out")

    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.RUNNING
    assert row.claimed_by == "runner-b"


async def test_pause_for_recovery_pauses_a_row_its_runner_owns(job_store):
    """The same door still pauses the row, claim preserved, while the caller owns it."""
    job = _running_row(job_store, "runner-a")

    await pause_for_recovery(job_store, job.job_id, "runner-a", "batch timed out")

    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.PAUSED
    assert row.claimed_by == "runner-a", "recovery needs the claim to survive the pause"


async def test_the_pause_fail_safe_leaves_a_foreign_claim_intact(job_store, monkeypatch):
    """A failed pause must not clear a lease another runner owns."""
    job = _running_row(job_store, "runner-a")
    _steal_claim(job_store, job.job_id, "runner-b")
    _fail_status_writes(monkeypatch, job_store)

    await pause_for_recovery(job_store, job.job_id, "runner-a", None)

    claim = await job_store.arunning_claim(job.job_id)
    assert claim is not None
    claimed_by, claimed_at, status = claim
    assert claimed_by == "runner-b", "the fail-safe cleared a lease its caller never held"
    assert claimed_at is not None
    assert status == JobStatus.RUNNING.value


async def test_the_pause_fail_safe_releases_the_callers_own_claim(job_store, monkeypatch):
    """A failed pause must hand the caller's own claim back for boot recovery."""
    job = _running_row(job_store, "runner-a")
    _fail_status_writes(monkeypatch, job_store)

    await pause_for_recovery(job_store, job.job_id, "runner-a", None)

    claim = await job_store.arunning_claim(job.job_id)
    assert claim is not None
    claimed_by, claimed_at, status = claim
    assert claimed_by is None, "boot recovery cannot rewind a row still marked as ours"
    assert claimed_at is None
    assert status == JobStatus.RUNNING.value


async def test_should_stop_reports_a_lost_pause_cas(job_store):
    """A shutdown pause that never landed is not a clean stop."""
    job = _running_row(job_store, "runner-a")
    loaded = await job_store.aload(job.job_id)
    assert loaded is not None
    _steal_claim(job_store, job.job_id, "runner-b")
    shutdown = asyncio.Event()
    shutdown.set()

    stopped = await should_stop(loaded, job.job_id, job_store, shutdown, claim_token="runner-a")

    assert stopped is False, "a lost pause CAS reported a clean stop"
    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.RUNNING
    assert row.claimed_by == "runner-b"


async def test_should_stop_pauses_a_row_its_runner_owns_on_shutdown(job_store):
    """Shutdown still pauses the row whose lease the runner holds."""
    job = _running_row(job_store, "runner-a")
    loaded = await job_store.aload(job.job_id)
    assert loaded is not None
    shutdown = asyncio.Event()
    shutdown.set()

    stopped = await should_stop(loaded, job.job_id, job_store, shutdown, claim_token="runner-a")

    assert stopped is True
    row = await job_store.aload(job.job_id)
    assert row is not None
    assert row.status is JobStatus.PAUSED
    assert row.claimed_by is None
