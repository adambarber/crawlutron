"""Shared doubles and thread helpers for the metrics rebind and counter teardown suites."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path

from crawlutron.runtime import metrics as runtime_metrics
from crawlutron.runtime.metrics import MetricsStore
from crawlutron.storage.coordination_counters import CoordinationCounters
from tests._clocks import await_until

__all__ = [
    "ArmedCounterStore",
    "CoordinationCounters",
    "CountingCounterStore",
    "MetricsStore",
    "ParkedCounterStore",
    "await_until",
    "bind_in_thread",
    "join_thread",
    "runtime_metrics",
]


def bind_in_thread(
    store: MetricsStore, counters: CoordinationCounters, errors: list[BaseException]
) -> threading.Thread:
    """Bind ``counters`` on its own event loop, recording any failure instead of losing it."""

    def rebind() -> None:
        try:
            asyncio.run(store.bind_counters(counters))
        except Exception as exc:  # the failure IS the result
            errors.append(exc)

    return threading.Thread(target=rebind)


def join_thread(thread: threading.Thread) -> None:
    """Join inside a hang guard: a parked event never released fails here by name."""
    thread.join(timeout=30)
    assert not thread.is_alive(), "the thread never finished: a parked event was not released"


class ParkedCounterStore(CoordinationCounters):
    """A counters store holding one operation at an entered/release gate."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()

    def _park(self, message: str) -> None:
        self.entered.set()
        assert self.release.wait(timeout=5), message


class ArmedCounterStore(CoordinationCounters):
    """A counters store whose next batched add raises until disarmed."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.armed = True

    def add_many(self, deltas: Mapping[str, float]) -> None:
        if self.armed:
            raise sqlite3.OperationalError("database is locked")
        super().add_many(deltas)


class CountingCounterStore(CoordinationCounters):
    """A shared store that counts how many batched transactions it committed."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.batches = 0

    def add_many(self, deltas: Mapping[str, float]) -> None:
        self.batches += 1
        super().add_many(deltas)
