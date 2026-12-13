"""Pure task-lifetime door: spawn registers real asyncio tasks under a live lease.

Stop and scope exit return a slot and the lease only when the task is actually done;
a task that outlives the grace window keeps both until its own completion returns them.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from crawlutron_admit.values import Count, Duration, Granted

__all__ = ["Grace", "Handle", "NamedRegistry", "RefusalReason", "ScopeRefused", "TaskScope"]

_MAX_GRACE = 60.0


class RefusalReason(enum.StrEnum):
    """The closed reason vocabulary a scope refusal surfaces."""

    TARGET_NOT_REGISTERED = "target_not_registered"
    RESOURCE_PRESSURE = "resource_pressure"


class ScopeRefused(Exception):
    """A non-empty typed refusal: reason, limit, and a bounded retry-after."""

    def __init__(self, *, reason: RefusalReason, limit: Count, retry_after: Duration) -> None:
        super().__init__(f"admission refused: {reason.value}")
        self.reason = reason
        self.limit = limit
        self.retry_after = retry_after


class Grace:
    """A bounded stop wait in seconds: 0 <= value <= _MAX_GRACE, finite."""

    __slots__ = ("_duration",)

    def __init__(self, value: float) -> None:
        duration = Duration(value)
        if duration.value > _MAX_GRACE:
            raise ValueError(f"Grace must be <= {_MAX_GRACE}, got {duration.value!r}")
        self._duration = duration

    @property
    def value(self) -> float:
        return self._duration.value


@dataclass(frozen=True, slots=True)
class Handle:
    """The typed identity of a task registered under a scope's lease."""

    id: str
    task: asyncio.Task[Any]


class NamedRegistry:
    """A pure, named admission registry with its own limit and retry hint."""

    __slots__ = ("_name", "_limit", "_retry_after", "_active")

    def __init__(self, name: str, limit: Count, retry_after: Duration) -> None:
        if not name:
            raise ValueError("NamedRegistry requires a non-empty name")
        self._name = name
        self._limit = limit
        self._retry_after = retry_after
        self._active = 0

    @property
    def name(self) -> str:
        return self._name

    @property
    def limit(self) -> Count:
        return self._limit

    @property
    def retry_after(self) -> Duration:
        return self._retry_after

    @property
    def active(self) -> Count:
        return Count(self._active)

    def admit(self) -> None:
        """Consume one slot or refuse with reason, limit and retry-after."""
        if self._active >= self._limit.value:
            raise ScopeRefused(
                reason=RefusalReason.RESOURCE_PRESSURE,
                limit=self._limit,
                retry_after=self._retry_after,
            )
        self._active += 1

    def release(self) -> None:
        """Return one slot, refusing to underflow the registry."""
        if self._active <= 0:
            raise ValueError("NamedRegistry.release underflow: no active slot")
        self._active -= 1


