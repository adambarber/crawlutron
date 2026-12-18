"""The resource lifecycle: one declared release path, one deferred-close owner.

The owner below is the ONE scheduler for "close this later, on the running
loop": a strong ref so asyncio cannot GC the task, failure logged not silent.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, Protocol, cast, runtime_checkable

from crawlutron.runtime import process_state

__all__ = [
    "DeferredClose",
    "ResourceLifecycle",
    "clear_declined_closes",
    "declined_closes",
    "record_declined_close",
]

_logger = logging.getLogger(__name__)

#: One drain round's budget: a wedged aclose must not hang shutdown forever.
_DRAIN_BUDGET_SECONDS = 10.0

#: Declined close attempts, ``(reason, resource_kind)`` -> count. A decline is
#: a handled state, not a warning: tests assert on this record (#643).
_DECLINED_CLOSES: dict[tuple[str, str], int] = {}


def record_declined_close(reason: str, resource_kind: str) -> None:
    """Count one declined schedule attempt; the record replaces the printed warning."""
    key = (reason, resource_kind)
    _DECLINED_CLOSES[key] = _DECLINED_CLOSES.get(key, 0) + 1


def declined_closes() -> dict[tuple[str, str], int]:
    """The decline record, for tests asserting a close was declined and why."""
    return dict(_DECLINED_CLOSES)


def clear_declined_closes() -> None:
    """The record's reset door: tests and the reset family empty it between cases."""
    _DECLINED_CLOSES.clear()


@runtime_checkable
class ResourceLifecycle(Protocol):
    """A resource the service holds that a caller must be able to release."""

    def close(self) -> Awaitable[None] | None:
        """Release the held resource. Idempotent: a second call releases nothing."""
        ...


