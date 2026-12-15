"""The sync-slot rows: one caller's durable in-flight crawls, shared by every worker.

Both admit doors decide through ``quota_terms``, so a slot insert and a row insert count the
same sum inside one write transaction (#2258).
"""

from __future__ import annotations

import sqlite3
import threading
import time

from crawlutron.models.quota_count import validated_quota
from crawlutron.storage import quota_terms
from crawlutron.storage.ids import new_sync_slot_id
from crawlutron.storage.safe_db import txn_write

__all__ = ["count_active", "new_slot_id", "purge_stale", "release", "reserve"]

_INSERT_SQL = (
    "INSERT OR IGNORE INTO coordination_sync_slots (caller_id, slot_id, reserved_at) VALUES (?, ?, ?)"
)


def new_slot_id(caller_id: str) -> str:
    """Mint a slot id before the durable write, so a cancellation can still name it."""
    return f"{caller_id}:{new_sync_slot_id()}"


def reserve(
    conn: sqlite3.Connection,
    lock: threading.RLock,
    caller_id: str,
    *,
    max_concurrency: int,
    slot_id: str | None = None,
    now: float | None = None,
) -> str:
    """Reserve one slot atomically; raises ``QuotaRefusal`` when the bound is already full.

    Count, purge and insert share one ``BEGIN IMMEDIATE``. A caller-minted id makes the
    insert idempotent, so a retried reservation reuses its slot (#1964).
    """
    bound = validated_quota(max_concurrency)
    if bound == 0:
        return ""
    stamp = time.time() if now is None else now
    reserved = slot_id if slot_id is not None else new_slot_id(caller_id)
    with lock, txn_write(conn, owner="sync_slots.reserve"):
        quota_terms.require_capacity(conn, caller_id, bound, stamp)
        conn.execute(_INSERT_SQL, (caller_id, reserved, stamp))
    return reserved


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
    with lock:
        return quota_terms.counted_slots(conn, caller_id, stamp)


def purge_stale(conn: sqlite3.Connection, lock: threading.RLock, cutoff: float) -> int:
    """Delete slots older than ``cutoff``; return the count deleted."""
    with lock, txn_write(conn, owner="sync_slots.purge_stale"):
        return quota_terms.purge_stale(conn, cutoff)
