"""Durable watch registry: one row per URL to revalidate on a schedule. The store
is mechanical -- the caller makes every decision a row encodes -- and ``due`` is
read-only, so a died sweep leaves the watch due and checks run at-least-once.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from crawlutron.models.content_validators import ContentValidators
from crawlutron.models.watch_state import WatchState
from crawlutron.models.watch_status import WatchStatus
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.storage.coordination_store import CoordinationStore, atwin
from crawlutron.storage.ids import new_handle_hex, new_watch_id
from crawlutron.storage.job_store_lease import stamp_or_warn
from crawlutron.storage.migrations import StoreSchema
from crawlutron.storage.safe_db import in_txn, txn_write
from crawlutron.storage.watch_store_reads import WatchReads
from crawlutron.storage.watch_webhook_vault import WebhookTargetVault
from crawlutron.vocabulary.limits import WATCH_SWEEP_BATCH_SIZE
from crawlutron.vocabulary.taxonomy import (
    CrawlClassification,
    status_for_classification,
)
from safe_url.normalized_url import NormalizedUrl

__all__ = ["WatchStore", "WatchDeliveryRow"]

# The one increment of the refusal counter (#744); a second speller is a second site.
_BUMP_REFUSALS_SQL = "UPDATE watches SET webhook_refusals = webhook_refusals + 1 WHERE watch_id = ?"

# One sweep tick of due deliveries may be claimed at most; the remainder waits.
_DELIVERY_CLAIM_BATCH = WATCH_SWEEP_BATCH_SIZE

# Insert one outbox row inside record_check's transaction: all-or-none with the
# rescheduled watch row. state=ready so the drain claims it; kind=success because
# record_check only lands a delivery row for a delivered (changed) verdict.
_INSERT_DELIVERY_SQL = """
INSERT INTO watch_deliveries (
    delivery_id, watch_id, kind, state, checked_at, attempts, backoff,
    claim_token, claim_at, next_attempt, last_error, created_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

# Deleting a watch drops its pending outbox rows in the same transaction -- a
# removed watch must never leak a delivery the drain could still fire.
_DELETE_PENDING_DELIVERIES_SQL = "DELETE FROM watch_deliveries WHERE watch_id = ?"


@dataclass(frozen=True)
class WatchDeliveryRow:
    """One durable outbox row, exactly as the watch_deliveries table stores it."""

    delivery_id: str
    watch_id: str | None
    kind: str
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


class WatchStore(WatchReads, CoordinationStore):
    """SQLite-backed registry of watches. The connection, PRAGMAs, lock, and
    ``close`` are the base's (it needs nothing beyond a path); it owns no policy or
    tier -- a watch arrives already admitted and the row stores text identity.
    """

    schema = StoreSchema.WATCHES

    def __init__(self, db_path: str | Path, *, encryption_key: str = "") -> None:
        super().__init__(db_path)
        # Column-addressed rows: the schema grows by migration, so positional
        # indexing would couple the read path to ALTER ordering.
        self._conn.row_factory = sqlite3.Row
        self._webhooks = WebhookTargetVault(self._conn, self._lock, encryption_key)

    @property
    def last_read_rejection(self) -> str | None:
        """Why the last webhook target read yielded nothing, when it did."""
        return self._webhooks.last_read_rejection

    @property
    def rejected_reads(self) -> dict[str, int]:
        """Per-reason counts of webhook target reads that yielded nothing."""
        return self._webhooks.rejected_reads

    def migrate_plaintext_webhooks(self) -> int:
        """Encrypt every plaintext target once and seal the era; see the vault."""
        return self._webhooks.migrate()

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
                        self._webhooks.seal(state.watch_id, state.webhook_url),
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

    def sweep_batch_size(self) -> int:
        """How many due watches one sweep pass may claim at most: an engine
        constant, never derived from the operator's crawl batch size."""
        return WATCH_SWEEP_BATCH_SIZE

    def delete(self, watch_id: str) -> bool:
        """Remove a watch; ``False`` means no such watch existed. Pending
        outbox rows for the watch are dropped in the same transaction.
        """
        with self._lock:
            with txn_write(self._conn, owner="watch_store.delete"):
                self._conn.execute(_DELETE_PENDING_DELIVERIES_SQL, (watch_id,))
                cursor = self._conn.execute("DELETE FROM watches WHERE watch_id = ?", (watch_id,))
        return cursor.rowcount == 1

    def delete_for_caller(self, watch_id: str, caller_id: str) -> bool:
        """Remove ``watch_id`` iff ``caller_id`` owns it; a foreign id deletes
        nothing. Pending outbox rows are dropped in the same transaction.
        """
        with self._lock:
            with txn_write(self._conn, owner="watch_store.delete_for_caller"):
                self._conn.execute(_DELETE_PENDING_DELIVERIES_SQL, (watch_id,))
                cursor = self._conn.execute(
                    "DELETE FROM watches WHERE watch_id = ? AND owner = ?", (watch_id, caller_id)
                )
        return cursor.rowcount == 1

    def claim_due_deliveries(self, now: float, token: str, *, claim_seconds: float) -> list[WatchDeliveryRow]:
        """Claim at most one sweep tick of due ready deliveries; CAS losers are
        skipped, never double-claimed. Returns rows this drainer now owns."""
        stale_before = now - claim_seconds
        with self._lock:
            with txn_write(self._conn, owner="watch_store.claim_due_deliveries"):
                self._conn.execute(
                    """
                    UPDATE watch_deliveries SET claim_token = ?, claim_at = ?
                    WHERE rowid IN (
                        SELECT rowid FROM watch_deliveries
                        WHERE state = ? AND next_attempt <= ?
                          AND (claim_at IS NULL OR claim_at < ?)
                        ORDER BY next_attempt
                        LIMIT ?
                    )
                    """,
                    (token, now, "ready", now, stale_before, _DELIVERY_CLAIM_BATCH),
                )
                rows = self._conn.execute(
                    """
                    SELECT delivery_id, watch_id, kind, state, checked_at, attempts, backoff,
                           claim_token, claim_at, next_attempt, last_error, created_at, updated_at
                    FROM watch_deliveries
                    WHERE state = ? AND claim_token = ?
                    ORDER BY next_attempt
                    """,
                    ("ready", token),
                ).fetchall()
        return [WatchDeliveryRow(*row) for row in rows]

    def delete_delivery(self, delivery_id: str, claim_token: str) -> bool:
        """Delete one terminal delivery row iff this drainer still claims it."""
        with self._lock:
            with txn_write(self._conn, owner="watch_store.delete_delivery"):
                cursor = self._conn.execute(
                    "DELETE FROM watch_deliveries WHERE delivery_id = ? AND claim_token = ?",
                    (delivery_id, claim_token),
                )
        return cursor.rowcount == 1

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
        """Re-schedule one retryable delivery: bump attempts/backoff, set the next
        attempt, return the row to ready (unclaimed) so another drainer can claim
        it once its backoff expires."""
        with self._lock:
            with txn_write(self._conn, owner="watch_store.update_delivery_backoff"):
                cursor = self._conn.execute(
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
                )
        return cursor.rowcount == 1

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
        return [self._row_to_state(row) for row in rows]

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
        webhook_target: WebhookTarget | None = None,
    ) -> bool:
        """Persist a completed check's result and reschedule, only while
        ``claimed_by`` still owns the row: a stale sweeper's late verdict must
        not overwrite the new owner's fresher one. Returns whether it landed.

        When the verdict delivered a change (success, not not_modified) and names
        an admitted webhook target, one outbox row is inserted in this same
        transaction -- the watch row and its delivery row land together or not at
        all. The row waits ready for the drain to claim and POST.
        """
        status = status_for_classification(outcome)
        modified = status == "success" and outcome != CrawlClassification.not_modified
        error = status not in ("success", "skipped")
        delivery_id = None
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
                landed = cursor.rowcount == 1
                if landed and modified and webhook_target is not None:
                    delivery_id = new_handle_hex()
                    self._conn.execute(
                        _INSERT_DELIVERY_SQL,
                        (
                            delivery_id,
                            watch_id,
                            "success",
                            "ready",
                            now,
                            0,
                            0.0,
                            None,
                            None,
                            now,
                            "",
                            now,
                            now,
                        ),
                    )
        return landed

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
    adelete = atwin(delete)
    adelete_for_caller = atwin(delete_for_caller)
    aclaim_due_deliveries = atwin(claim_due_deliveries)
    adelete_delivery = atwin(delete_delivery)
    aupdate_delivery_backoff = atwin(update_delivery_backoff)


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
