"""Durable watch registry: one row per URL to revalidate on a schedule. The store
is mechanical -- the caller makes every decision a row encodes -- and ``due`` is
read-only, so a died sweep leaves the watch due and checks run at-least-once.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from crawlutron.models.content_validators import ContentValidators
from crawlutron.models.watch_state import WatchState
from crawlutron.models.watch_status import WatchStatus
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.storage.coordination_store import CoordinationStore, atwin
from crawlutron.storage.ids import new_watch_id
from crawlutron.storage.job_store_lease import stamp_or_warn
from crawlutron.storage.migrations import StoreSchema
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write
from crawlutron.vocabulary.limits import WATCH_SWEEP_BATCH_SIZE
from crawlutron.vocabulary.taxonomy import (
    CrawlClassification,
    status_for_classification,
)
from safe_url.normalized_url import NormalizedUrl

__all__ = ["WatchStore"]

# The one increment of the refusal counter (#744); a second speller is a second site.
_BUMP_REFUSALS_SQL = "UPDATE watches SET webhook_refusals = webhook_refusals + 1 WHERE watch_id = ?"


class WatchStore(CoordinationStore):
    """SQLite-backed registry of watches. The connection, PRAGMAs, lock, and
    ``close`` are the base's (it needs nothing beyond a path); it owns no policy or
    tier -- a watch arrives already admitted and the row stores text identity.
    """

    schema = StoreSchema.WATCHES

    def __init__(self, db_path: str | Path) -> None:
        super().__init__(db_path)
        # Column-addressed rows: the schema grows by migration, so positional
        # indexing would couple the read path to ALTER ordering.
        self._conn.row_factory = sqlite3.Row

    def _insert_watch(self, state: WatchState, *, limit: int | None) -> int:
        """Insert ``state``; with a limit, only while its owner is still under it."""
        with self._lock:
            with txn_write(self._conn, owner="watch_store.insert"):
                cursor = self._conn.execute(
                    """
                    INSERT INTO watches (
                        watch_id, owner, url, webhook_url, interval_seconds, status,
                        validators, next_check_at, created_at, updated_at
                    ) SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    WHERE ? IS NULL OR (SELECT COUNT(*) FROM watches WHERE owner = ?) < ?
                    """,
                    (
                        state.watch_id,
                        state.owner,
                        state.url,
                        state.webhook_url,
                        state.interval_seconds,
                        state.status,
                        state.validators.model_dump_json(exclude_none=True),
                        state.next_check_at,
                        state.created_at,
                        state.updated_at,
                        limit,
                        state.owner,
                        limit,
                    ),
                )
        return cursor.rowcount

    def create(
        self,
        url: NormalizedUrl,
        /,
        *,
        interval_seconds: int,
        now: float,
        webhook_url: WebhookTarget | None = None,
        owner: str = "",
    ) -> WatchState:
        """Register a watch, scheduled for its first check one interval out. The
        state model gates a non-positive interval; ``owner`` is the anonymity
        bucket ("") or the keyed caller's id.
        """
        state = _new_watch_state(
            url, interval_seconds=interval_seconds, now=now, webhook_url=webhook_url, owner=owner
        )
        self._insert_watch(state, limit=None)
        return state

    def create_within_limit(
        self,
        url: NormalizedUrl,
        /,
        *,
        interval_seconds: int,
        now: float,
        limit: int,
        webhook_url: WebhookTarget | None = None,
        owner: str = "",
    ) -> WatchState | None:
        """Register a watch iff ``owner`` still has room, decided inside the write.

        The count and the insert share one BEGIN IMMEDIATE transaction, so two
        concurrent registrations cannot both pass a count they each read stale.
        """
        state = _new_watch_state(
            url, interval_seconds=interval_seconds, now=now, webhook_url=webhook_url, owner=owner
        )
        return state if self._insert_watch(state, limit=limit) == 1 else None

    def get(self, watch_id: str) -> WatchState | None:
        with self._lock:
            with txn_read(self._conn, owner="watch_store.get"):
                row = self._conn.execute("SELECT * FROM watches WHERE watch_id = ?", (watch_id,)).fetchone()
        return None if row is None else _row_to_state(row)

    def get_for_caller(self, watch_id: str, caller_id: str) -> WatchState | None:
        """The watch iff ``caller_id`` owns it; a foreign row reads the same miss."""
        with self._lock:
            with txn_read(self._conn, owner="watch_store.get_for_caller"):
                row = self._conn.execute(
                    "SELECT * FROM watches WHERE watch_id = ? AND owner = ?",
                    (watch_id, caller_id),
                ).fetchone()
        return None if row is None else _row_to_state(row)

    def list_watches(self) -> list[WatchState]:
        with self._lock:
            with txn_read(self._conn, owner="watch_store.list_watches"):
                rows = self._conn.execute("SELECT * FROM watches ORDER BY created_at, watch_id").fetchall()
        return [_row_to_state(row) for row in rows]

    def list_for_caller(self, caller_id: str) -> list[WatchState]:
        """The caller's own watches; foreign rows are not listed."""
        with self._lock:
            with txn_read(self._conn, owner="watch_store.list_for_caller"):
                rows = self._conn.execute(
                    "SELECT * FROM watches WHERE owner = ? ORDER BY created_at, watch_id", (caller_id,)
                ).fetchall()
        return [_row_to_state(row) for row in rows]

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

    def sweep_batch_size(self) -> int:
        """How many due watches one sweep pass may claim at most: an engine
        constant, never derived from the operator's crawl batch size."""
        return WATCH_SWEEP_BATCH_SIZE

    def delete(self, watch_id: str) -> bool:
        """Remove a watch; ``False`` means no such watch existed."""
        with self._lock:
            with txn_write(self._conn, owner="watch_store.delete"):
                cursor = self._conn.execute("DELETE FROM watches WHERE watch_id = ?", (watch_id,))
        return cursor.rowcount == 1

    def delete_for_caller(self, watch_id: str, caller_id: str) -> bool:
        """Remove ``watch_id`` iff ``caller_id`` owns it; a foreign id deletes nothing."""
        with self._lock:
            with txn_write(self._conn, owner="watch_store.delete_for_caller"):
                cursor = self._conn.execute(
                    "DELETE FROM watches WHERE watch_id = ? AND owner = ?", (watch_id, caller_id)
                )
        return cursor.rowcount == 1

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
        return [_row_to_state(row) for row in rows]

    def claim_due(self, now: float, token: str, *, claim_seconds: float) -> list[WatchState]:
        """Claim at most one sweep tick of due watches; the remainder waits for
        the next tick. CAS losers are skipped, never reworked.
        """
        stale_before = now - claim_seconds
        with self._lock:
            with txn_write(self._conn, owner="watch_store.claim_due"):
                _drop_undatable_claims(self._conn, now, stale_before)
                self._conn.execute(
                    """
                    UPDATE watches SET claimed_by = ?, claimed_at = ?
                    WHERE rowid IN (
                        SELECT rowid FROM watches
                        WHERE status = ? AND next_check_at <= ?
                          AND (claimed_at IS NULL OR claimed_at < ?)
                        ORDER BY next_check_at
                        LIMIT ?
                    )
                    """,
                    (
                        token,
                        now,
                        WatchStatus.ACTIVE,
                        now,
                        stale_before,
                        WATCH_SWEEP_BATCH_SIZE,
                    ),
                )
                rows = self._conn.execute(
                    """
                    SELECT * FROM watches
                    WHERE status = ? AND next_check_at <= ? AND claimed_by = ?
                    ORDER BY next_check_at
                    LIMIT ?
                    """,
                    (WatchStatus.ACTIVE, now, token, WATCH_SWEEP_BATCH_SIZE),
                ).fetchall()
        return [_row_to_state(row) for row in rows]

    def renew_claim(self, watch_id: str, token: str, *, now: float) -> bool:
        """Re-stamp ``claimed_at`` while ``token`` still owns the row: a live
        sweep's lease survives a pass longer than the claim window. ``False``
        means ownership was lost -- the caller must skip the row, never rework it.
        """
        with self._lock:
            with txn_write(self._conn, owner="watch_store.renew_claim"):
                cursor = self._conn.execute(
                    """
                    UPDATE watches SET claimed_at = ?
                    WHERE watch_id = ? AND claimed_by = ? AND status = ?
                    """,
                    (now, watch_id, token, WatchStatus.ACTIVE),
                )
        return cursor.rowcount == 1

    def record_check(
        self,
        watch_id: str,
        *,
        outcome: CrawlClassification,
        now: float,
        next_check_at: float,
        etag: str | None = None,
        last_modified: str | None = None,
        claimed_by: str,
    ) -> bool:
        """Persist a completed check's result and reschedule, only while
        ``claimed_by`` still owns the row: a stale sweeper's late verdict must
        not overwrite the new owner's fresher one. Returns whether it landed.
        """
        status = status_for_classification(outcome)
        modified = status == "success" and outcome != CrawlClassification.not_modified
        error = status not in ("success", "skipped")
        with self._lock:
            with txn_write(self._conn, owner="watch_store.record_check"):
                cursor = self._conn.execute(
                    """
                    UPDATE watches SET
                        last_checked_at = ?,
                        last_outcome = ?,
                        -- a delivered change moves the change clock; nothing else does
                        last_changed_at = CASE WHEN ? THEN ? ELSE last_changed_at END,
                        -- a failure check extends the streak; any other verdict resets it
                        consecutive_failures = CASE WHEN ? THEN consecutive_failures + 1 ELSE 0 END,
                        -- a delivered body replaces the set outright; other verdicts keep it
                        validators = CASE WHEN ? THEN ? ELSE validators END,
                        next_check_at = ?,
                        -- the claim ends with the check: a completed row is unclaimed
                        claimed_at = NULL,
                        updated_at = ?
                    WHERE watch_id = ? AND claimed_by = ?
                    """,
                    (
                        now,
                        outcome,
                        modified,
                        now,
                        error,
                        modified,
                        ContentValidators(
                            etag=etag if modified else None,
                            last_modified=(last_modified if modified else None),
                        ).model_dump_json(exclude_none=True),
                        next_check_at,
                        now,
                        watch_id,
                        claimed_by,
                    ),
                )
        return cursor.rowcount == 1

    def record_webhook_refusal(self, watch_id: str) -> bool:
        """Count one refused webhook re-admission; ``False`` means the row is gone.
        A refused destination is not a check verdict, so the streak is untouched.
        """
        with self._lock, txn_write(self._conn, owner="watch_store.record_webhook_refusal"):
            return self._conn.execute(_BUMP_REFUSALS_SQL, (watch_id,)).rowcount == 1

    def deactivate(
        self,
        watch_id: str,
        *,
        now: float,
        next_check_at: float,
        reason: CrawlClassification = CrawlClassification.site_error,
        claimed_by: str | None = None,
    ) -> None:
        """Stop a watch: terminal status plus a far-out reschedule; the row and
        its history stay readable. ``claimed_by`` narrows the UPDATE to the
        claim's holder -- a stale sweeper's deactivate is a no-op.
        """
        with self._lock:
            with txn_write(self._conn, owner="watch_store.deactivate"):
                # A NULL token makes the first disjunct true, so every row matches;
                # a token narrows the UPDATE to the sweeper that still holds the claim.
                self._conn.execute(
                    """
                    UPDATE watches SET
                        status = ?,
                        last_outcome = ?,
                        next_check_at = ?,
                        -- the claim ends with the check: a completed row is unclaimed
                        claimed_at = NULL,
                        claimed_by = NULL,
                        updated_at = ?
                    WHERE watch_id = ?
                      AND (? IS NULL OR claimed_by = ?)
                    """,
                    (
                        WatchStatus.DEACTIVATED,
                        reason,
                        next_check_at,
                        now,
                        watch_id,
                        claimed_by,
                        claimed_by,
                    ),
                )

    # One ``atwin`` twin per operation: the signature is declared once, by the
    # sync method, and an async caller never holds the loop while the lock is.

    acreate = atwin(create)
    acreate_within_limit = atwin(create_within_limit)
    arecord_check = atwin(record_check)
    arecord_webhook_refusal = atwin(record_webhook_refusal)
    aclaim_due = atwin(claim_due)
    arenew_claim = atwin(renew_claim)
    adeactivate = atwin(deactivate)
    aget = atwin(get)
    aget_for_caller = atwin(get_for_caller)
    alist_watches = atwin(list_watches)
    alist_for_caller = atwin(list_for_caller)
    acount_for_owner = atwin(count_for_owner)
    adelete = atwin(delete)
    adelete_for_caller = atwin(delete_for_caller)
    adue = atwin(due)