class DeferredClose[T]:
    """Owns deferred closes for one resource family: schedule, drain, forget.

    ``is_closed`` is required -- only the owner knows how a kind reports closed,
    so the generic owner never guesses. A drain joins closes scheduled mid-drain.
    """

    def __init__(
        self,
        *,
        aclose: Callable[[T], Awaitable[None]],
        is_closed: Callable[[T], bool] = lambda resource: False,
        log: logging.Logger = _logger,
        drain_budget_seconds: float = _DRAIN_BUDGET_SECONDS,
        max_pending: int | None = None,
        on_evict: Callable[[T], None] | None = None,
    ) -> None:
        self._aclose = aclose
        self._is_closed = is_closed
        self._log = log
        self._drain_budget_seconds = drain_budget_seconds
        self._max_pending = max_pending
        self._on_evict = on_evict
        self._pending: dict[asyncio.Task[None], T] = {}
        self._settling: dict[asyncio.Task[None], T] = {}

    @property
    def pending_count(self) -> int:
        """Closes still owned: live tasks plus cancelled tasks awaiting settlement."""
        return len(self._pending) + len(self._settling)

    def _forget(self, task: asyncio.Task[None]) -> None:
        """Drop a finished task from both live and settling ownership."""
        self._pending.pop(task, None)
        self._settling.pop(task, None)

    def _request_cancel(self, task: asyncio.Task[None]) -> None:
        """Cancel one live task through the single deferral cancel site."""
        if not task.done():
            task.cancel()

    def _make_room(self) -> None:
        """Evict the oldest live close when the bounded owner is full."""
        if self._max_pending is None:
            return
        while len(self._pending) >= self._max_pending and self._pending:
            task, resource = next(iter(self._pending.items()))
            del self._pending[task]
            if task.done():
                continue
            self._settling[task] = resource
            if self._on_evict is not None:
                self._on_evict(resource)
            self._request_cancel(task)

    def schedule(self, resource: T, *, skip_if_closed: bool = True) -> None:
        """Schedule ``aclose(resource)`` on the running loop; no loop, or a loop
        mid-shutdown, declines honestly -- the caller's own teardown reclaims.
        Declines are RECORDED, not printed (#643 warning-zero).
        """
        if skip_if_closed and self._is_closed(resource):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            record_declined_close("no_loop", type(resource).__name__)
            return
        if loop.is_closed():
            record_declined_close("loop_closed", type(resource).__name__)
            return
        self._make_room()
        task = loop.create_task(self._guarded(resource))
        self._pending[task] = resource
        task.add_done_callback(self._forget)

    async def _guarded(self, resource: T) -> None:
        try:
            await self._aclose(resource)
        except Exception as e:
            self._log.warning("deferred_close_failed", extra={"error": str(e)})

    def _name_failures(self, tasks: Iterable[asyncio.Task[None]]) -> None:
        """Retrieve every finished task's non-cancelled failure and log it."""
        for task in tasks:
            if not task.done() or task.cancelled():
                continue
            error = task.exception()
            if error is not None:
                self._log.warning("deferred_close_failed", extra={"error": str(error)})

    async def _cancel_and_settle(self, tasks: list[asyncio.Task[None]]) -> None:
        """Cancel live tasks, then wait one bounded round for them to settle."""
        for task in tasks:
            self._request_cancel(task)
        done, _unsettled = await asyncio.wait(tasks, timeout=self._drain_budget_seconds)
        self._name_failures(done)

    def cancel_pending(self) -> None:
        """Cancel every live close, keeping its task owned until it settles.

        The state probe stays true over cancelled-but-unsettled tasks, so a reset
        never claims clean over a task the loop has not reaped yet.
        """
        for task, resource in list(self._pending.items()):
            del self._pending[task]
            if task.done():
                self._forget(task)
                continue
            self._settling[task] = resource
            self._request_cancel(task)

    def cancel_and_settle(self, *, budget_seconds: float | None = None) -> None:
        """Sync reset door: cancel every close and settle those that can run here.

        A task on a loop running on another thread stays tracked until that loop
        settles it; a dead loop's stranded task is cancelled and released.
        """
        self.cancel_pending()
        budget = self._drain_budget_seconds if budget_seconds is None else budget_seconds
        by_loop: dict[asyncio.AbstractEventLoop, list[asyncio.Task[None]]] = {}
        for task in [*self._pending, *self._settling]:
            loop = task.get_loop()
            if task.done():
                self._name_failures([task])
                self._forget(task)
            elif loop.is_closed():
                self._request_cancel(task)
                cast("Any", task)._log_destroy_pending = False
                self._forget(task)
            elif loop.is_running():
                continue
            else:
                by_loop.setdefault(loop, []).append(task)
        for loop, tasks in by_loop.items():
            loop.run_until_complete(self._settle_cancelled(tasks, budget))

    async def _settle_cancelled(self, tasks: list[asyncio.Task[None]], budget: float) -> None:
        """Join already-cancelled closes bounded, then run their done callbacks."""
        done, pending = await asyncio.wait(tasks, timeout=budget)
        self._name_failures(done)
        for task in pending:
            self._request_cancel(task)
        await asyncio.sleep(0)

    async def drain(self) -> None:
        """Await every pending close, incl. ones scheduled mid-drain.

        Each round re-snapshots ownership; the ``sleep(0)`` yield keeps the
        done-callbacks from starving. One round is bounded, fail-closed on timeout.
        """
        while tasks := [*self._pending, *self._settling]:
            try:
                done, pending = await asyncio.wait(tasks, timeout=self._drain_budget_seconds)
            except asyncio.CancelledError:
                await self._cancel_and_settle(tasks)
                raise
            self._name_failures(done)
            if pending:
                self._log.warning(
                    "deferred_close_drain_timed_out",
                    extra={"pending": len(pending), "owner": type(self).__name__},
                )
                await self._cancel_and_settle(list(pending))
                return
            await asyncio.sleep(0)


def _reset_declines() -> None:
    """The registry reset: empty the decline record."""
    _DECLINED_CLOSES.clear()


def _has_declines() -> bool:
    """The registry probe: whether any decline is still recorded."""
    return bool(_DECLINED_CLOSES)


process_state.register(__name__, _reset_declines, _has_declines)
