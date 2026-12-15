"""The three terms one admit decision computes inside its own write transaction.

A live request is a job row (async) or a slot row (sync); one owner keeps both doors on one
sum and one staleness rule (#2258).
"""

from __future__ import annotations

import sqlite3

from crawlutron.service.errors import QuotaRefusal
from crawlutron.storage.job_store_collections import JobStatus
from crawlutron.storage.safe_db import in_txn, txn_read

__all__ = [
    "STALENESS_SECONDS",
    "counted_slots",
    "held_slots",
    "live_rows",
    "purge_stale",
    "require_capacity",
]

#: Staleness bound in seconds: a slot older than this is assumed abandoned. A sync crawl
#: running past the bound can be over-admitted once; the durable row is the async door's.
STALENESS_SECONDS = 300.0

_HAS_TABLE_SQL = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
_LIVE_ROWS_SQL = (
    "SELECT COUNT(*) FROM crawl_jobs WHERE owner = ? AND status IN (?, ?)"
    " AND deleted_at IS NULL AND job_id != ?"
)
_HELD_SLOTS_SQL = "SELECT COUNT(*) FROM coordination_sync_slots WHERE caller_id = ? AND reserved_at > ?"
_PURGE_SQL = "DELETE FROM coordination_sync_slots WHERE reserved_at <= ?"
_STALE_COUNT_SQL = "SELECT COUNT(*) FROM coordination_sync_slots WHERE reserved_at <= ?"


def _count(row: tuple[int] | None) -> int:
    return 0 if row is None else int(row[0])


def live_rows(conn: sqlite3.Connection, owner: str, *, exclude_job_id: str = "") -> int:
    """The caller's durable non-terminal rows, on the caller's write transaction.

    ``exclude_job_id`` leaves out the row the pending upsert owns, so a replayed create
    cannot be refused by the row it would only rewrite.
    """
    with in_txn(conn):
        if conn.execute(_HAS_TABLE_SQL, ("crawl_jobs",)).fetchone() is None:
            return 0
        return _count(
            conn.execute(
                _LIVE_ROWS_SQL,
                (owner, JobStatus.PENDING.value, JobStatus.RUNNING.value, exclude_job_id),
            ).fetchone()
        )


def held_slots(conn: sqlite3.Connection, owner: str, stamp: float) -> int:
    """The caller's slots inside the staleness window, on the caller's write transaction."""
    with in_txn(conn):
        return _count(conn.execute(_HELD_SLOTS_SQL, (owner, stamp - STALENESS_SECONDS)).fetchone())


def counted_slots(conn: sqlite3.Connection, owner: str, stamp: float) -> int:
    """The same count through the read door, for metering outside any write."""
    with txn_read(conn, owner="quota_terms.counted_slots"):
        return _count(conn.execute(_HELD_SLOTS_SQL, (owner, stamp - STALENESS_SECONDS)).fetchone())


def purge_stale(conn: sqlite3.Connection, cutoff: float) -> int:
    """Delete every slot older than ``cutoff``; return how many were deleted."""
    with in_txn(conn):
        stale = _count(conn.execute(_STALE_COUNT_SQL, (cutoff,)).fetchone())
        conn.execute(_PURGE_SQL, (cutoff,))
    return stale


def require_capacity(
    conn: sqlite3.Connection,
    owner: str,
    bound: int,
    stamp: float,
    *,
    exclude_job_id: str = "",
) -> int:
    """Purge stale slots, then refuse when the caller's live rows and slots fill ``bound``.

    Every term is read on the caller's open write transaction, so no door may decide on a
    count it read before taking the lock.
    """
    if bound <= 0:
        return 0
    with in_txn(conn):
        purge_stale(conn, stamp - STALENESS_SECONDS)
        held = live_rows(conn, owner, exclude_job_id=exclude_job_id) + held_slots(conn, owner, stamp)
    if held >= bound:
        raise QuotaRefusal(limit=bound, requested=held)
    return held
