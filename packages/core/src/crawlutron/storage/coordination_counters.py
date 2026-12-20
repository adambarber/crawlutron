"""Cross-process shared counters -- the substrate `/metrics` aggregates from,
because a ``threading.Lock`` is invisible to sibling workers. An increment is a
single SQLite upsert; counters are not per-process summed at read time.
"""

from __future__ import annotations

import functools
import math
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path

from crawlutron.storage.coordination_store import CoordinationStore, atwin
from crawlutron.storage.migrations.manifest import StoreSchema
from crawlutron.storage.safe_db import allow_on_loop, stored_number, txn_read, txn_write
from crawlutron.storage.sqlite_store import bind_conn_lifecycle

__all__ = ["CoordinationCounters"]


def _finite_params(deltas: Mapping[str, float]) -> list[tuple[str, float]]:
    """Validate every delta before any row is written: no partial batch commits."""
    params: list[tuple[str, float]] = []
    for name, value in deltas.items():
        fv = float(value)
        if not math.isfinite(fv):
            raise ValueError(f"counter delta must be finite, got {value!r}")
        params.append((name, fv))
    return params


def _write_deltas(conn: sqlite3.Connection, params: list[tuple[str, float]], owner: str) -> None:
    """Apply a validated batch in one ``BEGIN IMMEDIATE … COMMIT``."""
    with txn_write(conn, owner=owner):
        conn.executemany(
            "INSERT INTO coordination_counters (name, value) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET value = value + excluded.value",
            params,
        )


def _persist_then_close(
    pending: dict[str, float],
    lock: threading.RLock,
    pending_lock: threading.Lock,
    conn: sqlite3.Connection,
) -> None:
    """The GC-path teardown door: persist what the batch still holds, then close.

    A finalizer has no caller to retry, so the close is unconditional: a raise
    out of the persist is reported by the unraisable hook, never by a leak.
    """
    try:
        with allow_on_loop():
            with lock:
                with pending_lock:
                    batch = dict(pending)
                if batch:
                    _write_deltas(conn, _finite_params(batch), "coordination_counters.finalize")
    finally:
        conn.close()


class CoordinationCounters(CoordinationStore):
    """Named float totals shared by every worker process.

    Counter names arrive from metric labels, so every name is a bound
    parameter. There is no path in this class that interpolates one into SQL.
    """

    schema = StoreSchema.COORDINATION_COUNTERS

    # Increments land here first so one crawl costs one transaction.
    _pending: dict[str, float]

    def __init__(self, db_path: str | Path) -> None:
        # Created before the base binds its GC door, which holds this very dict:
        # the batch must outlive the store for a finalizer to persist it.
        self._pending = {}
        #: Guards the process-local pending batch only: add_pending never waits on
        #: SQLite I/O, so the event loop's own increment stays off the store lock.
        self._pending_lock = threading.Lock()
        super().__init__(db_path)

    def _bind_lifecycle(self) -> None:
        """GC closes through the store's own teardown: flush the batch, then close.

        The door holds the BATCH, never the store: a bound method would keep the
        store alive and the finalizer would never run.
        """
        self._lifecycle = bind_conn_lifecycle(
            self,
            door=functools.partial(_persist_then_close, self._pending, self._lock, self._pending_lock),
            lock_key=self.lock_key,
            lock_token=self._lock_token,
        )

    def add_pending(self, name: str, delta: float = 1.0) -> None:
        """Accumulate one increment; ``flush`` commits the batch."""
        value = float(delta)
        if not math.isfinite(value):
            raise ValueError(f"counter delta must be finite, got {delta!r}")
        with self._pending_lock:
            self._pending[name] = self._pending.get(name, 0.0) + value

    def flush(self) -> None:
        """Commit the batch under ``_lock`` (swap, commit, restore), clearing the dict in
        place: the GC door holds this object and a pre-COMMIT failure is retryable.
        The swap is serialized with ``snapshot`` so a reader never sees neither state."""
        with self._lock:
            with self._pending_lock:
                if not self._pending:
                    return
                batch = dict(self._pending)
                self._pending.clear()
            try:
                self.add_many(batch)
            except BaseException:
                # Un-written: hand the batch back so the next close retries it; adds that
                # landed during the failed commit are summed with it, never overwritten.
                with self._pending_lock:
                    for name, value in batch.items():
                        self._pending[name] = self._pending.get(name, 0.0) + value
                raise

    def _before_close(self) -> None:
        """Persist the buffered batch before the close; a raise still lets the base close."""
        with allow_on_loop():
            self.flush()

    def add_many(self, deltas: Mapping[str, float]) -> None:
        """Apply every ``delta`` in one ``BEGIN IMMEDIATE … COMMIT``.

        A non-finite value is refused and nothing is written: the guard fires
        before any row touches the database, so no partial batch commits.
        """
        params = _finite_params(deltas)
        if not params:
            return
        with self._lock:
            _write_deltas(self._conn, params, "coordination_counters.add_many")

    def add(self, name: str, delta: float = 1.0) -> None:
        """Add ``delta`` to ``name``, creating the counter at zero if new.

        For per-crawl batching use ``add_many``; this method commits once
        per call (legacy path kept for non-crawl counters).
        """
        self.add_many({name: delta})

    def get(self, name: str) -> float:
        """Return the recorded total, or ``0.0`` for a name never written.

        Zero rather than an error so `/metrics` can render a complete series
        for names only some workers have touched yet.
        """
        with self._lock:
            with txn_read(self._conn, owner="coordination_counters.get"):
                row = self._conn.execute(
                    "SELECT value FROM coordination_counters WHERE name = ?", (name,)
                ).fetchone()
        # A corrupt persisted value is refused by column name, never defaulted to 0.0.
        return 0.0 if row is None else stored_number(row[0], "value", float)

    def snapshot(self) -> dict[str, float]:
        """Every recorded name and total, including increments not yet flushed."""
        with self._lock:
            with txn_read(self._conn, owner="coordination_counters.snapshot"):
                rows = self._conn.execute("SELECT name, value FROM coordination_counters").fetchall()
            with self._pending_lock:
                pending = dict(self._pending)
        # Same named refusal as get: never silently drop or zero a corrupt persisted value.
        merged = {str(name): stored_number(value, "value", float) for name, value in rows}
        for name, value in pending.items():
            merged[name] = merged.get(name, 0.0) + value
        return merged

    def has_pending(self) -> bool:
        """Whether this process holds increments not yet flushed to the store."""
        with self._pending_lock:
            return bool(self._pending)

    def reset(self) -> None:
        """Drop every counter. Test isolation and operator reset."""
        with self._lock:
            with self._pending_lock:
                self._pending.clear()
            with txn_write(self._conn, owner="coordination_counters.reset"):
                self._conn.execute("DELETE FROM coordination_counters")

    aflush = atwin(flush)
    a_add_many = atwin(add_many)
    a_reset = atwin(reset)
    aget = atwin(get)
    asnapshot = atwin(snapshot)
