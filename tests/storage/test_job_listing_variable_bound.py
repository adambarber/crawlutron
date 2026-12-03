"""Listing and startup recovery must survive a job table past the SQL variable limit.

The listing once built one bind parameter per page id, so a table wider than
``SQLITE_LIMIT_VARIABLE_NUMBER`` made every read, and boot recovery, throw.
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


@pytest.fixture(scope="module")
def overflow_store(tmp_path_factory) -> Iterator[JobStore]:
    """One past-the-limit table, seeded by ``executemany`` rather than the public door.

    Driving this many jobs through create/save would dominate the test's wall
    time; the assertions below are read-only, so a direct seed is honest.
    """
    store = make_job_store(tmp_path_factory.mktemp("overflow") / "jobs.db")
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.executemany(
            "INSERT INTO crawl_jobs"
            " (job_id, kind, root_url, policy, status, created_at, updated_at, owner)"
            " VALUES (?, 'whole_site', 'http://example.com/', '{}', 'completed', ?, ?, '')",
            [(f"job-{i:06d}", float(i), float(i)) for i in range(OVERFLOW_ROWS)],
        )
        conn.commit()
    yield store
    store.close()


def test_a_table_past_the_variable_limit_lists_pages_and_recovers(overflow_store: JobStore) -> None:
    """Every listing shape answers with a bounded parameter count, however wide."""
    assert len(overflow_store.list_jobs()) == OVERFLOW_ROWS, "the unbounded listing returns every row"

    page = overflow_store.list_jobs(limit=10)
    expected_first = [f"job-{i:06d}" for i in range(OVERFLOW_ROWS - 1, OVERFLOW_ROWS - 11, -1)]
    assert [row["job_id"] for row in page] == expected_first, "LIMIT is the newest page"

    deep = overflow_store.list_jobs(limit=3, offset=OVERFLOW_ROWS - 3)
    assert [row["job_id"] for row in deep] == ["job-000002", "job-000001", "job-000000"], (
        "a deep OFFSET is the oldest page"
    )

    def unexpected_start(*_args: object) -> asyncio.Task[None]:
        raise AssertionError("no completed row is resumable work")

    async def run_recovery() -> int:
        return await recover_and_start_pending_jobs(
            overflow_store, CrawlerSettings.from_mapping({}), asyncio.Event(), unexpected_start
        )

    assert asyncio.run(run_recovery()) == 0, "startup recovery reads the whole table"
