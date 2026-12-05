"""Teardown must not drop buffered coordination counters.

Each row pins one arm of the close door: an explicit close, the GC finalizer, and
unbind keeping the binding when the flush fails so the next close can retry it.
"""

from __future__ import annotations

import gc
import sqlite3
import sys
import weakref
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.runtime import metrics as runtime_metrics
from crawlutron.storage.coordination_counters import CoordinationCounters
from tests.invariants.test_no_leaked_store_connections import live_ledgered_sites


class _RaisingCounters(CoordinationCounters):
    """A store whose next batch commit raises, to pin the retryable-flush arm."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.armed = True

    def add_many(self, deltas) -> None:
        if self.armed:
            raise sqlite3.OperationalError("database is locked")
        super().add_many(deltas)


class _BatchRecorder(CoordinationCounters):
    """Counts batch commits so "wrote nothing" is observable, not inferred."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.batches = 0

    def add_many(self, deltas) -> None:
        self.batches += 1
        super().add_many(deltas)


def _bound(store: runtime_metrics.MetricsStore) -> CoordinationCounters | None:
    """The store's bound counters, read through a call so one check cannot narrow the next."""
    return store.counters


def _total(db: Path, name: str) -> float:
    """Read one committed total through a fresh connection, then close it."""
    reopened = CoordinationCounters(db)
    try:
        return reopened.get(name)
    finally:
        reopened.close()


def _new_leak_sites(before: Counter[str]) -> list[str]:
    """Connections live now that were not before the door ran: that leak belongs to its test."""
    return list((Counter(live_ledgered_sites()) - before).elements())


def _rows(db: Path) -> dict[str, float]:
    """Every committed row through a fresh connection, then close it."""
    reopened = CoordinationCounters(db)
    try:
        return reopened.snapshot()
    finally:
        reopened.close()


def test_pending_increment_survives_close_and_reopen(tmp_path: Path) -> None:
    """The increment queued just before shutdown must reach the store."""
    db = tmp_path / "teardown.db"
    counters = CoordinationCounters(db)
    counters.add_pending("requests_total", 3.0)

    counters.close()

    assert _total(db, "requests_total") == 3.0


def test_a_raising_flush_propagates_and_keeps_the_batch_retryable(tmp_path: Path) -> None:
    """A failed commit is an exception, not a silent zero, and the batch survives it."""
    db = tmp_path / "raising.db"
    counters = _RaisingCounters(db)
    counters.add_pending("requests_total", 3.0)

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        counters.close()

    # A crash and a successful flush are different outcomes: the batch is still
    # pending rather than written, and the connection stayed open for the retry.
    assert counters.snapshot()["requests_total"] == 3.0
    counters.armed = False
    counters.close()
    assert _total(db, "requests_total") == 3.0


def test_a_second_close_is_a_no_op(tmp_path: Path) -> None:
    """Closing twice must neither raise nor double-write the flushed batch."""
    db = tmp_path / "twice.db"
    counters = CoordinationCounters(db)
    counters.add_pending("requests_total", 3.0)
    counters.close()

    counters.close()

    assert _total(db, "requests_total") == 3.0


def test_a_quiet_flush_and_close_commit_nothing(tmp_path: Path) -> None:
    """An empty buffer opens no transaction: a quiet close writes no row."""
    db = tmp_path / "quiet.db"
    counters = _BatchRecorder(db)
    try:
        counters.flush()
        assert counters.batches == 0, "an empty buffer must not commit"

        counters.close()
        assert counters.batches == 0
    finally:
        counters.close()
    assert _rows(db) == {}


async def test_unbind_flushes_the_buffer_before_detaching(tmp_path: Path) -> None:
    """Shutdown persists the pending batch, then detaches the counters."""
    db = tmp_path / "unbind.db"
    store = runtime_metrics.get_metrics()
    previous = store.counters
    counters = CoordinationCounters(db)
    counters.add_pending("requests_total", 3.0)
    reopened = CoordinationCounters(db)
    try:
        await store.bind_counters(counters)
        runtime_metrics.unbind_metric_counters()
        assert _bound(store) is None
        assert await reopened.aget("requests_total") == 3.0
    finally:
        store._counters = previous
        reopened.close()


async def test_unbind_keeps_the_binding_when_the_flush_fails(tmp_path: Path) -> None:
    """Detach LAST: a failed flush leaves the counters bound so the retry can commit."""
    db = tmp_path / "unbind_failing.db"
    store = runtime_metrics.get_metrics()
    previous = store.counters
    counters = _RaisingCounters(db)
    counters.add_pending("requests_total", 3.0)
    reopened = CoordinationCounters(db)
    try:
        await store.bind_counters(counters)
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            runtime_metrics.unbind_metric_counters()
        assert _bound(store) is counters

        counters.armed = False
        runtime_metrics.unbind_metric_counters()
        assert _bound(store) is None
        assert await reopened.aget("requests_total") == 3.0
    finally:
        counters.armed = False
        counters.close()
        store._counters = previous
        reopened.close()


def test_the_gc_finalizer_flushes_a_buffered_increment(tmp_path: Path) -> None:
    """A store dropped without an explicit close still persists its batch."""
    db = tmp_path / "finalizer.db"
    counters = CoordinationCounters(db)
    counters.add_pending("requests_total", 3.0)
    reference = weakref.ref(counters)

    del counters
    for _ in range(3):
        gc.collect()

    assert reference() is None, "the store must be collectable for its finalizer to run"
    assert _total(db, "requests_total") == 3.0


def test_the_gc_door_closes_the_connection_when_its_persist_raises(tmp_path: Path) -> None:
    """A finalizer cannot retry, so the close is unconditional and the raise is reported."""
    db = tmp_path / "gc_raise.db"
    before = Counter(live_ledgered_sites())
    counters = CoordinationCounters(db)
    counters.add_pending("requests_total", 3.0)
    # A real failure the door cannot swallow: the table it persists into is gone.
    with closing(sqlite3.connect(db)) as side_conn:
        side_conn.execute("DROP TABLE coordination_counters")
    reported: list[sys.UnraisableHookArgs] = []
    previous_hook = sys.unraisablehook
    sys.unraisablehook = reported.append
    try:
        del counters
        for _ in range(3):
            gc.collect()
    finally:
        sys.unraisablehook = previous_hook

    # The failure is loudly reported rather than swallowed, AND the socket is gone:
    # an unclosed connection here is the ResourceWarning the teardown door prevents.
    assert reported, "a failed persist in a finalizer must reach the unraisable hook"
    assert any("no such table" in str(args.exc_value) for args in reported)
    leaked = _new_leak_sites(before)
    assert not leaked, f"the teardown door leaked its connection at {leaked}"


def test_reset_keeps_the_batch_the_gc_door_holds(tmp_path: Path) -> None:
    """``reset`` clears the batch in place: a rebound dict orphans the increments after it."""
    db = tmp_path / "reset_identity.db"
    counters = CoordinationCounters(db)
    counters.add_pending("requests_total", 1.0)

    counters.reset()
    counters.add_pending("requests_total", 3.0)

    del counters
    for _ in range(3):
        gc.collect()

    assert _total(db, "requests_total") == 3.0
