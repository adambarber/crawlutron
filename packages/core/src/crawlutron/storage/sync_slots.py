"""The sync-slot rows: one caller's durable in-flight crawls, shared by every worker.

The job store and the standalone coordination store run this SQL over one table, so a
row-backed admit can count slots inside the transaction that inserts the async job row.
"""

from __future__ import annotations

import sqlite3
import threading
import time

from crawlutron.models.quota_count import validated_quota
from crawlutron.storage.ids import new_sync_slot_id
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write

__all__ = [
    "STALENESS_SECONDS",
    "count_active",
    "delete_stale",
    "held_in_write",
    "purge_stale",
    "release",
    "reserve",
]

#: Staleness bound in seconds: a slot older than this is assumed abandoned.
#: Trade-off: a sync crawl running past the bound can be over-admitted once.
STALENESS_SECONDS = 300.0


_HELD_SQL = "SELECT COUNT(*) FROM coordination_sync_slots WHERE caller_id = ? AND reserved_at > ?"


def _count(row: tuple[int] | None) -> int:
    """One COUNT(*) row as an int; an absent row is zero."""
    return 0 if row is None else int(row[0])


def held_in_write(conn: sqlite3.Connection, caller_id: str, stamp: float) -> int:
    """Slots ``caller_id`` holds inside the staleness window, under its write transaction.

    The caller owns the connection's lock and transaction: this read is one term of an
    admit decision, never a standalone check preceding a separate write.
    """
    with in_txn(conn):
        row = conn.execute(_HELD_SQL, (caller_id, stamp - STALENESS_SECONDS)).fetchone()
        return _count(row)


def delete_stale(conn: sqlite3.Connection, cutoff: float) -> None:
    """Delete every slot older than ``cutoff`` under the caller's open transaction."""
    with in_txn(conn):
        conn.execute("DELETE FROM coordination_sync_slots WHERE reserved_at <= ?", (cutoff,))


def reserve(
    conn: sqlite3.Connection,
    lock: threading.RLock,
    caller_id: str,
    *,
    max_concurrency: int,
    already_active: int = 0,
    now: float | None = None,
) -> str | None:
    """Reserve one slot atomically; ``None`` refuses an over-quota admit.

    Count, purge and insert share one ``BEGIN IMMEDIATE``, so SQLite's write lock is
    the cross-process admit mutex.
    """
    bound = validated_quota(max_concurrency)
    if bound == 0:
        return ""
    stamp = time.time() if now is None else now
    slot_id = f"{caller_id}:{new_sync_slot_id()}"
    with lock, txn_write(conn, owner="sync_slots.reserve"):
        delete_stale(conn, stamp - STALENESS_SECONDS)
        if already_active + held_in_write(conn, caller_id, stamp) >= bound:
            return None
        conn.execute(
            "INSERT INTO coordination_sync_slots (caller_id, slot_id, reserved_at) VALUES (?, ?, ?)",
            (caller_id, slot_id, stamp),
        )
        return slot_id


def release(conn: sqlite3.Connection, lock: threading.RLock, caller_id: str, slot_id: str) -> None:
    """Delete one reserved sync slot; the unbounded sentinel reserves nothing."""
    if not slot_id:
        return
    with lock, txn_write(conn, owner="sync_slots.release"):
        conn.execute(
            "DELETE FROM coordination_sync_slots WHERE caller_id = ? AND slot_id = ?",
            (caller_id, slot_id),
        )


def count_active(
    conn: sqlite3.Connection,
    lock: threading.RLock,
    caller_id: str,
    now: float | None = None,
) -> int:
    """Non-stale reserved slots for ``caller_id`` at ``now``."""
    stamp = time.time() if now is None else now
    with lock, txn_read(conn, owner="sync_slots.count_active"):
        row = conn.execute(_HELD_SQL, (caller_id, stamp - STALENESS_SECONDS)).fetchone()
        return _count(row)


def purge_stale(conn: sqlite3.Connection, lock: threading.RLock, cutoff: float) -> int:
    """Delete slots older than ``cutoff``; return the count deleted."""
    statement = "DELETE FROM coordination_sync_slots WHERE reserved_at <= ?"
    with lock, txn_write(conn, owner="sync_slots.purge_stale"):
        return conn.execute(statement, (cutoff,)).rowcount
