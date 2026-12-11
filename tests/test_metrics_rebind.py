"""Rebinding a MetricsStore retires the displaced counters store (#1939).

The flush runs off the loop before the close, the close stands down when the
store was reclaimed, and a failed flush hands the binding back.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from pathlib import Path

import pytest

from crawlutron.runtime.metrics import MetricsStore
from crawlutron.storage.coordination_counters import CoordinationCounters
from crawlutron.storage.safe_db import StoreClosed
from tests._clocks import await_until


class _FlushOrder(CoordinationCounters):
    """Records the order and thread of every flush and close."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.events: list[tuple[str, int]] = []

    def flush(self) -> None:
        self.events.append(("flush", threading.get_ident()))
        super().flush()

    def close(self) -> None:
        self.events.append(("close", threading.get_ident()))
        super().close()


class _ParkedFlush(CoordinationCounters):
    """Parks the next flush until released, exposing the in-flight window."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()

    def flush(self) -> None:
        self.entered.set()
        assert self.release.wait(timeout=5), "the parked flush was never released"
        super().flush()


class _RaisingFlush(CoordinationCounters):
    """Raises on the next flush until disarmed, like a locked database."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.armed = True

    def flush(self) -> None:
        if self.armed:
            raise sqlite3.OperationalError("database is locked")
        super().flush()


async def test_a_rebind_flushes_the_displaced_store_off_the_loop_before_closing_it(tmp_path):
    """The displaced batch commits on the store executor first, then the store closes:
    closing first would flush it synchronously on the event loop instead."""
    loop_ident = threading.get_ident()
    displaced = _FlushOrder(tmp_path / "displaced.db")
    displaced.add_pending("requests_total", 3.0)
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    try:
        await store.bind_counters(replacement)

        assert store.counters is replacement
        assert displaced.events, "the displaced store was neither flushed nor closed"
        first_event, first_ident = displaced.events[0]
        assert first_event == "flush", f"the displaced store closed before its flush: {displaced.events}"
        assert first_ident != loop_ident, "the displaced flush ran on the event loop"
        assert any(name == "close" for name, _ in displaced.events), displaced.events
        with pytest.raises(StoreClosed, match="closed database"):
            await displaced.asnapshot()
        reopened = CoordinationCounters(tmp_path / "displaced.db")
        try:
            assert await reopened.aget("requests_total") == 3.0
        finally:
            reopened.close()
    finally:
        displaced.close()
        replacement.close()


async def test_a_rebind_back_leaves_the_reclaimed_store_open(tmp_path):
    """Two callers rebinding one metric: the second reclaims the store the first is
    still flushing, so the first's close must see it current again and stand down."""
    first = _ParkedFlush(tmp_path / "first.db")
    second = CoordinationCounters(tmp_path / "second.db")
    store = MetricsStore(counters=first)
    errors: list[BaseException] = []

    def rebind() -> None:
        try:
            asyncio.run(store.bind_counters(second))
        except Exception as exc:  # the failure IS the result
            errors.append(exc)

    thread = threading.Thread(target=rebind)
    try:
        thread.start()
        await await_until(first.entered.is_set, "the displaced flush never parked")
        await store.bind_counters(first)  # the second caller reclaims the store being flushed
        first.release.set()
        thread.join(timeout=30)

        assert not thread.is_alive()
        assert not errors, errors
        assert store.counters is first
        assert await first.aget("requests_total") == 0.0  # StoreClosed if the first caller closed it
        with pytest.raises(StoreClosed, match="closed database"):
            await second.asnapshot()
    finally:
        first.release.set()
        first.close()
        second.close()


async def test_a_failed_displaced_flush_propagates_and_keeps_the_batch(tmp_path):
    """A commit failure in the displaced flush reaches the caller, and the batch
    stays pending in the displaced store for the teardown retry instead of vanishing."""
    displaced = _RaisingFlush(tmp_path / "displaced.db")
    displaced.add_pending("requests_total", 3.0)
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    try:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            await store.bind_counters(replacement)
        assert displaced.has_pending()
    finally:
        displaced.armed = False
        displaced.close()
        replacement.close()


class _ParkedFailure(CoordinationCounters):
    """Parks the next flush, then raises once released: the restore's race window."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.armed = True

    def flush(self) -> None:
        self.entered.set()
        assert self.release.wait(timeout=5), "the parked flush was never released"
        if not self.armed:
            super().flush()
            return
        self.armed = False
        raise sqlite3.OperationalError("database is locked")


async def test_a_failed_rebind_flush_restores_the_previous_binding(tmp_path):
    """A raise between publish and flush hands the binding back: the displaced store
    keeps the batch and stays bound so a later flush can retry it."""
    displaced = _RaisingFlush(tmp_path / "displaced.db")
    displaced.add_pending("requests_total", 3.0)
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    try:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            await store.bind_counters(replacement)

        assert store.counters is displaced
        displaced.armed = False
        await displaced.aflush()
        assert await displaced.aget("requests_total") == 3.0
    finally:
        displaced.armed = False
        displaced.close()
        replacement.close()


async def test_a_failed_flush_does_not_clobber_a_concurrent_rebind(tmp_path):
    """The restore is identity-guarded (kills the unguarded-restore mutant): a second
    caller rebinding during the first flush keeps its binding when the first fails."""
    first = _ParkedFailure(tmp_path / "first.db")
    second = CoordinationCounters(tmp_path / "second.db")
    third = CoordinationCounters(tmp_path / "third.db")
    store = MetricsStore(counters=first)
    errors: list[BaseException] = []

    def rebind() -> None:
        try:
            asyncio.run(store.bind_counters(second))
        except Exception as exc:  # the failure IS the result
            errors.append(exc)

    thread = threading.Thread(target=rebind)
    try:
        thread.start()
        await await_until(first.entered.is_set, "the displaced flush never parked")
        await store.bind_counters(third)
        first.release.set()
        thread.join(timeout=30)

        assert not thread.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], sqlite3.OperationalError), errors
        assert store.counters is third
    finally:
        first.release.set()
        first.close()
        third.close()
