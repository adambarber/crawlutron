"""Listing and startup recovery must survive a job table past the SQL variable limit.

The listing once built one bind parameter per page id, so a table wider than
``SQLITE_LIMIT_VARIABLE_NUMBER`` made every read (and boot recovery) throw.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest

from crawlutron.config.settings import CrawlerSettings
from crawlutron.service.job_recovery import recover_and_start_pending_jobs
from crawlutron.storage.job_store import JobStore
from tests._policy_factories import job_store as make_job_store

#: Comfortably past SQLITE_LIMIT_VARIABLE_NUMBER (32,766 on this build), the
#: width at which the one-placeholder-per-row IN (...) list threw.
OVERFLOW_ROWS = 33_000


def _seeded_store(db_dir) -> JobStore:
    """A store whose row count is past the bind-parameter limit.

    Rows go in by ``executemany``: driving this many jobs through the public
    create/save path would dominate the test's wall time.
    """
    store = make_job_store(db_dir / "jobs.db")
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.executemany(
            "INSERT INTO crawl_jobs"
            " (job_id, kind, root_url, policy, status, created_at, updated_at, owner)"
            " VALUES (?, 'whole_site', 'http://example.com/', '{}', 'completed', ?, ?, '')",
            [(f"job-{i:06d}", float(i), float(i)) for i in range(OVERFLOW_ROWS)],
        )
        conn.commit()
    return store


@pytest.fixture(scope="module")
def overflow_store(tmp_path_factory) -> Iterator[JobStore]:
    """One past-the-limit table shared by the read-only listing tests."""
    store = _seeded_store(tmp_path_factory.mktemp("overflow"))
    yield store
    store.close()


def test_the_full_listing_returns_every_row_past_the_variable_limit(overflow_store: JobStore) -> None:
    """An unbounded listing still answers, with a constant parameter count."""
    assert len(overflow_store.list_jobs()) == OVERFLOW_ROWS


def test_a_limited_page_past_the_variable_limit_is_the_newest_rows(overflow_store: JobStore) -> None:
    """LIMIT binds at the scan; the page is the newest ten by created_at."""
    page = overflow_store.list_jobs(limit=10)
    expected = [f"job-{i:06d}" for i in range(OVERFLOW_ROWS - 1, OVERFLOW_ROWS - 11, -1)]
    assert [row["job_id"] for row in page] == expected


def test_a_deep_offset_past_the_variable_limit_is_the_oldest_page(overflow_store: JobStore) -> None:
    """A page near the end of a huge table is still the same statement."""
    page = overflow_store.list_jobs(limit=3, offset=OVERFLOW_ROWS - 3)
    assert [row["job_id"] for row in page] == ["job-000002", "job-000001", "job-000000"]


def test_startup_recovery_reads_a_table_past_the_variable_limit(tmp_path) -> None:
    """Boot recovery lists the whole table, so it must survive the same width."""
    store = _seeded_store(tmp_path)

    def unexpected_start(*_args: object) -> asyncio.Task[None]:
        raise AssertionError("no completed row is resumable work")

    async def run_recovery() -> int:
        return await recover_and_start_pending_jobs(
            store, CrawlerSettings.from_mapping({}), asyncio.Event(), unexpected_start
        )

    try:
        assert asyncio.run(run_recovery()) == 0
    finally:
        store.close()