class TaskScope:
    """Two verbs over a lease or a process marker: spawn registers, stop closes.

    A slot AND the lease are released only when every admitted task is actually done;
    on timeout the handle stays registered and its completion returns both.
    """

    __slots__ = (
        "_granted",
        "_registry",
        "_grace",
        "_handles",
        "_stopped",
        "_released",
        "_counter",
        "_observer",
        "_exited",
        "_lease_released",
        "_lease_work_completed",
    )

    def __init__(
        self,
        *,
        granted: Granted | None,
        registry: NamedRegistry,
        grace: Grace,
        observer: Callable[[BaseException], None] | None = None,
    ) -> None:
        self._granted = granted
        self._registry = registry
        self._grace = grace
        self._observer = observer
        self._handles: dict[str, Handle] = {}
        self._stopped: set[str] = set()
        self._released: set[str] = set()
        self._counter = 0
        self._exited = False
        self._lease_released = False
        self._lease_work_completed = True

    @classmethod
    def process(
        cls,
        *,
        registry: NamedRegistry,
        grace: Grace,
        observer: Callable[[BaseException], None] | None = None,
    ) -> TaskScope:
        """Build a lease-free scope for long-lived process work."""
        return cls(granted=None, registry=registry, grace=grace, observer=observer)

    @property
    def registry(self) -> NamedRegistry:
        return self._registry

    def _register(self, task: asyncio.Task[Any]) -> Handle:
        """Give an admitted task a typed identity under this scope."""
        self._counter += 1
        handle = Handle(id=f"handle-{self._counter}", task=task)
        self._handles[handle.id] = handle
        return handle

    def _claim(self, handle: Handle) -> bool:
        """Detach a live handle; False when already stopped, refuse when foreign."""
        if handle.id in self._handles:
            del self._handles[handle.id]
            self._stopped.add(handle.id)
            return True
        if handle.id in self._stopped:
            return False
        raise ScopeRefused(
            reason=RefusalReason.TARGET_NOT_REGISTERED,
            limit=self._registry.limit,
            retry_after=self._registry.retry_after,
        )

    def _release_handle(self, handle: Handle) -> None:
        """Release a completed handle's slot and report its failure, exactly once."""
        if handle.id in self._released:
            return
        self._released.add(handle.id)
        self._handles.pop(handle.id, None)
        self._stopped.add(handle.id)
        self._registry.release()
        self._report_failure(handle)
        if self._exited and self._registry.active.value == 0:
            self._release_lease_once(work_completed=self._lease_work_completed)

    def _release_lease_once(self, *, work_completed: bool) -> None:
        """Return the scope's lease exactly once: the exit door or the last task owns it."""
        if self._granted is None or self._lease_released:
            return
        self._lease_released = True
        self._granted.lease.release(work_completed=work_completed)

    def _report_failure(self, handle: Handle) -> None:
        """Hand a finished task's exception to the observer; an unobserved one stays asyncio's."""
        if self._observer is None or not handle.task.done() or handle.task.cancelled():
            return
        error = handle.task.exception()
        if error is not None:
            self._observer(error)

    def _schedule_release_on_done(self, handle: Handle) -> None:
        """Attach a done callback that releases the slot exactly once when the task finishes."""

        def _on_done(_task: asyncio.Task[Any]) -> None:
            self._release_handle(handle)

        handle.task.add_done_callback(_on_done)

    def spawn_now(self, factory: Callable[[], Coroutine[Any, Any, Any]]) -> Handle:
        """Admit and register a task from sync code already on the event loop."""
        self._registry.admit()
        try:
            task = asyncio.create_task(factory())
        except BaseException:
            self._registry.release()
            raise
        return self._register(task)

    async def spawn(self, factory: Callable[[], Coroutine[Any, Any, Any]]) -> Handle:
        """Admit, then register a real asyncio task built from the factory."""
        return self.spawn_now(factory)

    def adopt(self, task: asyncio.Task[Any]) -> Handle:
        """Register an already-running task from the legacy door for door retire."""
        self._registry.admit()
        return self._register(task)

    def stop_now(self, handle: Handle) -> None:
        """Cancel a task; if already done, release via door; otherwise release via done callback."""
        if not self._claim(handle):
            return
        if handle.task.done():
            self._release_handle(handle)
        else:
            handle.task.cancel()
            self._schedule_release_on_done(handle)

    async def stop(self, handle: Handle, grace: Grace) -> None:
        """Cancel and await a registered task; release its slot only when done.

        On timeout, the handle stays registered and the slot is held. A done callback
        will release the slot when the task eventually finishes.
        """
        if handle.id in self._stopped:
            return
        if handle.id not in self._handles:
            raise ScopeRefused(
                reason=RefusalReason.TARGET_NOT_REGISTERED,
                limit=self._registry.limit,
                retry_after=self._registry.retry_after,
            )

        if not await self._cancel_and_wait(handle, grace):
            # Timed out: the handle stays registered, and the release rides its completion.
            raise ScopeRefused(
                reason=RefusalReason.RESOURCE_PRESSURE,
                limit=self._registry.limit,
                retry_after=Duration(grace.value),
            )
        # Task completed within grace: claim and release via door (idempotent)
        if self._claim(handle):
            self._release_handle(handle)
        with contextlib.suppress(Exception, asyncio.CancelledError):
            handle.task.result()

    async def _cancel_and_wait(self, handle: Handle, grace: Grace) -> bool:
        """Cancel the handle's task and wait out ``grace``; True when it finished.

        The release rides the task's completion and is attached BEFORE the wait:
        a caller cancelled mid-wait still frees the slot when the task ends.
        """
        self._schedule_release_on_done(handle)
        handle.task.cancel()
        _done, pending = await asyncio.wait({handle.task}, timeout=grace.value)
        return not pending

    async def _wait_handle(self, handle: Handle, grace: Grace) -> bool:
        """Wait ``grace`` for a handle's task to complete; True when it did.

        A task still running when the grace expires keeps its slot and its
        release-on-done callback, so a later completion still frees it.
        """
        if handle.id in self._stopped:
            return True
        if handle.id not in self._handles:
            return True
        if not await self._cancel_and_wait(handle, grace):
            return False
        # Release via the idempotent door
        if self._claim(handle):
            self._release_handle(handle)
        return True

    async def __aenter__(self) -> TaskScope:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        """Stop every registered task within the scope's grace, then release the lease.

        One stuck task cannot hang exit: it is named by a RESOURCE_PRESSURE refusal
        after every sibling was stopped, and it keeps the lease until it finishes.
        """
        refused: ScopeRefused | None = None
        self._exited = True
        try:
            for handle in list(self._handles.values()):
                if await self._wait_handle(handle, self._grace):
                    continue
                if refused is None:
                    refused = ScopeRefused(
                        reason=RefusalReason.RESOURCE_PRESSURE,
                        limit=self._registry.limit,
                        retry_after=Duration(self._grace.value),
                    )
        finally:
            # A refused or still-running exit advanced no work, so it must not mask a stall.
            self._lease_work_completed = refused is None and self._registry.active.value == 0
            if self._registry.active.value == 0:
                self._release_lease_once(work_completed=self._lease_work_completed)
        if refused is not None:
            raise refused
