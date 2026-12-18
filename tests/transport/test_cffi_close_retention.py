"""The unreferenced cffi close task is retained, bounded and reset truthfully (#2404)."""

from __future__ import annotations

import asyncio
import gc
import weakref

import crawlutron.transport.cffi_transport as cffi_module
from crawlutron.runtime import process_state
from crawlutron.runtime.resource_lifecycle import clear_declined_closes, declined_closes
from crawlutron.transport import pooled_clients
from crawlutron.transport.cffi_transport import release_stream_noblock
from tests._async_harnesses import collected_loop_failures
from tests._deferred_close_harnesses import (
    StubbornClose,
    WedgedClose,
    assert_closed_loop_retired_clean,
    close_loop_with_events,
    run_under_running_loop,
    start_on_idle_loop,
)
from tests._timing_harnesses import await_until


class _PendingCloseStream:
    """A stream whose aclose waits on a gate rooted only through its own task."""

    def __init__(self) -> None:
        self.started = False
        self.closed = False

    async def aclose(self) -> None:
        self.started = True
        gate = asyncio.get_running_loop().create_future()
        weak = weakref.ref(gate)

        def release() -> None:
            future = weak()
            if future is not None and not future.done():
                future.set_result(None)

        asyncio.get_running_loop().call_soon(release)
        await gate
        self.closed = True


async def _survive_gc_and_settle(streams: list[_PendingCloseStream]) -> None:
    with collected_loop_failures() as captured:
        for stream in streams:
            release_stream_noblock(stream)
        await asyncio.sleep(0)
        assert process_state.owner_has_state(cffi_module.__name__) is True
        gc.collect()
        assert [entry for entry in captured if "destroyed" in repr(entry)] == []
        for _ in range(4):
            await asyncio.sleep(0)
    assert all(stream.started for stream in streams)
    assert process_state.owner_has_state(cffi_module.__name__) is False


async def test_released_close_task_survives_gc_and_completes() -> None:
    """Mutant: dropping the strong reference lets gc destroy the pending close task."""
    stream = _PendingCloseStream()
    await _survive_gc_and_settle([stream])
    assert stream.closed is True


async def test_two_released_close_tasks_both_survive_gc_and_complete() -> None:
    """Mutant: retaining only one task reference drops a sibling close on collection."""
    first = _PendingCloseStream()
    second = _PendingCloseStream()
    await _survive_gc_and_settle([first, second])
    assert (first.closed, second.closed) == (True, True)


async def test_a_wedged_close_is_cancelled_by_its_budget_and_recorded(monkeypatch) -> None:
    """Mutant: removing the close timeout retains a wedged aclose forever."""
    monkeypatch.setattr(cffi_module, "STREAM_CLOSE_TIMEOUT_SECONDS", 0.0)
    clear_declined_closes()
    stream = WedgedClose()
    release_stream_noblock(stream)
    await await_until(
        lambda: not process_state.owner_has_state(cffi_module.__name__),
        "the wedged close to time out and settle",
    )
    assert stream.started.is_set(), "the close never started"
    assert stream.cancelled is True, "the wedged close was not cancelled"
    assert declined_closes().get(("stream_close_timeout", "WedgedClose")) == 1


async def test_pending_closes_are_capped_and_evictions_are_recorded() -> None:
    """Mutant: removing the pending cap retains every wedged close until timeout."""
    clear_declined_closes()
    cap = pooled_clients.PENDING_CLIENT_CLOSE_MAX
    streams = [WedgedClose() for _ in range(cap + 2)]
    for stream in streams:
        release_stream_noblock(stream)
    await await_until(
        lambda: sum(stream.started.is_set() for stream in streams) == cap,
        "only the capped number of closes to start",
    )
    assert declined_closes().get(("stream_close_evicted", "WedgedClose")) == 2
    assert process_state.owner_has_state(cffi_module.__name__) is True
    process_state.reset_all_process_state()
    await await_until(
        lambda: not process_state.owner_has_state(cffi_module.__name__),
        "the capped closes to be cancelled by reset",
    )
    assert sum(stream.cancelled for stream in streams) == cap


