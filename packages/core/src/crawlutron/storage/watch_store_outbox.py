"""Delivery outbox store mixin: claim, delete, and backoff durable webhook rows.

A mixin WatchStore inherits; it borrows the connection and the process lock and
never owns the watch-row lifecycle.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass

from crawlutron.storage.coordination_store import atwin
from crawlutron.storage.safe_db import txn_write
from crawlutron.vocabulary.limits import WATCH_SWEEP_BATCH_SIZE

__all__ = ["WatchDeliveryRow"]

# One sweep tick of due deliveries may be claimed at most; the remainder waits.
_DELIVERY_CLAIM_BATCH = WATCH_SWEEP_BATCH_SIZE


@dataclass(frozen=True)
class WatchDeliveryRow:
    """One durable outbox row, exactly as the watch_deliveries table stores it."""

    delivery_id: str
    watch_id: str | None
    kind: str
    outcome: str
    state: str
    checked_at: float
    attempts: int
    backoff: float
    claim_token: str | None
    claim_at: float | None
    next_attempt: float | None
    last_error: str
    created_at: float
    updated_at: float


class _WatchDeliveryOutbox:
    """Delivery outbox methods: claim, delete, and backoff durable webhook rows."""

    _conn: sqlite3.Connection
    _lock: threading.RLock

    def claim_due_deliveries(self, now: float, token: str, *, claim_seconds: float) -> list[WatchDeliveryRow]:
        """Claim at most one sweep tick of due ready deliveries for this drainer."""
        stale_before = now - claim_seconds
        with self._lock, txn_write(self._conn, owner="watch_store.claim_due_deliveries"):
            self._conn.execute(
                """
                UPDATE watch_deliveries SET claim_token = ?, claim_at = ?
                WHERE rowid IN (
                    SELECT rowid FROM watch_deliveries
                    WHERE state = ? AND next_attempt <= ? AND (claim_at IS NULL OR claim_at < ?)
                    ORDER BY next_attempt LIMIT ?
                )
                """,
                (token, now, "ready", now, stale_before, _DELIVERY_CLAIM_BATCH),
            )
            rows = self._conn.execute(
                """
                SELECT delivery_id, watch_id, kind, outcome, state, checked_at, attempts, backoff,
                       claim_token, claim_at, next_attempt, last_error, created_at, updated_at
                FROM watch_deliveries WHERE state = ? AND claim_token = ? ORDER BY next_attempt
                """,
                ("ready", token),
            ).fetchall()
        return [WatchDeliveryRow(*row) for row in rows]

    def delete_delivery(self, delivery_id: str, claim_token: str) -> bool:
        """Delete one terminal delivery row iff this drainer still claims it."""
        with self._lock, txn_write(self._conn, owner="watch_store.delete_delivery"):
            return (
                self._conn.execute(
                    "DELETE FROM watch_deliveries WHERE delivery_id = ? AND claim_token = ?",
                    (delivery_id, claim_token),
                ).rowcount
                == 1
            )

    def update_delivery_backoff(
        self,
        delivery_id: str,
        claim_token: str,
        *,
        attempts: int,
        backoff: float,
        next_attempt: float,
        last_error: str,
    ) -> bool:
        """Re-schedule one retryable delivery and return it to ready (unclaimed)."""
        with self._lock, txn_write(self._conn, owner="watch_store.update_delivery_backoff"):
            return (
                self._conn.execute(
                    """
                    UPDATE watch_deliveries SET
                        attempts = ?, backoff = ?, next_attempt = ?, last_error = ?,
                        state = ?, claim_token = NULL, claim_at = NULL
                    WHERE delivery_id = ? AND claim_token = ?
                    """,
                    (
                        attempts,
                        backoff,
                        next_attempt,
                        last_error,
                        "ready",
                        delivery_id,
                        claim_token,
                    ),
                ).rowcount
                == 1
            )

    aclaim_due_deliveries = atwin(claim_due_deliveries)
    adelete_delivery = atwin(delete_delivery)
    aupdate_delivery_backoff = atwin(update_delivery_backoff)
