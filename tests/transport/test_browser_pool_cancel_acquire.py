"""#1122/#1588: an acquire cancelled between the queue pop and the checkout must
return the renderer to the pool instead of shrinking it.
"""

import asyncio

import pytest

from crawlutron.transport.browser_pool import BrowserPool, BrowserPoolExhaustedError
from tests._browser_doubles import SpyRenderer


async def test_cancelled_acquire_requeues_the_popped_renderer():
    """Cancelling an acquire after it popped a renderer but before checkout
    must re-queue the renderer so the pool does not lose one."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    assert pool._available.qsize() == 1

    async with pool._lock:  # block the checkout registration
        task = asyncio.create_task(pool.acquire(timeout=1.0))
        # Wait until the renderer is popped and the acquire is blocked on the
        # checkout lock: that is the pop -> checkout hand-off window.
        while pool._available.qsize() != 0 or not pool._lock._waiters:
            await asyncio.sleep(0)
        assert pool._available.qsize() == 0
        assert spy not in pool._checked_out
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert pool._available.qsize() == 1, "the cancelled acquire did not re-queue the renderer"
    assert spy not in pool._checked_out

    fresh = await pool.acquire(timeout=1.0)
    assert fresh is spy
    pool.release(fresh)


async def test_cancelled_acquire_requeues_renderer_in_wait_available():
    """Cancelling an acquire exactly after the queue delivers (in _wait_available)
    must re-queue the renderer. This tests the #1588 fix: the race between
    queue pop and _wait_available return."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    assert pool._available.qsize() == 1

    task = asyncio.create_task(pool.acquire(timeout=1.0))
    # Wait until the renderer is popped from the queue (get_task completed)
    while pool._available.qsize() != 0:
        await asyncio.sleep(0)
    assert pool._available.qsize() == 0
    assert spy not in pool._checked_out

    # Cancel while in _wait_available, after queue pop but before return
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Renderer must be back in the queue
    assert pool._available.qsize() == 1, "renderer not requeued after cancellation in _wait_available"
    assert spy not in pool._checked_out

    fresh = await pool.acquire(timeout=1.0)
    assert fresh is spy
    pool.release(fresh)


async def test_close_race_refuses_without_losing_renderer():
    """Closing-flag race: if close() races with acquire after queue pop,
    the acquire must be refused cleanly without losing the renderer."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])

    holder = await pool.acquire(timeout=1.0)
    waiter = asyncio.ensure_future(pool.acquire(timeout=1.0))
    await asyncio.sleep(0)  # waiter suspended on empty queue
    pool.release(holder)  # requeues renderer; waiter's get() resolves
    await pool.close()  # sweep must not close the requeued renderer into waiter

    with pytest.raises(BrowserPoolExhaustedError):
        await waiter

    # Renderer should have been closed exactly once by the sweep
    assert spy.closed == 1, "renderer was lost or double-closed"
    assert pool._available.qsize() == 0
