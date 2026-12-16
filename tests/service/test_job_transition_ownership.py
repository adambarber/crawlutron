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


async def _loaded_row(job_store, job_id: str):
    row = await job_store.aload(job_id)
    assert row is not None
    return row


async def _claim_parts(job_store, job_id: str):
    claim = await job_store.arunning_claim(job_id)
    assert claim is not None
    return claim


async def _drive_row(job_store, handler, *, steal: bool = False):
    job = _running_row(job_store, "runner-a")
    if steal:
        _steal_claim(job_store, job.job_id, "runner-b")
    await handler(job.job_id)
    return await _loaded_row(job_store, job.job_id)


def _prepare_pause_fail_safe(job_store, monkeypatch, *, steal: bool):
    job = _running_row(job_store, "runner-a")
    if steal:
        _steal_claim(job_store, job.job_id, "runner-b")
    _fail_status_writes(monkeypatch, job_store)
    return job


async def _pause_fail_safe_claim(job_store, monkeypatch, *, steal: bool):
    job = _prepare_pause_fail_safe(job_store, monkeypatch, steal=steal)
    await pause_for_recovery(job_store, job.job_id, "runner-a", None)
    return await _claim_parts(job_store, job.job_id)


async def _shutdown_state(job_store, *, steal: bool = False):
    job = _running_row(job_store, "runner-a")
    loaded = await _loaded_row(job_store, job.job_id)
    if steal:
        _steal_claim(job_store, job.job_id, "runner-b")
    shutdown = asyncio.Event()
    shutdown.set()
    return loaded, shutdown


async def test_revert_to_paused_leaves_a_row_a_successor_owns(job_store):
    """A resume that already lost its claim must not flip a live successor's row."""
    row = await _drive_row(job_store, lambda jid: revert_to_paused(job_store, jid, "runner-a"), steal=True)
    assert row.status is JobStatus.RUNNING
    assert row.claimed_by == "runner-b"


async def test_revert_to_paused_hands_back_a_row_its_caller_owns(job_store):
    """The same door still pauses the row while the caller holds the lease."""
    row = await _drive_row(job_store, lambda jid: revert_to_paused(job_store, jid, "runner-a"))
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
    loaded, _shutdown = await _shutdown_state(job_store, steal=True)
    completed = await mark_complete_if_empty(loaded, loaded.job_id, job_store, [], claim_token="runner-a")

    assert completed is False
    row = await _loaded_row(job_store, loaded.job_id)
    assert row.status is JobStatus.RUNNING


def _fail_status_writes(monkeypatch, job_store) -> None:
    """Make every status write raise so the caller's fail-safe branch runs."""

    async def _raise(*_args, **_kwargs):
        raise StorageError("database is locked on the pause write")

    monkeypatch.setattr(job_store, "aset_status", _raise)


async def test_pause_for_recovery_leaves_a_row_a_successor_owns(job_store):
    """A runner that lost its claim must not pause the live successor's row."""
    row = await _drive_row(
        job_store,
        lambda jid: pause_for_recovery(job_store, jid, "runner-a", "batch timed out"),
        steal=True,
    )
    assert row.status is JobStatus.RUNNING
    assert row.claimed_by == "runner-b"


async def test_pause_for_recovery_pauses_a_row_its_runner_owns(job_store):
    """The same door still pauses the row, claim preserved, while the caller owns it."""
    row = await _drive_row(
        job_store, lambda jid: pause_for_recovery(job_store, jid, "runner-a", "batch timed out")
    )
    assert row.status is JobStatus.PAUSED
    assert row.claimed_by == "runner-a", "recovery needs the claim to survive the pause"


async def test_the_pause_fail_safe_leaves_a_foreign_claim_intact(job_store, monkeypatch):
    """A failed pause must not clear a lease another runner owns."""
    claimed_by, claimed_at, status = await _pause_fail_safe_claim(job_store, monkeypatch, steal=True)
    assert claimed_by == "runner-b", "the fail-safe cleared a lease its caller never held"
    assert claimed_at is not None
    assert status == JobStatus.RUNNING.value


async def test_the_pause_fail_safe_releases_the_callers_own_claim(job_store, monkeypatch):
    """A failed pause must hand the caller's own claim back for boot recovery."""
    claimed_by, claimed_at, status = await _pause_fail_safe_claim(job_store, monkeypatch, steal=False)
    assert claimed_by is None, "boot recovery cannot rewind a row still marked as ours"
    assert claimed_at is None
    assert status == JobStatus.RUNNING.value


async def test_should_stop_reports_a_lost_pause_cas(job_store):
    """A shutdown pause that never landed is not a clean stop."""
    loaded, shutdown = await _shutdown_state(job_store, steal=True)
    stopped = await should_stop(loaded, loaded.job_id, job_store, shutdown, claim_token="runner-a")
    assert stopped is False, "a lost pause CAS reported a clean stop"
    row = await _loaded_row(job_store, loaded.job_id)
    assert row.status is JobStatus.RUNNING
    assert row.claimed_by == "runner-b"


async def test_should_stop_pauses_a_row_its_runner_owns_on_shutdown(job_store):
    """Shutdown still pauses the row whose lease the runner holds."""
    loaded, shutdown = await _shutdown_state(job_store)
    stopped = await should_stop(loaded, loaded.job_id, job_store, shutdown, claim_token="runner-a")
    assert stopped is True
    row = await _loaded_row(job_store, loaded.job_id)
    assert row.status is JobStatus.PAUSED
    assert row.claimed_by is None
