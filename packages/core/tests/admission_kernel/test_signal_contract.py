"""Signal seam contract: edge-triggered wake semantics."""

from __future__ import annotations

import asyncio
import threading

import pytest

from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
from crawlutron_admit.values import Count, Duration
from tests._support._gate_factory import FakeSignal, ThreadSafeSignal


@pytest.mark.parametrize("signal", [FakeSignal(), ThreadSafeSignal()], ids=["fake", "thread-safe"])
async def test_signal_wakes_each_waiter_exactly_once_per_set(signal) -> None:
    woke = 0

    async def _counting_waiter() -> None:
        nonlocal woke
        await signal.wait(None)
        woke += 1

    w = asyncio.create_task(_counting_waiter())
    await asyncio.sleep(0)  # let the waiter reach its suspension point
    assert not w.done()  # parked, not yet woken
    signal.set()
    await w
    assert woke == 1

    # Re-park with no intervening set: no spurious wake.
    woke = 0
    w = asyncio.create_task(_counting_waiter())
    await asyncio.sleep(0)
    assert woke == 0

    signal.set()
    await w
    assert woke == 1


@pytest.mark.parametrize("signal", [FakeSignal(), ThreadSafeSignal()], ids=["fake", "thread-safe"])
async def test_waiter_after_consumed_set_does_not_inherit_stale_latch(signal) -> None:
    signal.set()  # set with no waiter: the latch is set
    w = asyncio.create_task(signal.wait(None))
    await asyncio.sleep(0)
    assert w.done() and w.result() is True  # first waiter consumed the latch once

    # A waiter arriving after the latch was consumed must not inherit a
    # permanently-set latch: it suspends until a fresh set().
    woke = False

    async def _late_waiter() -> None:
        nonlocal woke
        await signal.wait(None)
        woke = True

    w2 = asyncio.create_task(_late_waiter())
    await asyncio.sleep(0)
    assert not w2.done()  # suspended: no stale latch inherited
    signal.set()
    await w2
    assert woke


@pytest.mark.parametrize("signal", [FakeSignal(), ThreadSafeSignal()], ids=["fake", "thread-safe"])
async def test_a_set_landing_as_a_waiter_resumes_is_not_dropped(signal) -> None:
    """Two sets with a waiter resuming between must leave the second wake observed (#1810)."""
    registry = NamedRegistry("test:signal-contract", Count(4), Duration(1.0))
    task_scope = TaskScope.process(registry=registry, grace=Grace(1.0))
    async with task_scope:
        parked = task_scope.spawn_now(lambda: signal.wait(1.0))
        await asyncio.sleep(0)  # the waiter is parked
        signal.set()
        signal.set()  # lands while the woken waiter is resuming, before it clears
        assert await parked.task is True
        assert await signal.wait(1.0) is True, "the set that landed during the wake was dropped"


async def test_cross_thread_set_wakes_parked_waiter() -> None:
    signal = ThreadSafeSignal()
    woke = False

    async def _waiter_task() -> None:
        nonlocal woke
        await signal.wait(None)
        woke = True

    w = asyncio.create_task(_waiter_task())
    await asyncio.sleep(0)  # waiter parked; loop captured by the signal

    set_done = False

    def _set_from_thread() -> None:
        nonlocal set_done
        signal.set()
        set_done = True

    thread = threading.Thread(target=_set_from_thread)
    thread.start()
    thread.join(timeout=5.0)
    assert set_done, "cross-thread set() was not called"

    await asyncio.wait_for(w, timeout=5.0)  # the loop delivers the cross-thread set
    assert woke, "cross-thread set() did not wake the parked waiter"
