"""The host pins and observation doors shared by the derived-cap test modules."""

from __future__ import annotations

import asyncio
import types
from dataclasses import dataclass

import pytest

import crawlutron.runtime.pressure_sizing as rp
import crawlutron.runtime.resource_budget as rb
from crawlutron.runtime import process_state

GIB = 1024**3


@dataclass(frozen=True)
class FakeStats:
    """The single-field memory reading the sizing seam consumes: the ceiling in bytes."""

    total_bytes: int


def host(monkeypatch: pytest.MonkeyPatch, *, cpus: float, ram: int) -> None:
    """Pin the two senses the sizing reads: the CPU allowance and the RAM limit.

    The derived-value memos are cleared first: a pin installed under a populated memo
    would have no effect, and saying so here keeps the harness from depending on fixture order.
    """
    process_state.reset_all_process_state()
    monkeypatch.setattr(rb, "read_cpu_quota", lambda: cpus)
    for module in (rp, rb):
        monkeypatch.setattr(module, "read_memory_stats", lambda: FakeStats(ram))


async def drained_width(semaphore: asyncio.Semaphore) -> int:
    """The width a live semaphore admits, read through public acquire/locked."""
    taken = 0
    while not semaphore.locked():
        await semaphore.acquire()
        taken += 1
    return taken


def semaphore_width(runner: types.ModuleType, settings: object | None = None) -> int:
    """The width the live semaphore was built at, read through public acquire/locked."""

    async def _read() -> int:
        return await drained_width(runner.async_crawl_semaphore(settings))

    return asyncio.run(_read())
