"""Cross-process shared cookie storage.

A shared table beats the old replace-everything file (last-writer-wins lost updates):
``merge`` writes back the union in one transaction; ``touched_at`` carries the LRU clock for eviction.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path

from crawlutron.storage.coordination_store import CoordinationStore
from crawlutron.storage.migrations.manifest import StoreSchema
from crawlutron.storage.safe_db import in_txn, txn_read, txn_write
from crawlutron.transport.cookie_store import DEFAULT_MAX_SLOT_BYTES, bound_slot

__all__ = ["DEFAULT_MAX_HOSTS_PER_NAMESPACE", "SharedCookieStore"]

DEFAULT_MAX_HOSTS_PER_NAMESPACE = 1024


class SharedCookieStore(CoordinationStore):
    """Cookie storage shared by every worker process.

    ``namespace`` and ``host`` are both caller-derived, so both are bound
    parameters on every statement; no path here interpolates either into SQL.
    """

    schema = StoreSchema.COORDINATION_COOKIES

    def __init__(
        self,
        db_path: str | Path,
        *,
        max_hosts: int = DEFAULT_MAX_HOSTS_PER_NAMESPACE,
        max_slot_bytes: int = DEFAULT_MAX_SLOT_BYTES,
    ) -> None:
        super().__init__(db_path)
        self._max_hosts = max(1, int(max_hosts))
        self._max_slot_bytes = max(2, int(max_slot_bytes))
        self.last_load_bounded = False

    def load(self, namespace: str, host: str) -> dict[str, str]:
        """Return the cookies for one slot under self._lock.

        The returned slot is bounded to ``self._max_slot_bytes`` like every write;
        if bounding dropped entries, ``last_load_bounded`` is set.
        """
        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.load"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
                    (namespace or "", host),
                ).fetchone()
        if row is None:
            self.last_load_bounded = False
            return {}
        decoded = self._decode(row[0])
        bounded = bound_slot(decoded, self._max_slot_bytes)
        self.last_load_bounded = len(bounded) != len(decoded)
        return bounded

    def merge(self, namespace: str, host: str, cookies: Mapping[str, str]) -> None:
        """Union ``cookies`` into the slot, then evict past the per-namespace cap.

        Lock order: store lock (``self._lock``) first, then ``BEGIN IMMEDIATE``
        on the shared connection -- never the reverse (one RLock per db file).
        """
        key = (namespace or "", host)
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.merge"):
                row = self._conn.execute(
                    "SELECT payload FROM coordination_cookies WHERE namespace = ? AND host = ?",
                    key,
                ).fetchone()
                existing = self._decode(row[0]) if row else {}
                # Updated names move to the tail: the newest write wins the byte budget.
                merged = {name: value for name, value in existing.items() if name not in cookies}
                merged.update(cookies)
                payload = json.dumps(bound_slot(merged, self._max_slot_bytes))
                self._upsert_slot(key[0], key[1], payload, time.time())
                self._conn.execute(
                    "DELETE FROM coordination_cookies WHERE (namespace, host) IN ("
                    "SELECT namespace, host FROM coordination_cookies WHERE namespace = ? "
                    "ORDER BY touched_at DESC, host DESC LIMIT -1 OFFSET ?)",
                    (key[0], self._max_hosts),
                )

    def clear(self, namespace: str = "") -> None:
        """Clear exactly one namespace; ``""`` is the anonymous key, never "all"."""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.clear"):
                self._conn.execute("DELETE FROM coordination_cookies WHERE namespace = ?", (namespace or "",))

    def clear_all(self) -> None:
        """Clear every namespace; the only door to the delete-everything path."""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.clear_all"):
                self._conn.execute("DELETE FROM coordination_cookies")

    def touch(self, namespace: str, host: str) -> None:
        """Mark one slot recently used (the read path)."""
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.touch"):
                self._conn.execute(
                    "UPDATE coordination_cookies SET touched_at = ? WHERE namespace = ? AND host = ?",
                    (time.time(), namespace or "", host),
                )

    def slots_for_namespace(self, namespace: str) -> dict[str, dict[str, str]]:
        """One namespace's slots as {host: cookies}; every access under self._lock."""

        with self._lock:
            with txn_read(self._conn, owner="coordination_cookies.slots_for_namespace"):
                rows = self._conn.execute(
                    "SELECT host, payload FROM coordination_cookies WHERE namespace = ?",
                    (namespace or "",),
                ).fetchall()
        return {str(host): self._decode(payload) for host, payload in rows}

    def put(self, namespace: str, host: str, value: Mapping[str, str]) -> None:
        """Replace one slot's payload wholesale (the prune path).

        Scoped to exactly this (namespace, host); only removes records, so a
        prune cannot resurrect a deleted cookie.
        """
        with self._lock:
            with txn_write(self._conn, owner="coordination_cookies.put"):
                payload = json.dumps(bound_slot(dict(value), self._max_slot_bytes))
                self._upsert_slot(namespace or "", host, payload, time.time())

    @staticmethod
    def _decode(payload: str) -> dict[str, str]:
        try:
            decoded = json.loads(payload)
        except (TypeError, ValueError):
            return {}
        return {str(k): str(v) for k, v in decoded.items()} if isinstance(decoded, dict) else {}

    def _upsert_slot(self, namespace: str, host: str, payload: str, touched_at: float) -> None:
        """The one upsert statement; ``merge`` and ``put`` differ only in their caller.

        Caller must hold self._lock and be inside an active txn_write block.
        """
        with in_txn(self._conn):
            self._conn.execute(
                "INSERT INTO coordination_cookies (namespace, host, payload, touched_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(namespace, host) DO UPDATE SET "
                "payload = excluded.payload, touched_at = excluded.touched_at",
                (namespace, host, payload, touched_at),
            )
