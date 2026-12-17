"""The unreferenced cffi close task stays retained until it completes (#2404)."""

from __future__ import annotations

import asyncio
import gc
import weakref

import crawlutron.transport.cffi_transport as cffi_module
from crawlutron.runtime import process_state
from crawlutron.transport.cffi_transport import release_stream_noblock
from tests._async_harnesses import collected_loop_failures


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