def _drop_undatable_claims(conn: sqlite3.Connection, now: float, stale_before: float) -> None:
    """Clear a due claim whose stamp is no date: SQL sorts infinity and text after every instant."""
    with in_txn(conn):
        rows = conn.execute(
            "SELECT rowid, claimed_at FROM watches "
            "WHERE status = ? AND next_check_at <= ? AND claimed_at IS NOT NULL AND claimed_at >= ?",
            (WatchStatus.ACTIVE, now, stale_before),
        ).fetchall()
        for rowid, claimed_at in rows:
            if stamp_or_warn(claimed_at, field="claimed_at") is not None:
                continue
            conn.execute("UPDATE watches SET claimed_at = NULL, claimed_by = NULL WHERE rowid = ?", (rowid,))


def _new_watch_state(
    url: NormalizedUrl,
    *,
    interval_seconds: int,
    now: float,
    webhook_url: WebhookTarget | None,
    owner: str,
) -> WatchState:
    """The row a registration writes, scheduled one interval out."""
    return WatchState(
        watch_id=new_watch_id(),
        owner=owner,
        url=url.raw,
        webhook_url=None if webhook_url is None else webhook_url.delivery_url(),
        interval_seconds=interval_seconds,
        next_check_at=now + interval_seconds,
        created_at=now,
        updated_at=now,
    )


def _row_to_state(row: sqlite3.Row) -> WatchState:
    """Named-value construction: a missing column is an error, not a default."""
    return WatchState(
        watch_id=row["watch_id"],
        owner=row["owner"],
        url=row["url"],
        webhook_url=row["webhook_url"],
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
