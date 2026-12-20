"""Shared doubles and scope helpers for the task-scope admission suites."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, Handle, NamedRegistry, RefusalReason, ScopeRefused, TaskScope
from tests._clocks import HANG_GUARD_SECONDS
from tests._support._doors import _GENERAL_ONE, _finish, _live
from tests._support._gate_factory import build_gate


async def never() -> None:
    await asyncio.Event().wait()


async def _park_until_cancel(started: asyncio.Event, *, wait_again: bool) -> None:
    started.set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        if wait_again:
            await asyncio.Event().wait()


async def ignores_first_cancel(started: asyncio.Event) -> None:
    await _park_until_cancel(started, wait_again=True)


async def finishes_on_cancel(started: asyncio.Event) -> None:
    await _park_until_cancel(started, wait_again=False)


async def completes_on_cancel() -> None:
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        pass  # Allow cancellation to complete the task


async def blocks_until_cancelled(started: asyncio.Event) -> None:
    """A task that lets the cancellation through instead of catching it."""
    started.set()
    await asyncio.Event().wait()


async def fails_on_cancel(started: asyncio.Event) -> None:
    """A task that answers its cancellation with a real failure."""
    started.set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        raise ValueError("teardown defect") from None


async def swallows_one_cancel_then_waits(started: asyncio.Event, release: asyncio.Event) -> None:
    """A task that answers its first cancel by keeping on, until the test releases it."""
    started.set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        await release.wait()


async def fails_at_once() -> None:
    """A task that dies before the exit door ever waits for it."""
    raise ValueError("work failed before the exit door")


async def assert_unregistered_refused(scope: TaskScope) -> None:
    """Stopping a never-registered handle refuses with the registry's typed fields."""
    stray = asyncio.create_task(never())
    foreign = Handle(id="never-registered", task=stray)
    try:
        with pytest.raises(ScopeRefused) as caught:
            await scope.stop(foreign, Grace(0.1))
        assert caught.value.reason is RefusalReason.TARGET_NOT_REGISTERED
        assert caught.value.limit == scope.registry.limit
        assert caught.value.retry_after == scope.registry.retry_after
    finally:
        stray.cancel()
        await asyncio.wait_for(asyncio.gather(stray, return_exceptions=True), HANG_GUARD_SECONDS)


def _registry() -> NamedRegistry:
    return NamedRegistry("ratelimit:anon:ip-address", Count(2), Duration(0.25))


def process_scope(limit: int = 2, *, name: str = "process:sweep", grace: Grace | None = None) -> TaskScope:
    """A lease-free process scope with its own bounded named registry."""
    return TaskScope.process(
        registry=NamedRegistry(name, Count(limit), Duration(0.25)),
        grace=grace or Grace(0.1),
    )


def observed_process_scope(observer, *, name: str, grace: Grace) -> TaskScope:
    """A process scope whose finished-task failures reach ``observer``."""
    return TaskScope.process(
        registry=NamedRegistry(name, Count(2), Duration(0.25)),
        grace=grace,
        observer=observer,
    )


async def _build_scope(grace: Grace | None):
    gate, handles = build_gate()
    cm, granted = await _live(gate, _GENERAL_ONE)
    scope = TaskScope(granted=granted, registry=_registry(), grace=grace or Grace(0.1))
    return cm, scope, gate, granted, handles


async def fresh_scope(grace: Grace | None = None):
    """A live grant, its exit door, and a scope riding the grant's lease."""
    cm, scope, gate, granted, _ = await _build_scope(grace)
    return cm, scope, gate, granted


async def fresh_scope_with_handles(grace: Grace | None = None):
    """The same leased scope plus the gate's handle window for progress assertions."""
    return await _build_scope(grace)


@asynccontextmanager
async def lease_scope(grace: Grace | None = None):
    """A fresh leased scope whose exit door and lease are always closed on the way out."""
    cm, scope, _gate, granted, _handles = await _build_scope(grace)
    try:
        yield cm, scope, granted
    finally:
        await scope.__aexit__(None, None, None)
        await _finish(cm)


@asynccontextmanager
async def process_scope_context(limit: int = 2, *, name: str = "process:sweep", grace: Grace | None = None):
    """A process scope that exits on the way out of the block."""
    scope = process_scope(limit, name=name, grace=grace)
    try:
        yield scope
    finally:
        await scope.__aexit__(None, None, None)


async def exit_scope(scope, cm) -> None:
    """Exit the scope and close its lease."""
    await scope.__aexit__(None, None, None)
    await _finish(cm)


async def kill_task(task: asyncio.Task[object]) -> None:
    """Force one stuck task down so a red assertion never leaks it into the suite."""
    task.cancel()
    await asyncio.wait({task}, timeout=HANG_GUARD_SECONDS)
    assert task.done(), "a forced-down task must not survive the kill"


@asynccontextmanager
async def stuck_task(scope, guard: float = HANG_GUARD_SECONDS):
    """A task parked ignoring its first cancel, killed on the way out of the block."""
    started = asyncio.Event()
    handle = await scope.spawn(lambda: ignores_first_cancel(started))
    try:
        await asyncio.wait_for(started.wait(), guard)
        yield handle
    finally:
        await kill_task(handle.task)


async def refuse_exit(scope, guard: float = HANG_GUARD_SECONDS) -> ScopeRefused:
    """The exit door refusing by name within the guard."""
    with pytest.raises(ScopeRefused) as caught:
        await asyncio.wait_for(scope.__aexit__(None, None, None), guard)
    return caught.value


async def refuse_stop(scope, handle, grace: Grace, guard: float = HANG_GUARD_SECONDS) -> ScopeRefused:
    """The stop door refusing by name within the guard."""
    with pytest.raises(ScopeRefused) as caught:
        await asyncio.wait_for(scope.stop(handle, grace), guard)
    return caught.value


def assert_task_is_registered_live(handle, scope) -> None:
    """One spawned handle is a live task in the all-tasks set with its slot held."""
    assert isinstance(handle.task, asyncio.Task)
    assert handle.task in asyncio.all_tasks()
    assert scope.registry.active.value == 1


async def spawn_and_stop(scope, grace: Grace | None = None):
    """Spawn the never-settling task and stop it through the scope's stop door."""
    handle = await scope.spawn(never)
    await scope.stop(handle, grace or Grace(0.1))
    return handle


async def spawn_two_and_exit(scope):
    """Spawn two never-settling tasks and run the scope's exit door."""
    first = await scope.spawn(never)
    second = await scope.spawn(never)
    await scope.__aexit__(None, None, None)
    return first, second


async def assert_lease_released(scope, granted, cm) -> None:
    """The exit released the lease and left the scope's slots free."""
    assert scope.registry.active.value == 0
    assert granted.lease.release() is False
    await _finish(cm)
