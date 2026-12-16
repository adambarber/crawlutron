"""The read half of the watch store: one row becomes one state, owner-scoped.

A mixin ``WatchStore`` inherits; it borrows the connection, the process lock and
the webhook vault rather than owning any of them.
"""

from __future__ import annotations

import sqlite3
import threading

from crawlutron.models.content_validators import ContentValidators
from crawlutron.models.watch_state import WatchState
from crawlutron.models.watch_status import WatchStatus
from crawlutron.storage.coordination_store import atwin
from crawlutron.storage.safe_db import txn_read
from crawlutron.storage.watch_webhook_vault import WebhookTargetVault
from crawlutron.vocabulary.limits import WATCH_SWEEP_BATCH_SIZE
from crawlutron.vocabulary.taxonomy import CrawlClassification

__all__ = ["WatchReads"]


class WatchReads:
    """Every row-reading operation of the watch registry."""

    _conn: sqlite3.Connection
    _lock: threading.RLock
    _webhooks: WebhookTargetVault

    def _row_to_state(self, row: sqlite3.Row) -> WatchState:
        """Named-value construction: a missing column is an error, not a default."""
        watch_id = str(row["watch_id"])
        return WatchState(
            watch_id=watch_id,
            owner=row["owner"],
            url=row["url"],
            webhook_url=self._webhooks.unseal(watch_id, row["webhook_url"]),
            interval_seconds=row["interval_seconds"],
            status=WatchStatus(row["status"]),
            validators=ContentValidators.model_validate_json(row["validators"]),
            next_check_at=row["next_check_at"],
            last_checked_at=row["last_checked_at"],
            last_outcome=CrawlClassification(row["last_outcome"]) if row["last_outcome"] else None,
            last_changed_at=row["last_changed_at"],
            consecutive_failures=row["consecutive_failures"],
            webhook_refusals=row["webhook_refusals"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get(self, watch_id: str) -> WatchState | None:
        with self._lock:
            with txn_read(self._conn, owner="watch_store.get"):
                row = self._conn.execute("SELECT * FROM watches WHERE watch_id = ?", (watch_id,)).fetchone()
        return None if row is None else self._row_to_state(row)

    def get_for_caller(self, watch_id: str, caller_id: str) -> WatchState | None:
        """The watch iff ``caller_id`` owns it; a foreign row reads the same miss."""
        with self._lock:
            with txn_read(self._conn, owner="watch_store.get_for_caller"):
                row = self._conn.execute(
                    "SELECT * FROM watches WHERE watch_id = ? AND owner = ?",
                    (watch_id, caller_id),
                ).fetchone()
        return None if row is None else self._row_to_state(row)

    def list_watches(self) -> list[WatchState]:
        with self._lock:
            with txn_read(self._conn, owner="watch_store.list_watches"):
                rows = self._conn.execute("SELECT * FROM watches ORDER BY created_at, watch_id").fetchall()
        return [self._row_to_state(row) for row in rows]

    def list_for_caller(self, caller_id: str) -> list[WatchState]:
        """The caller's own watches; foreign rows are not listed."""
        with self._lock:
            with txn_read(self._conn, owner="watch_store.list_for_caller"):
                rows = self._conn.execute(
                    "SELECT * FROM watches WHERE owner = ? ORDER BY created_at, watch_id", (caller_id,)
                ).fetchall()
        return [self._row_to_state(row) for row in rows]

    def count_for_owner(self, owner: str) -> int:
        """How many watches ``owner`` has registered; the per-caller cap reads it.
        Deactivated rows are not counted: the sweep can never run them."""
        with self._lock:
            with txn_read(self._conn, owner="watch_store.count_for_owner"):
                row = self._conn.execute(
                    "SELECT count(*) FROM watches WHERE owner = ? AND status = ?",
                    (owner, WatchStatus.ACTIVE),
                ).fetchone()
        return int(row[0])

    def due(self, now: float) -> list[WatchState]:
        """Active watches whose next check is at or before ``now``, earliest first,
        capped at one sweep tick so a single pass cannot materialize the whole table.
        """
        with self._lock:
            with txn_read(self._conn, owner="watch_store.due"):
                rows = self._conn.execute(
                    """
                    SELECT * FROM watches
                    WHERE status = ? AND next_check_at <= ?
                    ORDER BY next_check_at
                    LIMIT ?
                    """,
                    (WatchStatus.ACTIVE, now, WATCH_SWEEP_BATCH_SIZE),
                ).fetchall()
        return [self._row_to_state(row) for row in rows]

    aget = atwin(get)
    aget_for_caller = atwin(get_for_caller)
    alist_watches = atwin(list_watches)
    alist_for_caller = atwin(list_for_caller)
    acount_for_owner = atwin(count_for_owner)
    adue = atwin(due)
