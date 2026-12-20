"""In_txn is load-bearing for every JobAccumulators write path.

Calling any DML method outside a write transaction must raise WriteRejected.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.storage.job_store_accumulators import JobAccumulators
from crawlutron.storage.job_store_append import append_results, append_visited
from crawlutron.storage.job_store_state import CrawlJobState
from crawlutron.storage.safe_db import WriteRejected, txn_write
from tests._job_store_doubles import frontier, seed_frontier
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE crawl_job_results (job_id TEXT, seq INTEGER, payload TEXT, PRIMARY KEY (job_id, seq))"
    )
    conn.execute("CREATE TABLE crawl_job_visited (job_id TEXT, url TEXT, PRIMARY KEY (job_id, url))")
    conn.execute('CREATE TABLE "crawl_jobs" (job_id TEXT PRIMARY KEY, url TEXT, policy TEXT)')
    conn.execute(
        'CREATE TABLE "crawl_job_frontier" '
        "(job_id TEXT, url TEXT, pos INTEGER, depth INTEGER, priority REAL, "
        "PRIMARY KEY (job_id, url))"
    )
    return conn


@contextmanager
def _accumulators() -> Generator[tuple[JobAccumulators, sqlite3.Connection]]:
    """A JobAccumulators over a fresh in-memory schema, closed on exit."""
    conn = _make_conn()
    try:
        yield JobAccumulators(conn, host_policy=UNRESTRICTED_HOST_POLICY), conn
    finally:
        conn.close()


def _empty_job() -> CrawlJobState:
    """A bare CrawlJobState with empty collections."""
    return CrawlJobState(job_id="job-1", policy=CrawlPolicy())


def _save(acc: JobAccumulators, conn: sqlite3.Connection, job: CrawlJobState) -> None:
    """One committed accumulator save inside a write transaction."""
    with txn_write(conn, owner="test"):
        with acc.transaction(job):
            acc.append(job)


@contextmanager
def _rolled_back_save(
    acc: JobAccumulators, conn: sqlite3.Connection, job: CrawlJobState
) -> Generator[None, None, None]:
    """A save that fails mid-transaction and rolls back; yields inside the attempt."""
    with pytest.raises(sqlite3.OperationalError):
        with txn_write(conn, owner="test"):
            with acc.transaction(job):
                acc.append(job)
                yield
                raise sqlite3.OperationalError("mid-save failure")


def _refuses(acc: JobAccumulators, method: str, *args: object) -> None:
    """The named write method raises WriteRejected with no open transaction."""
    with pytest.raises(WriteRejected, match="outside"):
        acc.__getattribute__(method)(*args)


def test_delete_raises_outside_txn() -> None:
    with _accumulators() as (acc, _conn):
        _refuses(acc, "delete", "job-1")


def test_append_results_raises_outside_txn() -> None:
    with _accumulators() as (acc, conn):
        conn.execute(
            'INSERT OR IGNORE INTO "crawl_job_results" (job_id, seq, payload) VALUES (?, ?, ?)',
            ("job-1", 0, '{"url":"http://a.test/0"}'),
        )
        job = _empty_job()
        job.results.append({"url": "http://a.test/1"})
        with pytest.raises(WriteRejected, match="outside"):
            append_results(acc, job)


def test_append_visited_raises_outside_txn() -> None:
    with _accumulators() as (acc, _conn):
        job = _empty_job()
        job.visited.add(canonical("http://a.test/"))
        with pytest.raises(WriteRejected, match="outside"):
            append_visited(acc, job)


def test_frontier_resync_raises_outside_txn() -> None:
    with _accumulators() as (acc, _conn):
        _refuses(acc, "_frontier_resync", "job-1")


def test_frontier_write_tail_raises_outside_txn() -> None:
    with _accumulators() as (acc, _conn):
        _refuses(acc, "_frontier_write_tail", "job-1", 0, [{"url": "http://a.test/", "depth": 0}])


def test_reconcile_frontier_raises_outside_txn() -> None:
    with _accumulators() as (acc, _conn):
        job = _empty_job()
        job.frontier_removed.append(canonical("http://a.test/"))
        _refuses(acc, "_reconcile_frontier", job)


def test_a_rolled_back_save_forgets_its_noop_proof() -> None:
    """The no-op proof is a cache of the TABLE, so a rollback must invalidate it.

    Without that, the retry believes the failed transaction's write landed and
    skips it: the table never accepted the rows the live job carries.
    """
    with _accumulators() as (acc, conn):
        job = _empty_job()
        _save(acc, conn, job)
        acc.remember_loaded_frontier(job)
        job.results.append({"url": "http://a.test/1"})

        with _rolled_back_save(acc, conn, job):
            pass

        assert conn.execute('SELECT count(*) FROM "crawl_job_results"').fetchone()[0] == 0
        _save(acc, conn, job)
        assert conn.execute('SELECT count(*) FROM "crawl_job_results"').fetchone()[0] == 1, (
            "the retry must write what the rolled-back attempt never accepted"
        )


def test_a_rolled_back_save_restores_the_marks_it_advanced() -> None:
    """A failed attempt's marks and removal log describe rows it never wrote.

    ``append`` clears the removal log once it lands those deletes, so a rollback
    that kept the clear would drop them silently and the retry would dupe rows.
    """
    with _accumulators() as (acc, conn):
        job = _empty_job()
        seed_frontier(job, frontier(["http://a.test/old"]))
        _save(acc, conn, job)

        seed_frontier(job, frontier(["http://a.test/new"]))
        assert [entry.raw for entry in job.frontier_removed] == ["http://a.test/old"]
        job.visited.add(canonical("http://a.test/seen"))

        with _rolled_back_save(acc, conn, job):
            assert job.visited_mark == 1 and not job.frontier_removed, (
                "the attempt must advance the marks it persists"
            )

        assert job.visited_mark == 0, "a rolled-back attempt's mark claims rows it never wrote"
        assert [entry.raw for entry in job.frontier_removed] == ["http://a.test/old"], (
            "the removal log must survive: the table still holds the row it names"
        )

        _save(acc, conn, job)
        rows = conn.execute('SELECT url FROM "crawl_job_frontier"').fetchall()
        assert [row["url"] for row in rows] == ["http://a.test/new"], (
            "the retry must delete the row the rolled-back attempt already logged"
        )
