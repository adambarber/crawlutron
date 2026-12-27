"""Persist completed single-request crawl results for later retrieval, fixing the
202 webhook's missing ``status_url`` and the crawl work lost on a dropped
connection. Payloads store keyed by ``request_id`` with TTL + count + byte guardrails.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import cast

from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import ParseRefused, dump_json, parse_stored_json
from crawlutron.storage.coordination_store import atwin
from crawlutron.storage.migrations import StoreSchema
from crawlutron.storage.result_chunks import (
    DEFAULT_MAX_TOTAL_BYTES,
    ResultTotals,
    delete_result,
    load_stored_blob,
    purge_expired,
    replace_chunks,
)
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write
from crawlutron.storage.spill_store import (
    CrawlSpillStore as CrawlSpillStore,
)
from crawlutron.storage.spill_store import (
    PayloadStoreGuardrails,
)
from crawlutron.storage.spill_store import (
    PayloadTooLargeError as PayloadTooLargeError,
)
from crawlutron.storage.spill_store import (
    ResultOwnerCollisionError as ResultOwnerCollisionError,
)
from crawlutron.storage.staging_key import STAGING_SQL_LIKE, StagingKey
from safe_url.url_redaction import redact_urls_in_text

_logger = logging.getLogger(__name__)


# Staging helpers are module functions so the class surface stays compact; the
# methods below delegate to them under the store lock.
def _store_blob_in_txn(
    store: CrawlResultStore,
    key: str,
    blob: str,
    owner: str,
    reserved_key: str | None,
    stored_at: float,
) -> None:
    if store._ttl_seconds > 0:
        purge_expired(store._conn, stored_at - store._ttl_seconds)
    with in_txn(store._conn):
        row = store._conn.execute("SELECT owner FROM results WHERE request_id = ?", (key,)).fetchone()
    if row is not None and row[0] != owner:
        raise ResultOwnerCollisionError(
            f"request_id {key!r} already stored by owner {row[0]!r}; request from {owner!r} refused"
        )
    if reserved_key is not None:
        with in_txn(store._conn):
            reserved = store._conn.execute(
                "SELECT owner FROM results WHERE request_id = ?", (reserved_key,)
            ).fetchone()
        if reserved is not None and reserved[0] != owner:
            raise ResultOwnerCollisionError(
                f"request_id {reserved_key!r} already stored by owner {reserved[0]!r}; "
                f"request from {owner!r} refused"
            )
    with in_txn(store._conn):
        if row is not None:
            old_bytes = ResultTotals.stored_bytes(store._conn, key)
            store._conn.execute(
                "UPDATE results SET stored_at = ?, payload = '' WHERE request_id = ?",
                (stored_at, key),
            )
            entries_delta = 0
        else:
            old_bytes = 0
            store._conn.execute(
                "INSERT INTO results (request_id, stored_at, payload, owner) VALUES (?, ?, '', ?)",
                (key, stored_at, owner),
            )
            entries_delta = 1
    replace_chunks(store._conn, key, blob)
    total_bytes, entry_count = ResultTotals.adjust(
        store._conn, bytes_delta=len(blob) - old_bytes, entries_delta=entries_delta
    )
    store._evict_rows(total_bytes, entry_count)


def put_staged_payload(
    store: CrawlResultStore, request_id: str, payload: JsonValue, *, owner: str, claim_token: str
) -> None:
    key = StagingKey(claim_token=claim_token, request_id=request_id).render()
    store._store_blob(key, dump_json(payload), owner, reserved_key=request_id)


def promote_staged_payload(store: CrawlResultStore, request_id: str, *, owner: str, claim_token: str) -> bool:
    staging = StagingKey(claim_token=claim_token, request_id=request_id).render()
    with store._lock:
        with txn_write(store._conn, owner="result_store.promote_staged"):
            row = store._conn.execute("SELECT owner FROM results WHERE request_id = ?", (staging,)).fetchone()
            if row is None:
                return False
            if row[0] != owner:
                raise ResultOwnerCollisionError(
                    f"request_id {request_id!r} already stored by owner {row[0]!r}; "
                    f"request from {owner!r} refused"
                )
            final = store._conn.execute(
                "SELECT owner FROM results WHERE request_id = ?", (request_id,)
            ).fetchone()
            if final is not None and final[0] != owner:
                raise ResultOwnerCollisionError(
                    f"request_id {request_id!r} already stored by owner {final[0]!r}; "
                    f"request from {owner!r} refused"
                )
            if final is not None:
                delete_result(store._conn, request_id)
            store._conn.execute(
                "UPDATE results SET request_id = ? WHERE request_id = ?", (request_id, staging)
            )
            store._conn.execute(
                "UPDATE result_chunks SET request_id = ? WHERE request_id = ?", (request_id, staging)
            )
        return True


def discard_staged_payload(store: CrawlResultStore, request_id: str, *, claim_token: str) -> bool:
    staging = StagingKey(claim_token=claim_token, request_id=request_id).render()
    with store._lock, txn_write(store._conn, owner="result_store.discard_staged"):
        return delete_result(store._conn, staging)


class CrawlResultStore(PayloadStoreGuardrails):
    """SQLite-backed store of completed crawl responses keyed by request id. The
    connection, PRAGMAs, lock, and ``close`` are the base's; this store once
    opened its own, drifting from the shared WAL config and duplicating ``close``.
    """

    schema = StoreSchema.RESULTS
    companions = (StoreSchema.ARCHIVES,)

    def __init__(
        self,
        db_path: str | Path,
        *,
        ttl_seconds: float = 3600.0,
        max_entries: int = 1000,
        max_total_bytes: int | None = None,
        **guardrails,
    ) -> None:
        """The response budget evicts oldest; ``max_payload_bytes`` is its legacy spelling."""
        legacy_cap = guardrails.pop("max_payload_bytes", None)
        budget = max_total_bytes if max_total_bytes is not None else legacy_cap
        super().__init__(
            db_path,
            max_payload_bytes=DEFAULT_MAX_TOTAL_BYTES if budget is None else budget,
            **guardrails,
        )
        self._max_total_bytes = self._max_payload_bytes
        self._ttl_seconds = max(0.0, float(ttl_seconds))
        self._max_entries = max(1, int(max_entries))

    @property
    def ttl_seconds(self) -> float:
        """The retention vocabulary: one home, so the spill sweep derives from it."""
        return self._ttl_seconds

    def _evict_rows(self, total_bytes: int, entry_count: int) -> None:
        """Evict oldest rows through the stored_at index until both budgets fit."""
        while entry_count > self._max_entries or total_bytes > self._max_total_bytes:
            with in_txn(self._conn):
                (raw_id,) = self._conn.execute(
                    "SELECT request_id FROM results ORDER BY stored_at ASC, rowid ASC LIMIT 1"
                ).fetchone()
            updated = cast("tuple[int, int]", ResultTotals.delete(self._conn, str(raw_id)))
            total_bytes, entry_count = updated

    def _store_blob(self, key: str, blob: str, owner: str, *, reserved_key: str | None = None) -> None:
        """Persist one serialized response at ``key`` under budget and owner guards."""
        if len(blob) > self._max_total_bytes:
            raise PayloadTooLargeError(
                f"serialized payload is {len(blob)} bytes; the cap is {self._max_total_bytes}"
            )
        stored_at = self._clock()
        with self._lock:
            with txn_write(self._conn, owner="result_store.put"):
                _store_blob_in_txn(self, key, blob, owner, reserved_key, stored_at)

    def put(self, request_id: str, payload: JsonValue, *, owner: str = "") -> None:
        """Store a completed response; ``owner=""`` is the shared anonymous bucket."""
        self._store_blob(request_id, dump_json(payload), owner)

    def put_staged(self, request_id: str, payload: JsonValue, *, owner: str, claim_token: str) -> None:
        """Store a publication payload under its claim fence until the terminal CAS wins."""
        put_staged_payload(self, request_id, payload, owner=owner, claim_token=claim_token)

    def promote_staged(self, request_id: str, *, owner: str, claim_token: str) -> bool:
        """Move a staged payload to its final key after the terminal CAS won."""
        return promote_staged_payload(self, request_id, owner=owner, claim_token=claim_token)

    def discard_staged(self, request_id: str, *, claim_token: str) -> bool:
        """Discard a staged payload that lost the terminal CAS; final rows stay untouched."""
        return discard_staged_payload(self, request_id, claim_token=claim_token)

    def get(self, request_id: str) -> JsonValue | None:
        """Return the stored payload, or None if absent/expired."""
        return self._read_owned(request_id, None)

    def get_for_caller(self, request_id: str, caller_id: str) -> JsonValue | None:
        """The payload iff ``caller_id`` owns it; foreign rows read as missing."""
        return self._read_owned(request_id, caller_id)

    def _read_owned(self, request_id: str, caller_id: str | None) -> JsonValue | None:
        """The payload, filtered to ``caller_id`` when one is given."""
        now = self._clock()
        cutoff = now - self._ttl_seconds if self._ttl_seconds > 0 else 0.0
        with self._lock:
            with txn_read(self._conn, owner="result_store._read_owned"):
                if caller_id is None:
                    row = self._conn.execute(
                        "SELECT stored_at, payload, owner FROM results WHERE request_id = ?",
                        (request_id,),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT stored_at, payload, owner FROM results WHERE request_id = ? AND owner = ?",
                        (request_id, caller_id),
                    ).fetchone()
                if row is None:
                    return None
                stored_at, payload, _owner = row
                if self._ttl_seconds > 0 and stored_at < cutoff:
                    return None
                blob = load_stored_blob(self._conn, request_id, payload)
        return parse_stored_json(blob)

    def _cutoff(self) -> float:
        now = self._clock()
        return now - self._ttl_seconds if self._ttl_seconds > 0 else 0.0

    def _fetch_page_rows(
        self,
        cutoff: float,
        *,
        owner: str | None,
        scan: tuple[float, str] | None,
        limit: int,
    ) -> list[sqlite3.Row]:
        """One bounded raw-row batch after ``scan``, ordered newest first."""
        with txn_read(self._conn, owner="result_store.payloads_page_rows"):
            if scan is None:
                if owner is None:
                    return self._conn.execute(
                        "SELECT stored_at, request_id, payload FROM results"
                        " WHERE stored_at >= ? AND request_id NOT LIKE ?"
                        " ORDER BY stored_at DESC, request_id DESC LIMIT ?",
                        (cutoff, STAGING_SQL_LIKE, limit),
                    ).fetchall()
                return self._conn.execute(
                    "SELECT stored_at, request_id, payload FROM results"
                    " WHERE stored_at >= ? AND owner = ? AND request_id NOT LIKE ?"
                    " ORDER BY stored_at DESC, request_id DESC LIMIT ?",
                    (cutoff, owner, STAGING_SQL_LIKE, limit),
                ).fetchall()
            at, after_id = scan
            if owner is None:
                return self._conn.execute(
                    "SELECT stored_at, request_id, payload FROM results"
                    " WHERE stored_at >= ? AND request_id NOT LIKE ?"
                    " AND (stored_at < ? OR (stored_at = ? AND request_id < ?))"
                    " ORDER BY stored_at DESC, request_id DESC LIMIT ?",
                    (cutoff, STAGING_SQL_LIKE, at, at, after_id, limit),
                ).fetchall()
            return self._conn.execute(
                "SELECT stored_at, request_id, payload FROM results"
                " WHERE stored_at >= ? AND owner = ? AND request_id NOT LIKE ?"
                " AND (stored_at < ? OR (stored_at = ? AND request_id < ?))"
                " ORDER BY stored_at DESC, request_id DESC LIMIT ?",
                (cutoff, owner, STAGING_SQL_LIKE, at, at, after_id, limit),
            ).fetchall()

    def payloads_page(
        self, *, limit: int, cursor: tuple[float, str] | None = None, owner: str | None = None
    ) -> list[tuple[tuple[float, str], JsonValue]]:
        """One bounded page of retained payloads, newest first, with its
        (stored_at, request_id) continuation cursor; an empty page ends the scan.
        When ``owner`` is given, only rows owned by that caller are returned.
        """
        cutoff = self._cutoff()
        page: list[tuple[tuple[float, str], JsonValue]] = []
        with self._lock, txn_read(self._conn, owner="result_store.payloads_page"):
            scan = cursor
            while len(page) < limit:
                rows = self._fetch_page_rows(cutoff, owner=owner, scan=scan, limit=limit)
                if not rows:
                    break
                for stored_at, request_id, payload in rows:
                    try:
                        value = parse_stored_json(load_stored_blob(self._conn, request_id, payload))
                    except ParseRefused as exc:
                        _logger.warning(
                            "result_entry_corrupt",
                            extra={
                                "request_id": redact_urls_in_text(request_id),
                                "error": redact_urls_in_text(str(exc)),
                            },
                        )
                        continue
                    page.append(((stored_at, request_id), value))
                    if len(page) >= limit:
                        break
                if len(rows) < limit:
                    break
                scan = (rows[-1][0], rows[-1][1])
        return page

    def retained_count(self, *, owner: str | None = None) -> int:
        """Rows the TTL window still retains -- the rollup's honest denominator.
        When ``owner`` is given, only rows owned by that caller are counted.
        """
        cutoff = self._cutoff()
        with self._lock:
            with txn_read(self._conn, owner="result_store.retained_count"):
                if owner is None:
                    row = self._conn.execute(
                        "SELECT COUNT(*) FROM results WHERE stored_at >= ? AND request_id NOT LIKE ?",
                        (cutoff, STAGING_SQL_LIKE),
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT COUNT(*) FROM results WHERE stored_at >= ? AND owner = ? "
                        "AND request_id NOT LIKE ?",
                        (cutoff, owner, STAGING_SQL_LIKE),
                    ).fetchone()
        return int(row[0]) if row is not None else 0

    def staged_entries(self) -> list[tuple[StagingKey, str]]:
        """Every staged row as (parsed key, owner), oldest first."""
        with self._lock:
            with txn_read(self._conn, owner="result_store.staged_entries"):
                rows = self._conn.execute(
                    "SELECT request_id, owner FROM results WHERE request_id LIKE ? ORDER BY rowid",
                    (STAGING_SQL_LIKE,),
                ).fetchall()
        entries: list[tuple[StagingKey, str]] = []
        for request_id, owner in rows:
            key = StagingKey.parse(str(request_id))
            if key is not None:
                entries.append((key, str(owner)))
        return entries

    def has_live_result(self, request_id: str, *, now: float | None = None) -> bool:
        """Whether a non-expired final result row exists for ``request_id``."""
        at = self._clock() if now is None else float(now)
        cutoff = at - self._ttl_seconds if self._ttl_seconds > 0 else 0.0
        with self._lock:
            with txn_read(self._conn, owner="result_store.has_live_result"):
                row = self._conn.execute(
                    "SELECT stored_at FROM results WHERE request_id = ?", (request_id,)
                ).fetchone()
        if row is None:
            return False
        return not (self._ttl_seconds > 0 and row[0] < cutoff)

    def delete(self, request_id: str) -> bool:
        """Drop a stored result row so a deleted job's content is not served past TTL.
        Returns True iff a live row matched; ownership established upstream."""
        with self._lock:
            with txn_write(self._conn, owner="result_store.delete"):
                return delete_result(self._conn, request_id)

    def prune_expired(self, *, now: float | None = None) -> int:
        """Delete results rows past TTL, independent of any put.

        A quiet deployment keeps expired rows; this pass reclaims them.
        """
        now = self._clock() if now is None else float(now)
        if self._ttl_seconds <= 0:
            return 0
        cutoff = now - self._ttl_seconds
        with self._lock:
            with txn_write(self._conn, owner="result_store.prune_expired"):
                return purge_expired(self._conn, cutoff)

    # One ``atwin`` twin per operation: the sync signature is declared once and
    # ``owner=`` rides through **kwargs, so the twins cannot drift from the base.
    aput = atwin(put)
    aput_staged = atwin(put_staged)
    apromote_staged = atwin(promote_staged)
    adiscard_staged = atwin(discard_staged)
    aget = atwin(get)
    aget_for_caller = atwin(get_for_caller)
    adelete = atwin(delete)
    apayloads_page = atwin(payloads_page)
    aretained_count = atwin(retained_count)