async def test_reset_cancels_live_pending_closes_without_destroy_warning() -> None:
    """Mutant: clearing refs without cancelling lets gc destroy a pending close task."""
    stream = WedgedClose()
    release_stream_noblock(stream)
    await await_until(lambda: stream.started.is_set(), "the wedged close to start")
    with collected_loop_failures() as captured:
        process_state.reset_all_process_state()
        await await_until(
            lambda: not process_state.owner_has_state(cffi_module.__name__),
            "the cancelled close to settle",
        )
        gc.collect()
        assert [entry for entry in captured if "destroyed" in repr(entry)] == []
    assert stream.cancelled is True, "reset dropped the close without cancelling it"


async def test_reset_probe_stays_true_until_the_cancelled_close_settles() -> None:
    """Mutant: clearing the pending map makes the probe claim clean over live tasks."""
    stream = WedgedClose()
    release_stream_noblock(stream)
    await await_until(lambda: stream.started.is_set(), "the wedged close to start")
    process_state.reset_all_process_state()
    assert process_state.owner_has_state(cffi_module.__name__) is True, (
        "the reset reported clean before the cancelled task settled"
    )
    await await_until(
        lambda: not process_state.owner_has_state(cffi_module.__name__),
        "the cancelled close to settle",
    )
    assert stream.cancelled is True


def _idle_wedged_stream() -> tuple[WedgedClose, asyncio.AbstractEventLoop]:
    """A wedged close left started and pending on an idle loop."""
    stream = WedgedClose()
    return stream, start_on_idle_loop(lambda: release_stream_noblock(stream), stream)


def test_closed_loop_reset_releases_owner_and_records_loop_closed() -> None:
    """Mutant: cancelling a closed-loop task raises and leaves the owner dirty."""
    clear_declined_closes()
    stream, loop = _idle_wedged_stream()
    events = close_loop_with_events(loop)
    try:
        process_state.reset_all_process_state()
        assert_closed_loop_retired_clean(cffi_module.__name__, "WedgedClose")
        assert stream.cancelled is False
        del stream
        gc.collect()
        assert events == [], f"the closed loop reported task destruction: {events!r}"
        assert "Task was destroyed" not in repr(events)
    finally:
        clear_declined_closes()


def test_idle_loop_sync_reset_cancels_and_settles_the_close() -> None:
    """Sync reset drives an idle open loop rather than declining it."""
    stream, loop = _idle_wedged_stream()
    try:
        process_state.reset_all_process_state()
        assert stream.cancelled is True
        assert process_state.owner_has_state(cffi_module.__name__) is False
    finally:
        loop.close()


def test_idle_loop_reset_while_another_loop_runs_settles_on_worker() -> None:
    """Another running loop cannot drive the idle loop here; a worker settles it."""
    stream, loop = _idle_wedged_stream()
    try:
        run_under_running_loop(process_state.reset_all_process_state)
        assert stream.cancelled is True
        assert process_state.owner_has_state(cffi_module.__name__) is False
    finally:
        loop.close()


async def test_stubborn_closes_stay_bounded_and_abandonment_is_recorded() -> None:
    """Mutant: unbounded settling retains every cancellation-ignoring close."""
    clear_declined_closes()
    cap = pooled_clients.PENDING_CLIENT_CLOSE_MAX
    streams = [StubbornClose(max_cancels=1) for _ in range(cap + 8)]
    scheduled: list[StubbornClose] = []

    def _schedule(batch: list[StubbornClose]) -> None:
        for stream in batch:
            release_stream_noblock(stream)
            scheduled.append(stream)

    async def _await_started(expected: int, what: str) -> None:
        await await_until(lambda: sum(stream.started.is_set() for stream in streams) >= expected, what)

    try:
        _schedule(streams[:cap])
        await _await_started(cap, "the capped closes to start")
        _schedule(streams[cap:])
        await _await_started(len(streams), "every stubborn close to start")
        assert declined_closes().get(("stream_close_evicted", "StubbornClose")) == 8
        assert declined_closes().get(("stream_close_abandoned", "StubbornClose")) == 8
    finally:
        for stream in scheduled:
            stream.release.set()
        await await_until(
            lambda: all(stream.finished for stream in scheduled), "the stubborn closes to finish"
        )
        await await_until(
            lambda: not process_state.owner_has_state(cffi_module.__name__),
            "the owned stubborn closes to be forgotten",
        )
