"""The scope's shutdown doors are bounded: one stuck task names its refusal.

Issue #1644: ``__aexit__`` awaited every registered task with no bound; one
stuck sweep tick then hung the whole shutdown unwind.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import (
    Grace,
    NamedRegistry,
    RefusalReason,
    ScopeRefused,
    TaskScope,
)
from tests._clocks import HANG_GUARD_SECONDS
from tests._support._doors import _GENERAL_ONE, _finish, _live
from tests._support._gate_factory import build_gate


async def _ignores_first_cancel(started: asyncio.Event) -> None:
    started.set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        await asyncio.Event().wait()


async def _finishes_on_cancel(started: asyncio.Event) -> None:
    started.set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        return


def _process(grace: Grace | None = None) -> TaskScope:
    """A lease-free process scope with its own bounded named registry."""
    return TaskScope.process(
        registry=NamedRegistry("process:exit-bound", Count(2), Duration(0.25)),
        grace=grace or Grace(0.01),
    )


async def _kill(task: asyncio.Task[object]) -> None:
    """Force one stuck task down so a red assertion never leaks it into the suite."""
    task.cancel()
    await asyncio.wait({task}, timeout=HANG_GUARD_SECONDS)
    assert task.done(), "a forced-down task must not survive the kill"


async def test_the_exit_door_refuses_by_name_instead_of_waiting_forever():
    scope = _process()
    started = asyncio.Event()
    handle = await scope.spawn(lambda: _ignores_first_cancel(started))
    try:
        await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
        with pytest.raises(ScopeRefused) as caught:
            await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
        assert caught.value.reason is RefusalReason.RESOURCE_PRESSURE
        assert isinstance(caught.value.retry_after, Duration)
        assert caught.value.retry_after == Duration(0.01)
        assert scope.registry.active.value == 1, "a task still running keeps its slot"
    finally:
        await _kill(handle.task)


async def test_the_lease_is_released_before_the_exit_door_refuses():
    gate, _ = build_gate()
    cm, granted = await _live(gate, _GENERAL_ONE)
    scope = TaskScope(
        granted=granted,
        registry=NamedRegistry("ratelimit:anon:ip-address", Count(2), Duration(0.25)),
        grace=Grace(0.01),
    )
    started = asyncio.Event()
    handle = await scope.spawn(lambda: _ignores_first_cancel(started))
    try:
        await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
        with pytest.raises(ScopeRefused):
            await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
        assert granted.lease.release() is False, (
            "the exit door must release the lease even when it refuses a stuck task"
        )
    finally:
        await _kill(handle.task)
        await _finish(cm)


async def test_the_exit_door_still_joins_a_task_that_finishes_inside_grace():
    scope = _process(Grace(5.0))
    started = asyncio.Event()
    handle = await scope.spawn(lambda: _finishes_on_cancel(started))
    await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
    await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
    assert handle.task.done()
    assert scope.registry.active.value == 0


async def test_a_second_exit_after_a_refusal_joins_the_settled_task():
    scope = _process()
    started = asyncio.Event()
    handle = await scope.spawn(lambda: _ignores_first_cancel(started))
    await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
    with pytest.raises(ScopeRefused):
        await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
    await _kill(handle.task)
    await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
    assert scope.registry.active.value == 0


async def test_a_stop_cancelled_mid_wait_still_releases_the_slot_on_completion():
    scope = _process(Grace(5.0))
    started = asyncio.Event()
    handle = await scope.spawn(lambda: _ignores_first_cancel(started))
    await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
    stopper = asyncio.create_task(scope.stop(handle, Grace(5.0)))
    await asyncio.sleep(0)  # the stopper cancelled the task and is now waiting on it
    stopper.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stopper, timeout=HANG_GUARD_SECONDS)
    await _kill(handle.task)
    assert scope.registry.active.value == 0, "a stop cancelled mid-wait leaked the registry slot"
