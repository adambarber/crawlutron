"""The binding publish and the local batch are one critical section (#1939).

Each read-modify-write serializes with the publish, so no increment is stranded
in a flushed store or merged onto a cleared total.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import overload

from crawlutron.runtime import metrics as runtime_metrics
from crawlutron.runtime.metrics import MetricsStore
from crawlutron.storage.coordination_counters import CoordinationCounters
from tests._clocks import await_until

_KEY = "admin_auth_failures_total"


class _ParkedWarmLookup(dict[tuple[str, str], str]):
    """Parks a warm cache lookup after reading its entry, widening the gap between
    the lookup and the add a bind can slip through."""

    def __init__(self, values: dict[tuple[str, str], str]) -> None:
        super().__init__(values)
        self.entered = threading.Event()
        self.release = threading.Event()

    @overload
    def get(self, key: tuple[str, str], default: None = None, /) -> str | None: ...

    @overload
    def get(self, key: tuple[str, str], default: str, /) -> str: ...

    @overload
    def get[T](self, key: tuple[str, str], default: T, /) -> str | T: ...

    def get(self, key: tuple[str, str], default: object = None, /) -> object:
        value = super().get(key, default)
        if key[1] == "warm":
            self.entered.set()
            assert self.release.wait(timeout=5), "the parked warm lookup was never released"
        return value


class _SignallingBindMetrics(MetricsStore):
    """A metrics store that signals when bind_counters is entered."""

    def __init__(self, counters: CoordinationCounters) -> None:
        super().__init__(counters=counters)
        self.bind_called = threading.Event()

    async def bind_counters(self, counters: CoordinationCounters) -> None:
        self.bind_called.set()
        await super().bind_counters(counters)


class _ParkedAdd(CoordinationCounters):
    """A counters store whose first add parks before it lands: the window between
    the binding read and the add, held only as long as the caller's own lock."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.parked = False

    def add_pending(self, name: str, delta: float = 1.0) -> None:
        if not self.parked:
            self.parked = True
            self.entered.set()
            assert self.release.wait(timeout=5), "the parked add was never released"
        super().add_pending(name, delta)


class _ParkedLocal(dict[str, float]):
    """A local batch that parks its next clear and item write, so a reset and an
    add can be ordered around the one critical section they must share."""

    def __init__(self, values: dict[str, float]) -> None:
        super().__init__(values)
        self.clear_entered = threading.Event()
        self.clear_done = threading.Event()
        self.write_entered = threading.Event()
        self.clear_release = threading.Event()
        self.write_release = threading.Event()

    def clear(self) -> None:
        self.clear_entered.set()
        assert self.clear_release.wait(timeout=5), "the parked clear was never released"
        super().clear()
        self.clear_done.set()

    def __setitem__(self, key: str, value: float) -> None:
        self.write_entered.set()
        assert self.write_release.wait(timeout=5), "the parked write was never released"
        super().__setitem__(key, value)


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


async def test_a_rebind_flushes_an_add_that_raced_the_swap(tmp_path) -> None:
    """An add that read the displaced store is flushed with it, never stranded after:
    the write lock serializes the add with the binding publish (kills the
    unlocked-fast-path mutant, which lands the increment in the flushed store)."""
    displaced = _ParkedAdd(tmp_path / "displaced.db")
    store = MetricsStore(counters=displaced)
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    errors: list[BaseException] = []
    adder = threading.Thread(target=store.record_admin_auth_failure)
    binder = _bind_in_thread(store, replacement, errors)
    try:
        adder.start()
        await await_until(displaced.entered.is_set, "the add never parked")
        binder.start()
        # Fixed: the adder holds the write lock, so the bind cannot publish yet.
        # Unfixed: the bind publishes and flushes while the add is still parked.
        await await_until(lambda: not binder.is_alive() or store.write_lock_held(), "the bind never resolved")
        displaced.release.set()
        _join(adder)
        _join(binder)

        assert not errors, errors
        assert await displaced.aget(_KEY) == 1.0, "the increment was stranded in the flushed store"
        assert await replacement.aget(_KEY) == 0.0
    finally:
        displaced.release.set()
        displaced.close()
        replacement.close()


