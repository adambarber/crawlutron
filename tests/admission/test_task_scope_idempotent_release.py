"""TaskScope idempotent release tests for issue #1590."""

from __future__ import annotations

import asyncio

import pytest

from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import (
    Grace,
    Handle,
    NamedRegistry,
    RefusalReason,
    ScopeRefused,
    TaskScope,
)
from tests._clocks import HANG_GUARD_SECONDS
from tests._support._doors import _GENERAL_ONE, _finish, _live
from tests._support._gate_factory import build_gate


async def _fresh():
    """A live grant, its exit door, and a scope riding the grant's lease."""
    gate, _ = build_gate()
    cm, granted = await _live(gate, _GENERAL_ONE)
    registry = NamedRegistry("ratelimit:anon:ip-address", Count(2), Duration(0.25))
    scope = TaskScope(granted=granted, registry=registry, grace=Grace(0.1))
    return cm, scope, gate, granted


async def _never() -> None:
    await asyncio.Event().wait()


async def _ignores_first_cancel(started: asyncio.Event) -> None:
    started.set()
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        await asyncio.Event().wait()


def _process(limit: int = 2) -> TaskScope:
    """A lease-free process scope with its own bounded named registry."""
    return TaskScope.process(
        registry=NamedRegistry("process:sweep", Count(limit), Duration(0.25)),
        grace=Grace(0.1),
    )


async def _completes_on_cancel() -> None:
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        pass  # Allow cancellation to complete the task


def test_stop_timeout_keeps_slot_and_handle_registered():
    """Limit-1: stop times out -> registry.active still 1, handle tracked, second spawn refused."""

    async def run() -> None:
        scope = _process(limit=1)
        started = asyncio.Event()
        try:
            handle = await scope.spawn(lambda: _ignores_first_cancel(started))
            await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
            # stop times out, should raise ScopeRefused but keep slot
            with pytest.raises(ScopeRefused) as caught:
                await asyncio.wait_for(scope.stop(handle, Grace(0.01)), HANG_GUARD_SECONDS)
            assert caught.value.reason is RefusalReason.RESOURCE_PRESSURE
            # Slot should still be held
            assert scope.registry.active.value == 1
            # Handle should still be tracked
            assert handle.id in scope._handles
            # Second spawn should be refused
            with pytest.raises(ScopeRefused):
                await scope.spawn(_never)
            # Now let the task complete
            handle.task.cancel()
            await asyncio.wait_for(asyncio.gather(handle.task, return_exceptions=True), HANG_GUARD_SECONDS)
            # After completion, slot should be free via done callback
            assert scope.registry.active.value == 0
        finally:
            await scope.__aexit__(None, None, None)

    asyncio.run(run())


def test_stop_timeout_then_stop_now_no_double_release():
    """Stop timeout schedules done callback; stop_now claims and schedules second.
    Both callbacks fire; idempotent release door prevents underflow."""

    async def run() -> None:
        scope = _process(limit=1)
        started = asyncio.Event()
        try:
            handle = await scope.spawn(lambda: _ignores_first_cancel(started))
            await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
            # stop times out, schedules done callback, keeps slot
            with pytest.raises(ScopeRefused):
                await asyncio.wait_for(scope.stop(handle, Grace(0.01)), HANG_GUARD_SECONDS)
            assert scope.registry.active.value == 1
            assert handle.id in scope._handles
            # stop_now claims the handle and schedules a SECOND done callback
            scope.stop_now(handle)
            assert scope.registry.active.value == 1  # still held
            assert handle.id in scope._stopped
            # Let the task complete - both done callbacks fire
            handle.task.cancel()
            await asyncio.wait_for(asyncio.gather(handle.task, return_exceptions=True), HANG_GUARD_SECONDS)
            # Idempotent release: no ValueError, slot released exactly once
            assert scope.registry.active.value == 0
        finally:
            await scope.__aexit__(None, None, None)

    asyncio.run(run())


def test_stop_now_pending_task_keeps_active_count():
    """stop_now over a pending task: active count stays 1 until the task actually finishes."""

    async def run() -> None:
        scope = _process(limit=1)
        try:
            handle = await scope.spawn(_completes_on_cancel)
            # One scheduling turn, so the task reaches its wait; a duration would be a guess.
            await asyncio.sleep(0)
            # stop_now should cancel but NOT release the slot
            scope.stop_now(handle)
            # Active count should still be 1 (slot held until task completes)
            assert scope.registry.active.value == 1
            # Handle should still be tracked (in _handles or _stopped)
            assert handle.id in scope._handles or handle.id in scope._stopped
            # Second spawn should be refused (slot still held)
            with pytest.raises(ScopeRefused):
                await scope.spawn(_never)
            # Wait for task to complete (it completes on cancel)
            await asyncio.wait_for(asyncio.gather(handle.task, return_exceptions=True), HANG_GUARD_SECONDS)
            # After task completes, slot should be released via done callback
            assert scope.registry.active.value == 0
        finally:
            await scope.__aexit__(None, None, None)

    asyncio.run(run())


def test_aexit_with_timed_out_predecessor_joins_before_release():
    """__aexit__ with a timed-out predecessor: lease not released while predecessor lives."""

    async def run() -> None:
        cm, scope, _, granted = await _fresh()
        started = asyncio.Event()
        try:
            handle = await scope.spawn(lambda: _ignores_first_cancel(started))
            await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
            # stop times out - should raise but keep slot/handle
            with pytest.raises(ScopeRefused):
                await asyncio.wait_for(scope.stop(handle, Grace(0.01)), HANG_GUARD_SECONDS)
            # Before __aexit__, slot should still be held
            assert scope.registry.active.value == 1
            assert handle.id in scope._handles
            # __aexit__ should wait for the predecessor to complete before releasing lease
            await scope.__aexit__(None, None, None)
            # After __aexit__, handle should be done, lease released, slot freed
            assert handle.task.done()
            assert granted.lease.release() is False  # already released
            assert scope.registry.active.value == 0
        finally:
            await _finish(cm)

    asyncio.run(run())


def test_stop_idempotent_and_foreign_handle_refused():
    """Underflow/idempotency matrix: double stop, double stop_now, foreign handle."""

    async def run() -> None:
        scope = _process(limit=1)
        try:
            handle = await scope.spawn(_completes_on_cancel)
            # First stop
            await scope.stop(handle, Grace(0.1))
            assert scope.registry.active.value == 0
            # Second stop - should be no-op
            await scope.stop(handle, Grace(0.1))
            assert scope.registry.active.value == 0
            # Double stop_now
            handle2 = await scope.spawn(_completes_on_cancel)
            scope.stop_now(handle2)
            scope.stop_now(handle2)  # Should be no-op
            # Wait for task to complete so done callback fires
            await asyncio.wait_for(asyncio.gather(handle2.task, return_exceptions=True), HANG_GUARD_SECONDS)
            assert scope.registry.active.value == 0
            # Foreign handle
            stray = asyncio.create_task(_never())
            foreign = Handle(id="never-registered", task=stray)
            with pytest.raises(ScopeRefused) as caught:
                await scope.stop(foreign, Grace(0.1))
            assert caught.value.reason is RefusalReason.TARGET_NOT_REGISTERED
            stray.cancel()
            await asyncio.gather(stray, return_exceptions=True)
        finally:
            await scope.__aexit__(None, None, None)

    asyncio.run(run())
