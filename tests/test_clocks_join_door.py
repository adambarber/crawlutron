"""The bounded-join door: every verdict it advertises is pinned here.

``tests._clocks.bounded_join`` is the suite's one place that joins a task under the
hang guard, so its rows live beside it rather than in a consumer's module.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from tests._clocks import await_until, bounded_join

GRACE = Grace(0.1)


async def _never() -> None:
    await asyncio.Event().wait()


async def _stops_when_released(release: asyncio.Event) -> None:
    await release.wait()
    raise asyncio.CancelledError


async def _explodes_when_released(release: asyncio.Event) -> None:
    await release.wait()
    raise RuntimeError("the target failed")


async def _absorbs_the_cancel() -> None:
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        return


def _process(limit: int) -> TaskScope:
    """A lease-free scope with its own bounded named registry."""
    return TaskScope.process(
        registry=NamedRegistry("process:join", Count(limit), Duration(0.25)), grace=GRACE
    )


async def test_the_join_door_lets_a_task_that_stopped_by_cancellation_through() -> None:
    """Mutant: join with a bare `wait_for(task)` -> the target's CancelledError escapes here."""
    async with _process(1) as scope:
        stops = asyncio.Event()
        stopping = await scope.spawn(lambda: _stops_when_released(stops))
        await bounded_join(stops, stopping.task)
        assert stopping.task.done(), "the door must let the stop it joined through"


async def test_the_join_door_propagates_a_cancelled_joiner() -> None:
    """Mutant: wrap the wait in `except CancelledError: return` -> the joiner completes."""
    entered, release = asyncio.Event(), asyncio.Event()
    async with _process(2) as scope:
        parked = await scope.spawn(_never)
        joiner = await scope.spawn(lambda: _joining(entered, release, parked.task))
        await await_until(entered.is_set, "the joiner to start awaiting its target")
        assert release.is_set(), "the door releases before it waits, in the joiner's own step"
        await scope.stop(joiner, GRACE)
        assert joiner.task.cancelled(), "the join door swallowed its joiner's own cancellation"
        assert not parked.task.done(), "the join door tore down the task it was waiting on"
    assert parked.task.done(), "the scope exit stops the target the cancelled join left running"


async def _joining(entered: asyncio.Event, release: asyncio.Event, target: asyncio.Task[None]) -> None:
    entered.set()
    await bounded_join(release, target)


async def test_the_join_door_names_a_target_that_outlives_its_release() -> None:
    """Mutant: return on `pending` instead of raising -> an outlived join reads as a success.

    The target awaits an event nothing sets, so the verdict is state, not speed; the guard is
    shortened only to keep a row whose wait can never finish from spending the real one.
    """
    async with _process(1) as scope:
        forever = await scope.spawn(_never)
        with pytest.raises(AssertionError, match="did not take the cancel"):
            await bounded_join(asyncio.Event(), forever.task, guard=0.01)
        assert forever.task.done(), "a join that gave up must land its cancel before it raises"
    assert forever.task.done()


async def test_the_join_door_reraises_a_target_that_died_of_its_own_error() -> None:
    """Mutant: drop the `task.result()` after the wait -> the crash reads as a clean join."""
    async with _process(1) as scope:
        crash = asyncio.Event()
        exploded = await scope.spawn(lambda: _explodes_when_released(crash))
        with pytest.raises(RuntimeError, match="the target failed"):
            await bounded_join(crash, exploded.task)
        assert exploded.task.done(), "the door still joins a target that failed"


async def test_the_join_door_reraises_a_target_that_failed_before_the_join() -> None:
    """Mutant: drop the done-branch `_target_failure(task)` -> a crash reads as a clean join."""
    async with _process(1) as scope:
        crash = asyncio.Event()
        exploded = await scope.spawn(lambda: _explodes_when_released(crash))
        crash.set()
        await await_until(exploded.task.done, "the target to fail before the join")
        with pytest.raises(RuntimeError, match="the target failed"):
            await bounded_join(asyncio.Event(), exploded.task)


async def test_the_join_door_still_fails_a_target_that_refuses_its_cancel() -> None:
    """Mutant: `return` on the give-up path -> a target that absorbs its cancel reads as joined."""
    async with _process(1) as scope:
        stubborn = await scope.spawn(_absorbs_the_cancel)
        with pytest.raises(AssertionError, match="did not take the cancel"):
            await bounded_join(asyncio.Event(), stubborn.task, guard=0.01)
        await await_until(stubborn.task.done, "the target that absorbed its cancel to finish")


async def test_the_join_door_releases_before_it_returns_a_done_task() -> None:
    """Mutant: move `event.set()` below the done task's early return -> the event never fires."""
    release = asyncio.Event()
    async with _process(1) as scope:
        done_task = (await scope.spawn(lambda: _stops_when_released(release))).task
        release.set()
        await await_until(done_task.done, "the released target to stop")
        joined = asyncio.Event()
        await bounded_join(joined, done_task)
        assert joined.is_set(), "a repeat join must still release the event it was handed"