async def test_a_reset_never_resurrects_an_increment_racing_it() -> None:
    """The reset's clear is ordered with the local read-modify-write: the increment is
    either reset away or applied after it, never merged onto the cleared total
    (kills the unlocked-clear mutant, which leaves the pre-reset total plus one)."""
    singleton = runtime_metrics.get_metrics()
    previous_store, previous_local = singleton._counters, singleton._local
    local = _ParkedLocal({_KEY: 5.0})
    resetter = threading.Thread(target=singleton.reset)
    incrementer = threading.Thread(target=singleton.record_admin_auth_failure)
    try:
        singleton._counters = None
        singleton._local = local
        resetter.start()
        assert local.clear_entered.wait(timeout=5), "the reset never reached the clear"
        incrementer.start()
        # Fixed: the clear holds the write lock, so the add waits behind it.
        # Unfixed: the add holds the lock mid-RMW, so the clear runs between get and set.
        await await_until(
            lambda: local.write_entered.is_set() or singleton.write_lock_held(), "the race never resolved"
        )
        local.clear_release.set()
        assert local.clear_done.wait(timeout=5), "the clear never finished"
        local.write_release.set()
        resetter.join(timeout=30)
        incrementer.join(timeout=30)
        assert not resetter.is_alive() and not incrementer.is_alive(), "a parked event was never released"

        assert singleton.local_counters == {_KEY: 1.0}, "the reset resurrected a pre-reset total"
    finally:
        local.clear_release.set()
        local.write_release.set()
        resetter.join(timeout=30)
        incrementer.join(timeout=30)
        singleton._counters = previous_store
        singleton._local = previous_local


async def test_warm_add_racing_bind_never_crosses_the_series_cap(tmp_path) -> None:
    """A warm caller add is atomic with the bind's cache clear and store swap: the add
    lands in the store it looked up against, so a replacement already holding the 256
    caller series is never pushed to 257 (kills the unlocked warm lookup plus add)."""
    old = CoordinationCounters(tmp_path / "old.db")
    replacement = CoordinationCounters(tmp_path / "replacement.db")
    store = _SignallingBindMetrics(old)
    parked: _ParkedWarmLookup | None = None
    warm_errors: list[BaseException] = []
    errors: list[BaseException] = []
    warm: threading.Thread | None = None
    binder: threading.Thread | None = None

    def observe_warm() -> None:
        try:
            asyncio.run(store.observe_crawl(caller_id="warm"))
        except Exception as exc:  # the failure IS the result
            warm_errors.append(exc)

    try:
        await replacement.a_add_many({f"caller:seed-{index}": 1.0 for index in range(256)})
        await store.observe_crawl(caller_id="warm")  # warm entry on the old store
        parked = _ParkedWarmLookup(store._known_series)
        store._known_series = parked
        warm = threading.Thread(target=observe_warm)
        warm.start()
        assert parked.entered.wait(timeout=5), "the warm lookup never parked"
        binder = _bind_in_thread(store, replacement, errors)
        binder.start()
        # Fixed: the parked lookup holds the write lock, so this is already true. Unfixed:
        # only the binder's own lock/publish satisfies it, after the bind landed.
        await await_until(
            lambda: store.bind_called.is_set() and (store.counters is replacement or store.write_lock_held()),
            "the bind never reached its publish or blocked on the write lock",
        )
        parked.release.set()
        _join(warm)
        _join(binder)

        assert not warm_errors, warm_errors
        assert not errors, errors
        counts = (await store.snapshot()).caller_counts
        assert len(counts) == 256, (
            f"the racing warm add pushed the replacement store past the cap: {len(counts)}"
        )
        assert await old.aget("caller:warm") == 2.0, (
            "the racing warm add did not land on the store it looked up"
        )
    finally:
        if parked is not None:
            parked.release.set()
        for thread in (warm, binder):
            if thread is not None:
                thread.join(timeout=30)
        old.close()
        replacement.close()
