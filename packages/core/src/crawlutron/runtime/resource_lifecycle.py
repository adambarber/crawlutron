"""The resource lifecycle: one declared release path, one deferred-close owner.

The owner below is the ONE scheduler for "close this later, on the running
loop": a strong ref so asyncio cannot GC the task, failure logged not silent.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, Protocol, cast, runtime_checkable

from crawlutron.runtime import process_state

__all__ = [
    "DeferredClose",
    "ResourceLifecycle",
    "clear_declined_closes",
    "declined_closes",
    "last_reset_declined_closes",
    "record_declined_close",
]

_logger = logging.getLogger(__name__)

#: One drain round's budget: a wedged aclose must not hang shutdown forever.
_DRAIN_BUDGET_SECONDS = 10.0

#: Declined close attempts, ``(reason, resource_kind)`` -> count. A decline is
#: a handled state, not a warning: tests assert on this record (#643).
_DECLINED_CLOSES: dict[tuple[str, str], int] = {}
#: Declines retired by the current process-state reset sweep, kept off live state.
_RESET_DECLINES: dict[tuple[str, str], int] = {}
_IN_RESET = False


def record_declined_close(reason: str, resource_kind: str) -> None:
    """Count one declined schedule attempt; the record replaces the printed warning."""
    key = (reason, resource_kind)
    record = _RESET_DECLINES if _IN_RESET else _DECLINED_CLOSES
    record[key] = record.get(key, 0) + 1


def declined_closes() -> dict[tuple[str, str], int]:
    """The decline record, for tests asserting a close was declined and why."""
    return dict(_DECLINED_CLOSES)


def last_reset_declined_closes() -> dict[tuple[str, str], int]:
    """Declines retired during the most recent process-state reset sweep."""
    return dict(_RESET_DECLINES)


def clear_declined_closes() -> None:
    """The record's reset door: tests and the reset family empty it between cases."""
    _DECLINED_CLOSES.clear()
    _RESET_DECLINES.clear()


def _record_loop_closed(resource: object) -> None:
    """Count a close declined because its owning loop is closed."""
    record_declined_close("loop_closed", type(resource).__name__)


