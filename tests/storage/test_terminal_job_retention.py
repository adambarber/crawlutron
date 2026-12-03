"""Terminal job rows are pruned past retention; live rows survive at any age."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.retention_sweep import retention_maintenance_once
from crawlutron.storage.job_store import JobStatus
from crawlutron.vocabulary.limits import DEFAULT_RETENTION_SECONDS
from tests._retention_sweep_support import NOW, stores

RETENTION = 3600.0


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


def test_every_terminal_status_past_retention_is_deleted(tmp_path):
    """All three terminal states age out together; none is a special case."""
    job_store, result_store = stores(tmp_path)
    try:
        jobs = [
            _job(job_store, status) for status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED)
        ]
        for job in jobs:
            _backdate(job_store, job.job_id, NOW - RETENTION - 1.0)

        reclaimed = _sweep(job_store, result_store, terminal_retention_seconds=RETENTION)

        assert reclaimed == len(jobs)
        assert [job_store.load(job.job_id) for job in jobs] == [None] * len(jobs)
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
    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_TERMINAL_JOB_RETENTION_SECONDS": "7200"})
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
