"""The row-backed admit: one transaction counts a caller's rows and slots, then inserts.

An async accept is its durable non-terminal row and a sync crawl is its slot; counting
both inside the insert's own ``BEGIN IMMEDIATE`` counts each request exactly once.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from crawlutron.models.quota_count import validated_quota
from crawlutron.service.errors import QuotaRefusal
from crawlutron.storage import sync_slots
from crawlutron.storage.job_store_collections import JobStatus
from crawlutron.storage.safe_db import in_txn

__all__ = ["RowAdmission", "active_rows", "admit_row"]

_LIVE_ROWS_SQL = "SELECT COUNT(*) FROM crawl_jobs WHERE owner = ? AND status IN (?, ?) AND deleted_at IS NULL"


@dataclass(frozen=True)
class RowAdmission:
    """The concurrency bound a durable row insert must satisfy in its own transaction."""

    max_concurrency: int


def active_rows(conn: sqlite3.Connection, owner: str) -> int:
    """Non-terminal, undeleted rows ``owner`` holds: the async half of one quota."""
    with in_txn(conn):
        row = conn.execute(
            _LIVE_ROWS_SQL, (owner, JobStatus.PENDING.value, JobStatus.RUNNING.value)
        ).fetchone()
    return 0 if row is None else int(row[0])


def admit_row(
    conn: sqlite3.Connection,
    *,
    owner: str,
    max_concurrency: int,
    now: float | None = None,
) -> None:
    """Refuse when ``owner``'s live rows plus its sync slots fill the bound.

    Called inside the insert's ``BEGIN IMMEDIATE``: the transaction that counts also
    writes the row, so no window is left between the check and the insert.
    """
    bound = validated_quota(max_concurrency)
    if bound == 0:
        return
    stamp = time.time() if now is None else now
    sync_slots.delete_stale(conn, stamp - sync_slots.STALENESS_SECONDS)
    held = active_rows(conn, owner) + sync_slots.held_in_write(conn, owner, stamp)
    if held >= bound:
        raise QuotaRefusal(limit=bound, requested=held)
