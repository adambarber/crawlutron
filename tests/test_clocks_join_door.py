"""The bounded-join door: a stopped task is absorbed, a cancelled joiner propagates.

``tests._clocks.bounded_join`` is the suite's one place that joins a task under the
hang guard, so its own verdicts are pinned here rather than in a consumer's module.
"""

from __future__ import annotations

import asyncio

from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from tests._clocks import await_until, bounded_join

GRACE = Grace(0.1)


async def _stops_when_released(release: asyncio.Event) -> None:
    await release.wait()
    raise asyncio.CancelledError


async def _never() -> None:
    await asyncio.Event().wait()


async def _joining(entered: asyncio.Event, target: asyncio.Task[None]) -> None:
    entered.set()
    await bounded_join(asyncio.Event(), target)


def _process(limit: int) -> TaskScope:
    """A lease-free scope with its own bounded named registry."""
    return TaskScope.process(
        registry=NamedRegistry("process:join", Count(limit), Duration(0.25)), grace=GRACE
    )


async def test_the_join_door_absorbs_a_task_that_stopped_by_cancellation() -> None:
    """Mutant: delete the CancelledError arm -> this row errors with a raw CancelledError."""
    async with _process(1) as scope:
        stops = asyncio.Event()
        stopping = await scope.spawn(lambda: _stops_when_released(stops))
        await bounded_join(stops, stopping.task)
        assert stopping.task.cancelled(), "the door must absorb the stop it was asked to join"


async def test_the_join_door_propagates_a_cancelled_joiner() -> None:
    """Mutant: return on every CancelledError -> the joiner finishes instead of being cancelled."""
    entered = asyncio.Event()
    async with _process(2) as scope:
        parked = await scope.spawn(_never)
        joiner = await scope.spawn(lambda: _joining(entered, parked.task))
        await await_until(entered.is_set, "the joiner to start awaiting its target")
        await scope.stop(joiner, GRACE)
        assert joiner.task.cancelled(), "the join door swallowed its joiner's own cancellation"
        assert not parked.task.done(), "a shielded join must not tear down the task it joins"
    assert parked.task.done(), "the scope exit stops the target the cancelled join left running"
