"""Rebinding a MetricsStore flushes the displaced counters store, never closes it (#1939).

The swap is not a teardown: the close belongs to the store's owner, so a reader
mid-await, a store shared with another metric, and a lost restore race all survive.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path

import pytest

from crawlutron.runtime import metrics as runtime_metrics
from crawlutron.runtime.metrics import MetricsStore
from crawlutron.storage.coordination_counters import CoordinationCounters
from tests._clocks import await_until


class _FlushOrder(CoordinationCounters):
    """Records the thread of every flush, so the off-loop claim is observable."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.flush_idents: list[int] = []

    def flush(self) -> None:
        self.flush_idents.append(threading.get_ident())
        super().flush()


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


class _ParkedSnapshot(CoordinationCounters):
    """Parks the next snapshot until released, exposing the in-flight reader."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()

    def snapshot(self) -> dict[str, float]:
        self.entered.set()
        assert self.release.wait(timeout=5), "the parked snapshot was never released"
        return super().snapshot()


class _RaisingAddMany(CoordinationCounters):
    """Raises on the next batched add until disarmed, like a locked database."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.armed = True

    def add_many(self, deltas: Mapping[str, float]) -> None:
        if self.armed:
            raise sqlite3.OperationalError("database is locked")
        super().add_many(deltas)


class _ParkedRaisingAddMany(CoordinationCounters):
    """Parks the first batched add, then raises once released: the restore's race window.
    With ``flush_armed`` set, flush raises instead of committing."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.parked = False
        self.flush_armed = False

    def flush(self) -> None:
        if self.flush_armed:
            raise sqlite3.OperationalError("database is locked")
        super().flush()

    def add_many(self, deltas: Mapping[str, float]) -> None:
        if not self.parked:
            self.parked = True
            self.entered.set()
            assert self.release.wait(timeout=5), "the parked add was never released"
            raise sqlite3.OperationalError("database is locked")
        super().add_many(deltas)


class _ParkedClose(CoordinationCounters):
    """Parks the next close until released, exposing the teardown's critical section."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.closes = 0

    def close(self) -> None:
        self.closes += 1
        self.entered.set()
        assert self.release.wait(timeout=5), "the parked close was never released"
        super().close()


def _bind_in_thread(
    store: MetricsStore, counters: CoordinationCounters, errors: list[BaseException]
) -> threading.Thread:
    """Bind ``counters`` on its own event loop, recording any failure instead of losing it."""

    def rebind() -> None:
        try:
            asyncio.run(store.bind_counters(counters))
        except Exception as exc:  # the failure IS the result
            errors.append(exc)

    return threading.Thread(target=rebind)


def _join(thread: threading.Thread) -> None:
    """Join inside a hang guard: a parked event never released fails here by name."""
    thread.join(timeout=30)
    assert not thread.is_alive(), "the thread never finished: a parked event was not released"


async def test_a_rebind_flushes_the_displaced_store_off_the_loop_without_closing_it(tmp_path):
    """The displaced batch commits on the store executor and the store stays open:
    the close is its owner's act, not the swap's (kills the close-on-swap mutant)."""
    loop_ident = threading.get_ident()
    displaced = _FlushOrder(tmp_path / "displaced.db")
    displaced.add_pending("requests_total", 3.0)
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    try:
        await store.bind_counters(replacement)

        assert store.counters is replacement
        assert displaced.flush_idents, "the displaced store was never flushed"
        assert all(ident != loop_ident for ident in displaced.flush_idents), "the flush ran on the event loop"
        assert await displaced.aget("requests_total") == 3.0, "the swap closed the displaced store"
    finally:
        displaced.close()
        replacement.close()


async def test_a_rebind_leaves_an_in_flight_reader_unclosed(tmp_path):
    """A snapshot awaiting the displaced store completes on it: the swap closes
    nothing mid-await (kills the close-on-swap mutant)."""
    displaced = _ParkedSnapshot(tmp_path / "displaced.db")
    displaced.add_pending("crawl_requests_total", 3.0)
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    results = []
    errors: list[BaseException] = []

    def read() -> None:
        try:
            results.append(asyncio.run(store.snapshot()))
        except Exception as exc:  # the failure IS the result
            errors.append(exc)

    thread = threading.Thread(target=read)
    try:
        thread.start()
        await await_until(displaced.entered.is_set, "the reader never parked")
        await store.bind_counters(replacement)
        displaced.release.set()
        _join(thread)
        assert not errors, errors
        assert results[0].crawl_requests_total == 3.0
    finally:
        displaced.release.set()
        displaced.close()
        replacement.close()


