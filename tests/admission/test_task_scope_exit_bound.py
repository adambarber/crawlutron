"""The scope's shutdown doors are bounded, and a refused exit keeps the lease.

Issue #1644: ``__aexit__`` awaited every task with no bound. Issue #1988: a refused
exit still returned the lease under the stuck task, and a failure left no record.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron_admit import Duration
from crawlutron_admit.task_scope import Grace, RefusalReason
from tests._clocks import HANG_GUARD_SECONDS
from tests._support._doors import _finish
from tests.admission._task_scope_harness import (
    blocks_until_cancelled,
    fails_at_once,
    fails_on_cancel,
    finishes_on_cancel,
    fresh_scope,
    fresh_scope_with_handles,
    ignores_first_cancel,
    kill_task,
    observed_process_scope,
    process_scope,
    refuse_exit,
    stuck_task,
    swallows_one_cancel_then_waits,
)


def _process(grace: Grace | None = None):
    return process_scope(name="process:exit-bound", grace=grace or Grace(0.01))


async def test_the_exit_door_refuses_by_name_instead_of_waiting_forever():
    scope = _process()
    async with stuck_task(scope):
        caught = await refuse_exit(scope)
        assert caught.reason is RefusalReason.RESOURCE_PRESSURE
        assert isinstance(caught.retry_after, Duration)
        assert caught.retry_after == Duration(0.01)
        assert scope.registry.active.value == 1, "a task still running keeps its slot"


async def test_the_lease_is_held_while_a_stuck_task_outlives_the_exit_door():
    """Kills mutant: releasing the granted lease in the exit door's finally."""
    cm, scope, _, granted = await fresh_scope(grace=Grace(0.01))
    try:
        async with stuck_task(scope):
            await refuse_exit(scope)
            assert granted.lease.release() is True, (
                "the refused exit returned a reservation its stuck task still owns"
            )
    finally:
        await _finish(cm)


async def test_a_refused_exit_advances_no_gate_progress_either_way():
    """Kills mutant: releasing with ``work_completed`` left at its default True."""
    cm, scope, gate, granted, handles = await fresh_scope_with_handles(grace=Grace(0.01))
    async with stuck_task(scope):
        before = gate.progress().last_advance.value
        handles.now += 5.0
        await refuse_exit(scope)
        assert gate.progress().last_advance.value == before, "a refusal advanced the gate's progress"
    await _finish(cm)
    assert gate.progress().last_advance.value == before, "the late release advanced the gate's progress"
    assert granted.lease.release() is False, "the completion returned the lease, not the test"
    assert scope.registry.active.value == 0, "the outliving task's completion returns its slot"


async def _spawn_finished(scope, factory):
    """Spawn one task through ``factory`` and wait for it to finish."""
    handle = await scope.spawn(factory)
    await asyncio.wait({handle.task}, timeout=HANG_GUARD_SECONDS)
    return handle


async def _await_exit(scope) -> None:
    """Run the scope's exit door under the hang guard."""
    await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)


async def _start_and_stop(scope, handle, started) -> None:
    """Wait for ``started`` then stop the handle under the hang guard."""
    await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
    await asyncio.wait_for(scope.stop(handle, Grace(0.5)), HANG_GUARD_SECONDS)


async def test_a_finished_task_failure_reaches_the_scope_observer():
    """Kills mutant: reading the finished task's exception and dropping it."""
    recorded: list[BaseException] = []
    scope = observed_process_scope(recorded.append, name="process:fail", grace=Grace(0.1))
    handle = await _spawn_finished(scope, fails_at_once)
    assert handle.task.done(), "the failing task never finished"
    await _await_exit(scope)
    await _await_exit(scope)
    assert len(recorded) == 1, "a failed task is recorded exactly once"
    assert type(recorded[0]) is ValueError, recorded[0]
    assert scope.registry.active.value == 0


async def test_without_an_observer_a_failed_task_is_left_to_asyncio():
    """Kills mutant: raising a finished task's failure out of the exit door when no observer is set."""
    scope = _process()
    handle = await _spawn_finished(scope, fails_at_once)
    await _await_exit(scope)
    assert scope.registry.active.value == 0
    assert handle.task.exception() is not None, "the failure itself is still readable"


async def test_the_exit_door_still_joins_a_task_that_finishes_inside_grace():
    scope = _process(Grace(5.0))
    started = asyncio.Event()
    handle = await scope.spawn(lambda: finishes_on_cancel(started))
    await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
    await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
    assert handle.task.done()
    assert scope.registry.active.value == 0