def _retire_dead_loop_task(task: asyncio.Task[None]) -> None:
    """Release a pending task whose owning loop is already closed.

    CPython has no public abandon API; dropping the task makes Task.__del__
    report destruction, so this one documented carve-out silences that event.
    """
    cast("Any", task)._log_destroy_pending = False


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
        on_abandon: Callable[[T], None] | None = None,
        on_empty: Callable[[DeferredClose[T]], None] | None = None,
    ) -> None:
        if max_pending is not None and max_pending < 1:
            raise ValueError(f"max_pending must be None or >= 1, got {max_pending}")
        self._aclose = aclose
        self._is_closed = is_closed
        self._log = log
        self._drain_budget_seconds = drain_budget_seconds
        self._max_pending = max_pending
        self._on_evict = on_evict
        self._on_abandon = on_abandon
        self._pending: dict[asyncio.Task[None], T] = {}
        self._settling: dict[asyncio.Task[None], T] = {}
        self._on_empty = on_empty
        self._scheduling = False

    @property
    def pending_count(self) -> int:
        """Closes still owned: live tasks plus cancelled tasks awaiting settlement."""
        return len(self._pending) + len(self._settling)

    def _notify_empty(self) -> None:
        """Notify ``on_empty`` only at a stable zero outside schedule's make-room window."""
        if not self._scheduling and self.pending_count == 0 and self._on_empty is not None:
            self._on_empty(self)

    def _forget(self, task: asyncio.Task[None]) -> None:
        """Drop a finished task from both live and settling ownership."""
        owned = task in self._pending or task in self._settling
        self._pending.pop(task, None)
        self._settling.pop(task, None)
        if owned:
            self._notify_empty()

    def _request_cancel(self, task: asyncio.Task[None]) -> None:
        """Cancel one live task through the single deferral cancel site."""
        if not task.done() and not task.get_loop().is_closed():
            task.cancel()

    def _drop_owned(self, task: asyncio.Task[None], resource: T) -> None:
        """Drop ownership of one task, retiring a closed-loop pending task.

        Closed-loop tasks are retired and recorded loop_closed so dropping them
        cannot emit a pending-task destruction diagnostic.
        """
        self._forget(task)
        if not task.done() and task.get_loop().is_closed():
            _retire_dead_loop_task(task)
            _record_loop_closed(resource)

    def _evict_oldest_pending(self) -> None:
        """Move the oldest live close into settling, cancelling and recording it.

        Bookkeeping completes before the callback, so a raising callback cannot
        drop ownership of a close that is still live.
        """
        task, resource = next(iter(self._pending.items()))
        if task.done():
            self._name_failures([task])
            self._drop_owned(task, resource)
            return
        if task.get_loop().is_closed():
            self._drop_owned(task, resource)
            if self._on_evict is not None:
                self._on_evict(resource)
            return
        del self._pending[task]
        self._settling[task] = resource
        self._request_cancel(task)
        if self._on_evict is not None:
            self._on_evict(resource)

    def _abandon_oldest_settling(self) -> None:
        """Release the oldest cancelled close that has not settled and record it."""
        task, resource = next(iter(self._settling.items()))
        self._drop_owned(task, resource)
        if self._on_abandon is not None:
            self._on_abandon(resource)

    def _make_room(self) -> None:
        """Keep owned closes under the ceiling before another is added.

        Live closes are evicted into settling; unsettled cancelled entries are
        abandoned and recorded instead of retained without bound.
        """
        if self._max_pending is None:
            return
        if len(self._pending) >= self._max_pending:
            self._evict_oldest_pending()
        while self._settling and self.pending_count >= self._max_pending:
            self._abandon_oldest_settling()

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
            _record_loop_closed(resource)
            return
        previous_scheduling = self._scheduling
        self._scheduling = True
        try:
            self._make_room()
            task = loop.create_task(self._guarded(resource))
            self._pending[task] = resource
            task.add_done_callback(self._forget)
        finally:
            self._scheduling = previous_scheduling
            if not previous_scheduling:
                self._notify_empty()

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

    def _running_loop(self) -> asyncio.AbstractEventLoop | None:
        """The loop running on this thread, or None when the thread has none."""
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _retire_done_and_closed(self) -> list[tuple[asyncio.Task[None], T]]:
        """Drop finished and closed-loop owned closes; return the live ones.

        Both reset doors share this partition: failures are logged, closed loops
        release ownership with a recorded loop_closed decline.
        """
        live: list[tuple[asyncio.Task[None], T]] = []
        for task, resource in [*self._pending.items(), *self._settling.items()]:
            if task.done():
                self._name_failures([task])
                self._drop_owned(task, resource)
                continue
            if task.get_loop().is_closed():
                self._drop_owned(task, resource)
                continue
            live.append((task, resource))
        return live

    def _begin_cancel(self, task: asyncio.Task[None], resource: T) -> None:
        """Move one live close into settling and request its cancellation."""
        self._pending.pop(task, None)
        self._settling[task] = resource
        self._request_cancel(task)

    def cancel_pending(self) -> None:
        """Cancel every live close, keeping its task owned until it settles.

        Shares the loop-state partition with cancel_and_settle: closed loops
        record loop_closed, and another thread's running loop stays tracked.
        """
        self._cancel_live_closes()

    def _cancel_live_closes(
        self,
    ) -> tuple[
        asyncio.AbstractEventLoop | None,
        list[tuple[asyncio.AbstractEventLoop, asyncio.Task[None]]],
    ]:
        """Cancel live closes this thread may touch; return running loop and idle targets."""
        running = self._running_loop()
        targets: list[tuple[asyncio.AbstractEventLoop, asyncio.Task[None]]] = []
        for task, resource in self._retire_done_and_closed():
            loop = task.get_loop()
            if loop.is_running() and loop is not running:
                continue
            self._begin_cancel(task, resource)
            if not loop.is_running():
                targets.append((loop, task))
        return running, targets

    def cancel_and_settle(self, *, budget_seconds: float | None = None) -> None:
        """Sync reset door: partition owned closes by loop state before cancel.

        Closed loops release ownership with a recorded decline; running-here
        loops stay tracked; idle loops settle here or on a worker thread.
        """
        budget = self._drain_budget_seconds if budget_seconds is None else budget_seconds
        running, targets = self._cancel_live_closes()
        idle: dict[asyncio.AbstractEventLoop, list[asyncio.Task[None]]] = {}
        worker: dict[asyncio.AbstractEventLoop, list[asyncio.Task[None]]] = {}
        for loop, task in targets:
            if running is None:
                idle.setdefault(loop, []).append(task)
            else:
                worker.setdefault(loop, []).append(task)
        for loop, tasks in idle.items():
            loop.run_until_complete(self._settle_cancelled(tasks, budget))
        for loop, tasks in worker.items():
            self._settle_on_worker(loop, tasks, budget)

    def _settle_on_worker(
        self,
        loop: asyncio.AbstractEventLoop,
        tasks: list[asyncio.Task[None]],
        budget: float,
    ) -> None:
        """Run an idle loop on a worker thread while another loop runs on this thread."""
        failures: list[BaseException] = []
        done = threading.Event()

        def _run() -> None:
            try:
                loop.run_until_complete(self._settle_cancelled(tasks, budget))
            except BaseException as error:  # surface worker failures to the reset caller
                failures.append(error)
            finally:
                done.set()

        worker = threading.Thread(target=_run, daemon=True, name="deferred-close-settle")
        worker.start()
        done.wait()
        if failures:
            raise failures[0]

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
    """The registry reset: empty live declines and capture reset-time ones."""
    global _IN_RESET
    _DECLINED_CLOSES.clear()
    _RESET_DECLINES.clear()
    _IN_RESET = True


def _finish_reset_declines() -> None:
    """The registry finalizer: end reset-time capture after every owner sweep."""
    global _IN_RESET
    _IN_RESET = False


def _has_declines() -> bool:
    """The registry probe: whether any live decline is still recorded."""
    return bool(_DECLINED_CLOSES)


process_state.register(__name__, _reset_declines, _has_declines, finalizer=_finish_reset_declines)
