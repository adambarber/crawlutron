"""The admission doors, held open: a store insert that reports and parks on demand.

The insert's transaction is the admit decision, so a parked insert is the one state a
count-once row must observe.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from crawlutron.storage.job_store import CrawlJobState, JobStore

__all__ = ["ParkHooks", "parked_create", "parked_insert"]


@dataclass(frozen=True)
class ParkHooks:
    """Callbacks around one parked insert: observe or hold it before and after the write."""

    before: Callable[[], None] | None = None
    park: Callable[[], Awaitable[None]] | None = None
    observe: Callable[[CrawlJobState], None] | None = None
    after: Callable[[CrawlJobState], Awaitable[None]] | None = None


class _ParkedDoor:
    """One store write observed or held at ParkHooks' four seams."""

    def __init__(self, write: Callable[..., Awaitable[CrawlJobState]], hooks: ParkHooks) -> None:
        self._write = write
        self._hooks = hooks

    async def __call__(self, *args, **kwargs) -> CrawlJobState:
        if self._hooks.before is not None:
            self._hooks.before()
        if self._hooks.park is not None:
            await self._hooks.park()
        job = await self._write(*args, **kwargs)
        if self._hooks.observe is not None:
            self._hooks.observe(job)
        if self._hooks.after is not None:
            await self._hooks.after(job)
        return job


def parked_insert(
    store: JobStore,
    hooks: ParkHooks | None = None,
) -> Callable[..., Awaitable[CrawlJobState]]:
    """The async door's insert, reporting each committed row and holding it when asked.

    ``before``/``park`` run ahead of the write and ``observe``/``after`` behind it: the
    insert's own transaction is the admit window, so both sides are observable.
    """
    return _ParkedDoor(store.acreate_single_shot, hooks or ParkHooks())


def parked_create(
    store: JobStore,
    hooks: ParkHooks | None = None,
) -> Callable[..., Awaitable[CrawlJobState]]:
    """The whole-site door's insert, reporting each committed row and holding it when asked."""
    return _ParkedDoor(store.acreate, hooks or ParkHooks())