async def test_a_rebind_never_closes_a_store_shared_with_another_metric(tmp_path):
    """Two MetricsStores can hold one counters store: rebinding one must not close
    it for the other (kills the exclusive-ownership assumption)."""
    shared = CoordinationCounters(tmp_path / "shared.db")
    peer = MetricsStore(counters=shared)
    store = MetricsStore(counters=shared)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    try:
        await store.bind_counters(replacement)

        assert await shared.aget("requests_total") == 0.0
        assert (await peer.snapshot()).crawl_requests_total == 0.0
    finally:
        shared.close()
        replacement.close()


async def test_a_rebind_back_reclaims_the_store_being_flushed(tmp_path):
    """Two callers rebinding one metric: the second reclaims the store the first is
    flushing, and neither caller closes it (kills the close-after-check mutant)."""
    first = _ParkedFlush(tmp_path / "first.db")
    second = CoordinationCounters(tmp_path / "second.db")
    store = MetricsStore(counters=first)
    errors: list[BaseException] = []
    thread = _bind_in_thread(store, second, errors)
    try:
        thread.start()
        await await_until(first.entered.is_set, "the displaced flush never parked")
        await store.bind_counters(first)  # the second caller reclaims the store being flushed
        first.release.set()
        _join(thread)

        assert not errors, errors
        assert store.counters is first
        assert await first.aget("requests_total") == 0.0
        assert await second.aget("requests_total") == 0.0, "the swap closed the reclaimed-away store"
    finally:
        first.release.set()
        first.close()
        second.close()


async def test_a_failed_displaced_flush_propagates_and_keeps_the_batch(tmp_path):
    """A commit failure in the displaced flush reaches the caller, restores the
    binding, and the batch stays pending for the teardown retry instead of vanishing."""
    displaced = _RaisingFlush(tmp_path / "displaced.db")
    displaced.add_pending("requests_total", 3.0)
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    try:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            await store.bind_counters(replacement)

        assert store.counters is displaced
        assert displaced.has_pending()
    finally:
        displaced.armed = False
        displaced.close()
        replacement.close()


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


async def test_a_lost_restore_leaves_the_binding_and_the_batch_with_their_owner(tmp_path):
    """The restore is identity-guarded: a rebind landing during the failed flush keeps
    its binding, and the displaced batch stays in the open store its owner closes
    (kills the unguarded-restore and the close-on-failure mutants)."""
    first = _ParkedFailure(tmp_path / "first.db")
    first.add_pending("requests_total", 3.0)
    second = CoordinationCounters(tmp_path / "second.db")
    third = CoordinationCounters(tmp_path / "third.db")
    store = MetricsStore(counters=first)
    errors: list[BaseException] = []
    thread = _bind_in_thread(store, second, errors)
    try:
        thread.start()
        await await_until(first.entered.is_set, "the displaced flush never parked")
        await store.bind_counters(third)
        first.release.set()
        _join(thread)

        assert len(errors) == 1 and isinstance(errors[0], sqlite3.OperationalError), errors
        assert store.counters is third
        assert first.has_pending(), "the lost restore dropped the displaced batch"
        first.close()
        reopened = CoordinationCounters(tmp_path / "first.db")
        try:
            assert await reopened.aget("requests_total") == 3.0
        finally:
            reopened.close()
    finally:
        first.release.set()
        first.close()
        second.close()
        third.close()


async def test_a_failed_carry_over_restores_the_binding_and_keeps_the_batch(tmp_path):
    """A raise while carrying local counters into a new store hands the binding
    back and keeps the batch, so the retry carries it instead of losing it."""
    store = MetricsStore()
    await store.observe_crawl(accepted=True, elapsed_ms=5.0)
    raising = _RaisingAddMany(tmp_path / "raising.db")
    working = CoordinationCounters(tmp_path / "working.db")
    try:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            await store.bind_counters(raising)

        assert store.counters is None, "the failed carry left the new store published"
        kept = await store.snapshot()
        assert kept.crawl_requests_total == 1.0, "the carried batch vanished"
        assert kept.crawl_requests_accepted_total == 1.0
        assert kept.total_elapsed_ms == 5.0

        await store.bind_counters(working)
        retried = await store.snapshot()
        assert retried.crawl_requests_total == 1.0, "the retry did not carry the batch"
        assert retried.crawl_requests_accepted_total == 1.0
    finally:
        raising.armed = False
        raising.close()
        working.close()


