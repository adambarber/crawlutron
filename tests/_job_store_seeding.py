"""Seeded job-store fixture helpers for tests: rows, frontiers, snapshots."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from crawlutron.storage.job_store import CrawlJobState, FrontierEntry, JobStore
from tests._policy_factories import canonical


def loaded_job(store: JobStore, job_id: str) -> CrawlJobState:
    """``store.load(job_id)``, asserted present.

    Call sites read back a row they just created; asserting at the seam yields
    a message naming the job, not an ``AttributeError`` on ``None``."""
    job = store.load(job_id)
    assert job is not None, f"job {job_id!r} has no row in the store after it was written"
    return job


def frontier(urls: list[str], depth: int = 0) -> list[FrontierEntry]:
    """``urls`` as frontier entries at ``depth``.

    A raw string survives only while the element-type sniff runs; reading
    ``entry.url`` off one raises. Built through the real dataclass."""
    return [FrontierEntry(url=canonical(url), depth=depth) for url in urls]


def seed_frontier(job: CrawlJobState, entries: list[FrontierEntry]) -> None:
    """Wholesale frontier replacement with the removal log kept honest (#547).

    The store persists the queue delta-only: a replacement logs every old row
    for deletion and re-lands the whole new list in order."""
    job.frontier_removed.extend(entry.url for entry in job.frontier)
    job.frontier_mark = 0
    job.frontier = entries


def stored_frontier(store: JobStore, job_id: str) -> list[str]:
    """The persisted queue's urls in pos order, read off its own connection.

    A read that must not go through the accumulators' caching: the assertion is
    about the table, so it opens the file rather than trusting the live list."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        return [
            row[0]
            for row in conn.execute(
                'SELECT url FROM "crawl_job_frontier" WHERE job_id = ? ORDER BY pos', (job_id,)
            )
        ]
