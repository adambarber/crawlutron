"""Spill and shared payload-store guardrails: byte caps, exceptions, spill rows."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.models.serialization import from_wire, to_dict
from crawlutron.safety.json_safe import dump_json, parse_stored_json
from crawlutron.storage.coordination_store import CoordinationStore, atwin
from crawlutron.storage.migrations import StoreSchema
from crawlutron.storage.safe_db import StorageError, WriteRejected, txn_read, txn_write
from crawlutron.transport.freshness import default_clock
from safe_url.host_policy import HostPolicy

# The spill fallback cap: callers pass the page-contract-derived cap per write.
_MAX_PAYLOAD_BYTES = 4 * 1024 * 1024


class PayloadTooLargeError(WriteRejected):
    """A serialized payload past the store's byte cap, refused before persistence."""


class ResultOwnerCollisionError(StorageError):
    """A different owner already claims the same request_id."""


class PayloadStoreGuardrails(CoordinationStore):
    """The guardrails both payload stores share: bounded byte cap, defaulted clock.
    Abstract intermediate: a concrete subclass declares ``schema``.
    """

    _max_payload_bytes: int
    _clock: Callable[[], float]
    # The live-writer fence: spill writers set it, the sweep reads it. A store
    # that never fences (the results store) holds the empty set, unread.
    _live_requests: set[str]

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_payload_bytes: int = _MAX_PAYLOAD_BYTES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(db_path)
        self._max_payload_bytes = max(1, int(max_payload_bytes))
        self._clock = clock or default_clock
        self._live_requests = set()


class CrawlSpillStore(PayloadStoreGuardrails):
    """SQLite spill of page results keyed by (request_id, sequence): the engine
    writes one row per result, reassembly is one ordered SELECT, reclamation a
    DELETE by age; every ``put`` fences its request_id as a live writer.
    """

    schema = StoreSchema.CRAWL_SPILLS

    def __init__(
        self,
        db_path: str | Path,
        *,
        lease_ttl_seconds: float = 300.0,
        **guardrails,
    ) -> None:
        super().__init__(db_path, **guardrails)
        self._lease_ttl_seconds = max(0.0, float(lease_ttl_seconds))

    def put(
        self,
        request_id: str,
        sequence: int,
        result: EngineCrawlResult,
        *,
        max_payload_bytes: int | None = None,
    ) -> None:
        """Store one page result at its submission index; the encode-and-dump is
        this method's whole body, so the atwin runs the multi-MB walk off the loop.
        """
        blob = dump_json({"i": sequence, "r": to_dict(result)})
        cap = self._max_payload_bytes if max_payload_bytes is None else max(1, int(max_payload_bytes))
        if len(blob) > cap:
            raise PayloadTooLargeError(f"serialized payload is {len(blob)} bytes; the cap is {cap}")
        now = self._clock()
        expires_at = now + self._lease_ttl_seconds
        with self._lock:
            with txn_write(self._conn, owner="result_store.spill_put"):
                self._conn.execute(
                    "INSERT INTO crawl_spill_leases (request_id, expires_at) VALUES (?, ?) "
                    "ON CONFLICT(request_id) DO UPDATE SET expires_at = excluded.expires_at",
                    (request_id, expires_at),
                )
                self._conn.execute(
                    "INSERT INTO crawl_spills (request_id, sequence, payload, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (request_id, sequence, blob, now),
                )

    def load_ordered(self, request_id: str, *, policy: HostPolicy) -> list[EngineCrawlResult]:
        """Reassemble one crawl's spilled results in submission order.

        Degradation ruling (supersedes the deleted file spill's corrupt-line
        skip, #C8): a corrupt PAYLOAD row RAISES, never silently N-1 of N."""
        with self._lock:
            with txn_read(self._conn, owner="result_store.load_ordered"):
                rows = self._conn.execute(
                    "SELECT payload FROM crawl_spills WHERE request_id = ? ORDER BY sequence",
                    (request_id,),
                ).fetchall()
        results: list[EngineCrawlResult] = []
        for (blob,) in rows:
            envelope = parse_stored_json(blob)
            record = envelope.get("r") if isinstance(envelope, dict) else None
            if not isinstance(record, dict):
                raise ValueError("stored spill payload is not a result envelope")
            results.append(from_wire(EngineCrawlResult, record, policy=policy))
        return results

    def release_spill(self, request_id: str) -> None:
        """The writer's release: this request's rows are served or its crawl has
        ended, so they are age-reclaimable again. The fence lives only for the
        crawl's lifetime, so a dead crawl's rows cannot be fenced forever."""
        with self._lock:
            with txn_write(self._conn, owner="result_store.spill_release"):
                self._conn.execute("DELETE FROM crawl_spill_leases WHERE request_id = ?", (request_id,))

    def gc_stale_spills(self, max_age_seconds: float) -> int:
        """Delete rows older than ``max_age_seconds`` EXCEPT a live writer's; the
        return is the row count reclaimed. The fence is shared DB state so any
        worker sees active leases.
        """
        now = self._clock()
        cutoff = now - max(0.0, max_age_seconds)
        with self._lock:
            with txn_write(self._conn, owner="result_store.gc_stale_spills"):
                self._conn.execute(
                    "CREATE TEMP TABLE IF NOT EXISTS _spill_fenced (request_id TEXT PRIMARY KEY)"
                )
                self._conn.execute("DELETE FROM _spill_fenced")
                self._conn.execute(
                    "INSERT INTO _spill_fenced (request_id) "
                    "SELECT request_id FROM crawl_spill_leases WHERE expires_at > ?",
                    (now,),
                )
                rowcount = self._conn.execute(
                    "DELETE FROM crawl_spills WHERE created_at < ? "
                    "AND request_id NOT IN (SELECT request_id FROM _spill_fenced)",
                    (cutoff,),
                ).rowcount
        return rowcount

    aput = atwin(put)
    aload_ordered = atwin(load_ordered)
    agc_stale_spills = atwin(gc_stale_spills)
    arelease_spill = atwin(release_spill)