async def test_a_failed_carry_over_keeps_a_rebind_that_landed_meanwhile(tmp_path):
    """The carried merge is unconditional: a rebind landing during the failed carry
    keeps its binding and the batch stays local for the next carry (kills the
    guarded-merge and unguarded-restore mutants)."""
    store = MetricsStore()
    await store.observe_crawl(accepted=True)
    raising = _ParkedRaisingAddMany(tmp_path / "raising.db")
    third = CoordinationCounters(tmp_path / "third.db")
    errors: list[BaseException] = []
    thread = _bind_in_thread(store, raising, errors)
    try:
        thread.start()
        await await_until(raising.entered.is_set, "the carry-over add never parked")
        await store.bind_counters(third)
        raising.release.set()
        _join(thread)

        assert len(errors) == 1 and isinstance(errors[0], sqlite3.OperationalError), errors
        assert store.counters is third, "the failed carry clobbered the rebind that landed meanwhile"
        assert store.local_counters == {
            "crawl_requests_total": 1.0,
            "crawl_requests_accepted_total": 1.0,
            "crawl_errors_total": 0.0,
            "total_elapsed_ms": 0.0,
        }, "the failed carry dropped the batch a meanwhile rebind made unreachable"
    finally:
        raising.release.set()
        raising.close()
        third.close()


async def test_a_lost_flush_restore_never_clobbers_a_rebind_back(tmp_path):
    """The flush restore is generation-guarded: when the binding left and came BACK
    to the parked store during the failed flush, the stale restore is skipped
    (kills the identity-only guard, which cannot tell a rebind-back from never-rebound)."""
    first = _ParkedFailure(tmp_path / "first.db")
    first.add_pending("requests_total", 3.0)
    second = CoordinationCounters(tmp_path / "second.db")
    third = CoordinationCounters(tmp_path / "third.db")
    store = MetricsStore(counters=first)
    errors: list[BaseException] = []
    thread = _bind_in_thread(store, second, errors)
    try:
        thread.start()
        await await_until(first.entered.is_set, "the displaced flush never parked")
        await store.bind_counters(third)
        await store.bind_counters(second)  # the rebind-back: the parked store owns the binding again
        first.release.set()
        _join(thread)

        assert len(errors) == 1 and isinstance(errors[0], sqlite3.OperationalError), errors
        assert store.counters is second, "the stale restore clobbered the rebind-back"
    finally:
        first.release.set()
        first.close()
        second.close()
        third.close()


async def test_a_carry_restore_never_clobbers_the_flush_restore_that_landed_first(tmp_path):
    """Inverse order: the flush-raise restore hands the parked store back first, then the
    failed carry's restore must not overwrite it with the old binding (generation-guarded),
    and the batch still merges back into the local totals."""
    parked = _ParkedRaisingAddMany(tmp_path / "parked.db")
    parked.flush_armed = True
    second = CoordinationCounters(tmp_path / "second.db")
    store = MetricsStore()
    await store.observe_crawl(accepted=True)
    errors: list[BaseException] = []
    thread = _bind_in_thread(store, parked, errors)
    try:
        thread.start()
        await await_until(parked.entered.is_set, "the carry-over add never parked")
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            await store.bind_counters(second)  # its flush of the parked store raises and restores it
        parked.release.set()
        _join(thread)

        assert len(errors) == 1 and isinstance(errors[0], sqlite3.OperationalError), errors
        assert store.counters is parked, "the stale carry restore clobbered the flush restore"
        assert store.local_counters["crawl_requests_total"] == 1.0, "the carried batch vanished"
    finally:
        parked.release.set()
        parked.flush_armed = False
        parked.close()
        second.close()


async def test_the_teardown_close_is_one_critical_section(tmp_path):
    """While the teardown close is parked the write lock is held, and a rebind published
    inside that window survives: the check, detach and close cannot interleave
    (kills the unlocked-teardown and detach-after-close mutants)."""
    singleton = runtime_metrics.get_metrics()
    previous = singleton.counters
    parked = _ParkedClose(tmp_path / "parked.db")
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    teardown = threading.Thread(target=runtime_metrics.unbind_metric_counters)
    try:
        await singleton.bind_counters(parked)
        teardown.start()
        await await_until(parked.entered.is_set, "the teardown close never parked")
        acquired = singleton._write_lock.acquire(blocking=False)
        if acquired:
            singleton._write_lock.release()
        assert not acquired, "the teardown close ran outside the write lock"
        singleton._counters = replacement  # a rebind's publish landing inside the parked close
        parked.release.set()
        _join(teardown)

        assert singleton.counters is replacement, "the teardown detached after its close"
    finally:
        parked.release.set()
        teardown.join(timeout=30)
        singleton._counters = previous
        replacement.close()
        parked.close()
