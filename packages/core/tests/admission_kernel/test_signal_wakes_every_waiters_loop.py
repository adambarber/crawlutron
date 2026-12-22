"""Every waiter parked on one seam signal wakes on its own event loop."""

from __future__ import annotations

import asyncio
import gc
import threading

from crawlutron.runtime.pressure_sizing import _seam_signal


async def _mark_parked(parked: threading.Event | None, fire=None) -> None:
    """Let every waiter task reach its park before the caller fires ``set``."""
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    if parked is not None:
        parked.set()
    if fire is not None:
        fire.set()


def _parked_on_own_loop(
    signal, results: dict[str, bool | BaseException], key: str, parked: threading.Event
) -> threading.Thread:
    """Start one thread running its own loop, park a waiter, then signal parked."""

    async def _park() -> bool:
        outcomes = await asyncio.wait_for(asyncio.gather(signal.wait(), _mark_parked(parked)), timeout=5.0)
        return bool(outcomes[0])

    def _main() -> None:
        try:
            results[key] = asyncio.run(_park())
        except BaseException as error:  # surfaced by the assertion, never swallowed
            results[key] = error

    thread = threading.Thread(target=_main)
    thread.start()
    return thread


def test_a_set_wakes_waiters_parked_on_two_event_loops() -> None:
    """Pre-fix the first-parked loop's waiter times out while its future is resolved."""
    signal = _seam_signal()
    results: dict[str, bool | BaseException] = {}
    parked_a = threading.Event()
    parked_b = threading.Event()
    thread_a = _parked_on_own_loop(signal, results, "a", parked_a)
    assert parked_a.wait(timeout=5.0), "loop A never parked"
    thread_b = _parked_on_own_loop(signal, results, "b", parked_b)
    assert parked_b.wait(timeout=5.0), "loop B never parked"

    signal.set()
    thread_a.join(timeout=10.0)
    thread_b.join(timeout=10.0)

    assert not thread_a.is_alive(), "loop A's waiter never finished"
    assert not thread_b.is_alive(), "loop B's waiter never finished"
    assert results == {"a": True, "b": True}


async def test_one_waiter_wakes_once_and_leaves_no_latch() -> None:
    """A set consumed by a parked waiter resolves it and does not arm the next wait."""
    signal = _seam_signal()
    outcomes = await asyncio.wait_for(asyncio.gather(signal.wait(), _mark_parked(None, signal)), timeout=5.0)
    assert outcomes[0] is True
    assert await signal.wait(timeout=0.0) is False


async def test_a_set_before_any_park_is_remembered_once() -> None:
    """The pending latch resolves exactly the next waiter and then clears."""
    signal = _seam_signal()
    signal.set()
    assert await signal.wait(timeout=0.0) is True
    assert await signal.wait(timeout=0.0) is False


async def test_a_wait_with_no_set_times_out_false() -> None:
    """A waiter that times out leaves no pending latch behind for the next waiter."""
    signal = _seam_signal()
    assert await signal.wait(timeout=0.0) is False
    assert await signal.wait(timeout=0.0) is False


def test_a_set_after_a_waiter_loop_closed_does_not_raise_in_the_setter() -> None:
    """Mutant M-closed-loop: resolving a closed waiter loop raises from set()."""
    signal = _seam_signal()
    loop = asyncio.new_event_loop()
    events: list[object] = []
    loop.set_exception_handler(lambda _loop, context: events.append(context))

    async def _park_once():
        waiting = asyncio.gather(signal.wait(5.0))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return waiting

    pending = loop.run_until_complete(_park_once())
    loop.close()
    failures: list[BaseException] = []

    def _setter() -> None:
        try:
            signal.set()
        except BaseException as error:
            failures.append(error)

    thread = threading.Thread(target=_setter)
    thread.start()
    thread.join(timeout=5.0)
    del pending
    gc.collect()
    assert not thread.is_alive(), "the setter thread never finished"
    assert failures == [], f"set() raised into the setter after a waiter loop closed: {failures!r}"
    assert events == [], f"the closed waiter loop reported an exception: {events!r}"
