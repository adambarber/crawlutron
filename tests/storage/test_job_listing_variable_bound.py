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
from crawlutron.storage.job_store import JobStatus, JobStore
from crawlutron.storage.job_store_read import JobStatusView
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


def _unexpected_start(*_args: object) -> asyncio.Task[None]:
    raise AssertionError("no completed row is resumable work")


def _recover(store: JobStore) -> int:
    """Run boot recovery against ``store`` and return what it started."""

    async def run() -> int:
        return await recover_and_start_pending_jobs(
            store, CrawlerSettings.from_mapping({}), asyncio.Event(), _unexpected_start
        )

    return asyncio.run(run())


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

    assert _recover(overflow_store) == 0, "startup recovery filters in SQL, not by paging"


def test_a_status_filtered_listing_returns_only_that_status(overflow_store: JobStore) -> None:
    """The filter is the SQL predicate, so the caller never materializes the rest."""
    assert overflow_store.list_jobs(statuses=(JobStatus.RUNNING.value,)) == []
    completed = overflow_store.list_jobs(statuses=(JobStatus.COMPLETED.value,))
    assert len(completed) == OVERFLOW_ROWS
    assert {row["status"] for row in completed} == {JobStatus.COMPLETED.value}


def test_boot_recovery_reads_only_rows_it_can_act_on(overflow_store: JobStore, monkeypatch) -> None:
    """Two filtered reads on a 33k-row table: no terminal row is ever materialized."""
    reads: list[tuple[str, ...]] = []

    async def _record(*, statuses: tuple[str, ...], **_kwargs: object) -> list[JobStatusView]:
        # A status kwarg is mandatory here, so an unfiltered read fails loudly
        # instead of quietly materializing the whole table.
        reads.append(statuses)
        return await type(overflow_store).alist_jobs(overflow_store, statuses=statuses)

    monkeypatch.setattr(overflow_store, "alist_jobs", _record)

    assert _recover(overflow_store) == 0, "boot recovery starts nothing on a terminal-only table"

    assert reads == [(JobStatus.RUNNING.value,), (JobStatus.PENDING.value,)], (
        "one status-filtered read per recovery phase"
    )