async def test_a_second_exit_after_a_refusal_joins_the_settled_task():
    scope = _process()
    async with stuck_task(scope) as handle:
        await refuse_exit(scope)
        await kill_task(handle.task)
        await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
        assert scope.registry.active.value == 0


async def test_a_stop_cancelled_mid_wait_still_releases_the_slot_on_completion():
    scope = _process(Grace(5.0))
    async with stuck_task(scope) as handle:
        stopper = asyncio.create_task(scope.stop(handle, Grace(5.0)))
        await asyncio.sleep(0)  # the stopper cancelled the task and is now waiting on it
        stopper.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stopper, timeout=HANG_GUARD_SECONDS)
    assert scope.registry.active.value == 0, "a stop cancelled mid-wait leaked the registry slot"


async def test_a_refused_handle_does_not_abandon_the_siblings_after_it():
    """Kills mutant: breaking out of the exit loop at the first handle that refuses."""
    scope = _process()
    stuck_started = asyncio.Event()
    stuck = await scope.spawn(lambda: ignores_first_cancel(stuck_started))
    settling_started = asyncio.Event()
    settling = await scope.spawn(lambda: finishes_on_cancel(settling_started))
    try:
        await asyncio.wait_for(stuck_started.wait(), HANG_GUARD_SECONDS)
        await asyncio.wait_for(settling_started.wait(), HANG_GUARD_SECONDS)
        await refuse_exit(scope)
        assert scope.registry.active.value == 1, "the sibling behind the stuck handle never settled"
        assert settling.task.done(), "a handle after the refusing one was never waited for"
    finally:
        if not settling.task.done():
            await kill_task(settling.task)
        await kill_task(stuck.task)


async def test_a_task_cancelled_by_stop_reports_no_failure_to_the_observer():
    """Kills mutant: dropping the ``cancelled()`` guard, so a cancelled task's result raises."""
    recorded: list[BaseException] = []
    leaked: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: leaked.append(dict(context)))
    scope = observed_process_scope(recorded.append, name="process:stop", grace=Grace(0.5))
    started = asyncio.Event()
    handle = await scope.spawn(lambda: blocks_until_cancelled(started))
    try:
        await _start_and_stop(scope, handle, started)
    finally:
        loop.set_exception_handler(previous)
    assert scope.registry.active.value == 0
    assert recorded == [], recorded
    assert leaked == [], leaked


async def test_a_failure_raised_on_cancel_is_reported_by_the_stop_door():
    """Kills mutant: reporting a finished task's failure only from the exit door."""
    recorded: list[BaseException] = []
    scope = observed_process_scope(recorded.append, name="process:stop-fail", grace=Grace(0.5))
    started = asyncio.Event()
    handle = await scope.spawn(lambda: fails_on_cancel(started))
    await _start_and_stop(scope, handle, started)
    assert len(recorded) == 1, recorded
    assert type(recorded[0]) is ValueError, recorded[0]
    assert scope.registry.active.value == 0


async def test_a_stop_now_claimed_task_does_not_latch_the_exit_as_completed():
    """Kills mutant: latching the exit's verdict from the refusal alone.

    A ``stop_now``-claimed handle is gone from ``_handles``, so the exit loop never sees it
    report a refusal while its slot is still held and its task still runs.
    """
    cm, scope, gate, granted, handles = await fresh_scope_with_handles(grace=Grace(0.01))
    started = asyncio.Event()
    release = asyncio.Event()
    handle = await scope.spawn(lambda: swallows_one_cancel_then_waits(started, release))
    try:
        await asyncio.wait_for(started.wait(), HANG_GUARD_SECONDS)
        before = gate.progress().last_advance.value
        scope.stop_now(handle)
        await asyncio.wait_for(scope.__aexit__(None, None, None), HANG_GUARD_SECONDS)
        handles.now += 5.0
    finally:
        release.set()
        await asyncio.wait({handle.task}, timeout=HANG_GUARD_SECONDS)
        await _finish(cm)
    assert handle.task.done(), "the release event did not let the task finish"
    assert scope.registry.active.value == 0
    assert granted.lease.release() is False, "the completion returned the lease, not the test"
    assert gate.progress().last_advance.value == before, "a cancelled task advanced the stall guard"
