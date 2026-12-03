"""Terminal job rows are pruned past retention; live rows survive at any age."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.retention_sweep import retention_maintenance_once
from crawlutron.storage import job_store as job_store_module
from crawlutron.storage.job_store import TERMINAL_STATUSES, JobStatus
from crawlutron.vocabulary.limits import DEFAULT_RETENTION_SECONDS
from tests._retention_sweep_support import NOW, stores

RETENTION = 3600.0
TERMINAL_KNOB = "CRAWLUTRON_TERMINAL_JOB_RETENTION_SECONDS"

#: Every declared terminal state, derived: a fourth one arrives with its own test
#: and with the delete's placeholder list rendered from the same tuple.
TERMINAL_STATES = sorted(TERMINAL_STATUSES, key=lambda member: member.value)


def _backdate(job_store, job_id: str, updated_at: float | None) -> None:
    """Rewrite one row's ``updated_at`` so the sweep sees an aged row."""
    with closing(sqlite3.connect(job_store.db_path)) as conn:
        conn.execute("UPDATE crawl_jobs SET updated_at = ? WHERE job_id = ?", (updated_at, job_id))
        conn.commit()


def _job(job_store, status: JobStatus):
    """A stored job moved to ``status`` from its birth PENDING row."""
    job = job_store.create("http://example.com/", {"strategies": ["HTTP_DECLARED_CRAWLER"]})
    if status is not JobStatus.PENDING:
        assert job_store.set_status(job.job_id, status, expected=JobStatus.PENDING)
    return job


def _sweep(job_store, result_store, *, now=NOW, **kwargs):
    return retention_maintenance_once(job_store, result_store, now=now, **kwargs)


@pytest.mark.parametrize("status", TERMINAL_STATES)
def test_every_terminal_status_past_retention_is_deleted(tmp_path, status):
    """Every declared terminal state ages out together; none is a special case."""
    job_store, result_store = stores(tmp_path)
    try:
        job = _job(job_store, status)
        _backdate(job_store, job.job_id, NOW - RETENTION - 1.0)

        reclaimed = _sweep(job_store, result_store, terminal_retention_seconds=RETENTION)

        assert reclaimed == 1
        assert job_store.load(job.job_id) is None
    finally:
        job_store.close()
        result_store.close()


def test_the_lowest_accepted_window_still_has_a_boundary(tmp_path):
    """The 1s floor is a real window, not a synonym for the prohibited 0."""
    settings = CrawlerSettings.from_mapping({TERMINAL_KNOB: "1"})
    assert settings.terminal_job_retention_seconds == 1
    job_store, result_store = stores(tmp_path)
    try:
        older = _job(job_store, JobStatus.COMPLETED)
        fresher = _job(job_store, JobStatus.FAILED)
        _backdate(job_store, older.job_id, NOW - 2.0)
        _backdate(job_store, fresher.job_id, NOW - 0.5)

        reclaimed = _sweep(job_store, result_store, terminal_retention_seconds=1.0)

        assert reclaimed == 1, "only the row older than the window is reclaimed"
        assert job_store.load(older.job_id) is None
        assert job_store.load(fresher.job_id) is not None
    finally:
        job_store.close()
        result_store.close()


def test_the_terminal_set_is_read_from_the_declaration(tmp_path, monkeypatch):
    """Values and placeholders both follow ``TERMINAL_STATUSES`` at call time.

    A status appended to the declaration is deleted; a constant captured at
    import, or a hand-counted ``IN (?, ?, ?)``, could neither see it nor bind it.
    """
    job_store, result_store = stores(tmp_path)
    try:
        job = _job(job_store, JobStatus.PAUSED)
        _backdate(job_store, job.job_id, NOW - RETENTION - 1.0)
        monkeypatch.setattr(job_store_module, "TERMINAL_STATUSES", [*TERMINAL_STATUSES, JobStatus.PAUSED])

        assert _sweep(job_store, result_store, terminal_retention_seconds=RETENTION) == 1
        assert job_store.load(job.job_id) is None
    finally:
        job_store.close()
        result_store.close()


def test_a_terminal_row_inside_retention_survives(tmp_path):
    """The boundary is crossed from both sides, not only from far past it."""
    job_store, result_store = stores(tmp_path)
    try:
        job = _job(job_store, JobStatus.COMPLETED)
        _backdate(job_store, job.job_id, NOW - RETENTION + 1.0)

        assert _sweep(job_store, result_store, terminal_retention_seconds=RETENTION) == 0
        assert job_store.load(job.job_id) is not None
    finally:
        job_store.close()
        result_store.close()


@pytest.mark.parametrize("status", [JobStatus.PENDING, JobStatus.RUNNING])
def test_a_live_row_of_any_age_is_never_deleted(tmp_path, status):
    job_store, result_store = stores(tmp_path)
    try:
        job = _job(job_store, status)
        _backdate(job_store, job.job_id, 0.0)

        assert _sweep(job_store, result_store, terminal_retention_seconds=RETENTION) == 0
        assert job_store.load(job.job_id) is not None
    finally:
        job_store.close()
        result_store.close()


def test_the_operator_knob_sets_the_retention_window() -> None:
    """The window is operator-configurable, not a hard-coded constant."""
    settings = CrawlerSettings.from_mapping({TERMINAL_KNOB: "7200"})
    assert settings.terminal_job_retention_seconds == 7200


def test_the_derived_default_applies_when_no_retention_is_given(tmp_path):
    """Unset retention is the declared default -- one window with the tombstone grace."""
    assert CrawlerSettings.from_mapping({}).terminal_job_retention_seconds == DEFAULT_RETENTION_SECONDS
    job_store, result_store = stores(tmp_path)
    try:
        job = _job(job_store, JobStatus.COMPLETED)
        _backdate(job_store, job.job_id, 0.0)

        reclaimed = _sweep(job_store, result_store, now=float(DEFAULT_RETENTION_SECONDS) + 1.0)

        assert reclaimed == 1
        assert job_store.load(job.job_id) is None
    finally:
        job_store.close()
        result_store.close()


def test_the_schema_cannot_hold_a_terminal_row_without_a_timestamp(tmp_path):
    """The sweep skips an unknown age; the schema makes that state unrepresentable.

    The ``IS NOT NULL`` guard is the belt for a row that predates the constraint.
    """
    job_store, result_store = stores(tmp_path)
    try:
        job = _job(job_store, JobStatus.COMPLETED)
        with closing(sqlite3.connect(job_store.db_path)) as conn, pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE crawl_jobs SET updated_at = NULL WHERE job_id = ?", (job.job_id,))
        assert _sweep(job_store, result_store, terminal_retention_seconds=RETENTION) == 0
        assert job_store.load(job.job_id) is not None
    finally:
        job_store.close()
        result_store.close()
