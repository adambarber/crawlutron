"""TaskScope idempotent release tests for issue #1590."""

from __future__ import annotations

import asyncio

import pytest

from crawlutron_admit.task_scope import (
    Grace,
    Handle,
    RefusalReason,
    ScopeRefused,
)
from tests._clocks import HANG_GUARD_SECONDS
from tests.admission._task_scope_harness import (
    completes_on_cancel,
    lease_scope,
    never,
    process_scope_context,
    refuse_stop,
    stuck_task,
)


async def test_stop_timeout_keeps_slot_and_handle_registered() -> None:
    """Limit-1: stop times out -> registry.active still 1, handle tracked, second spawn refused."""
    async with process_scope_context(limit=1) as scope:
        async with stuck_task(scope) as handle:
            caught = await refuse_stop(scope, handle, Grace(0.01))
            assert caught.reason is RefusalReason.RESOURCE_PRESSURE
            # Slot should still be held
            assert scope.registry.active.value == 1
            # Handle should still be tracked
            assert handle.id in scope._handles
            # Second spawn should be refused
            with pytest.raises(ScopeRefused):
                await scope.spawn(never)
        # After completion, slot should be free via done callback
        assert scope.registry.active.value == 0


async def test_stop_timeout_then_stop_now_no_double_release() -> None:
    """Stop timeout schedules done callback; stop_now claims and schedules second.
    Both callbacks fire; idempotent release door prevents underflow."""
    async with process_scope_context(limit=1) as scope:
        async with stuck_task(scope) as handle:
            await refuse_stop(scope, handle, Grace(0.01))
            assert scope.registry.active.value == 1
            assert handle.id in scope._handles
            # stop_now claims the handle and schedules a SECOND done callback
            scope.stop_now(handle)
            assert scope.registry.active.value == 1  # still held
            assert handle.id in scope._stopped
        # Let the task complete - both done callbacks fire
        # Idempotent release: no ValueError, slot released exactly once
        assert scope.registry.active.value == 0


async def test_stop_now_pending_task_keeps_active_count() -> None:
    """stop_now over a pending task: active count stays 1 until the task actually finishes."""
    async with process_scope_context(limit=1) as scope:
        handle = await scope.spawn(completes_on_cancel)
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
            await scope.spawn(never)
        # Wait for task to complete (it completes on cancel)
        await asyncio.wait_for(asyncio.gather(handle.task, return_exceptions=True), HANG_GUARD_SECONDS)
        # After task completes, slot should be released via done callback
        assert scope.registry.active.value == 0


async def test_aexit_with_timed_out_predecessor_joins_before_release() -> None:
    """__aexit__ with a timed-out predecessor: lease not released while predecessor lives."""
    async with lease_scope() as (_, scope, granted):
        async with stuck_task(scope) as handle:
            # stop times out - should raise but keep slot/handle
            await refuse_stop(scope, handle, Grace(0.01))
            # Before __aexit__, slot should still be held
            assert scope.registry.active.value == 1
            assert handle.id in scope._handles
            # __aexit__ should wait for the predecessor to complete before releasing lease
            await scope.__aexit__(None, None, None)
            # After __aexit__, handle should be done, lease released, slot freed
            assert handle.task.done()
            assert granted.lease.release() is False  # already released
            assert scope.registry.active.value == 0


async def test_stop_idempotent_and_foreign_handle_refused() -> None:
    """Underflow/idempotency matrix: double stop, double stop_now, foreign handle."""
    async with process_scope_context(limit=1) as scope:
        handle = await scope.spawn(completes_on_cancel)
        # First stop
        await scope.stop(handle, Grace(0.1))
        assert scope.registry.active.value == 0
        # Second stop - should be no-op
        await scope.stop(handle, Grace(0.1))
        assert scope.registry.active.value == 0
        # Double stop_now
        handle2 = await scope.spawn(completes_on_cancel)
        scope.stop_now(handle2)
        scope.stop_now(handle2)  # Should be no-op
        # Wait for task to complete so done callback fires
        await asyncio.wait_for(asyncio.gather(handle2.task, return_exceptions=True), HANG_GUARD_SECONDS)
        assert scope.registry.active.value == 0
        # Foreign handle
        stray = asyncio.create_task(never())
        foreign = Handle(id="never-registered", task=stray)
        with pytest.raises(ScopeRefused) as caught:
            await scope.stop(foreign, Grace(0.1))
        assert caught.value.reason is RefusalReason.TARGET_NOT_REGISTERED
        stray.cancel()
        await asyncio.gather(stray, return_exceptions=True)
