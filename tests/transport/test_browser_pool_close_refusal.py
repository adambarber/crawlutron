"""#2096: a close() refusal must not poison the next generation."""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.models.browser_pool_exhausted import BrowserPoolExhaustedError
from crawlutron.transport.browser_pool import BrowserPool
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, Handle, NamedRegistry, TaskScope
from tests._browser_doubles import SpyRenderer

# A hang guard, not a timing oracle: the red is a failure (refusal), never a spin.
_BOUND_SECONDS = 2.0


def _waiter_scope() -> TaskScope:
    """The lifecycle door for the suspended acquire: one task, bounded grace."""
    return TaskScope.process(
        registry=NamedRegistry("browser-pool-waiters", Count(1), Duration(1.0)),
        grace=Grace(1.0),
    )


async def _refused_waiter_over_a_popped_renderer(scope: TaskScope) -> tuple[BrowserPool, SpyRenderer]:
    """Arrange the refusal: the waiter pops the renderer, then close() sweeps it."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    holder = await pool.acquire(timeout=1.0)
    waiter = await scope.spawn(lambda: pool.acquire(timeout=1.0))
    pool.release(holder)
    while pool._available.qsize() != 0:
        await asyncio.sleep(0)
    await pool.close()
    with pytest.raises(BrowserPoolExhaustedError):
        await waiter.task
    return pool, spy


def _popped_empty_pool() -> tuple[BrowserPool, SpyRenderer]:
    """A pool of one renderer whose queue has been drained empty."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    pool._available.get_nowait()
    return pool, spy


async def _live_after_reopen(pool: BrowserPool, spy: SpyRenderer, message: str):
    """Initialize ``pool`` and return the live renderer it hands out."""
    await pool.initialize()
    live = await asyncio.wait_for(pool.acquire(timeout=1.0), timeout=_BOUND_SECONDS)
    assert live is not spy, message
    return live


async def test_a_reopened_pool_serves_a_live_renderer_after_a_close_refusal() -> None:
    """The whole defect: refused, reopened, and then the first acquire must work."""
    async with _waiter_scope() as scope:
        pool, spy = await _refused_waiter_over_a_popped_renderer(scope)

        try:
            live = await _live_after_reopen(
                pool, spy, "the reopened pool handed out the renderer close() swept"
            )
            pool.release(live)
        finally:
            await pool.close()


async def test_a_close_refusal_does_not_requeue_the_renderer_it_swept() -> None:
    """Mechanism: the refusal path itself leaves no swept renderer in the queue."""
    async with _waiter_scope() as scope:
        pool, spy = await _refused_waiter_over_a_popped_renderer(scope)

    assert pool._available.qsize() == 0, f"the swept renderer was requeued ({pool._available.qsize()} queued)"
    assert spy.closed == 1, "the sweep did not close it exactly once"


async def test_a_closed_pool_refuses_acquire_instead_of_rebuilding() -> None:
    """The refusal pin: a closed pool must not silently build a second generation."""
    closed_pool = BrowserPool(pool_size=2)
    await closed_pool.initialize()
    await closed_pool.close()

    with pytest.raises(BrowserPoolExhaustedError, match="closed"):
        await closed_pool.acquire()
    assert len(closed_pool) == 0, "a refused acquire rebuilt the pool"


async def _suspended_waiter(scope: TaskScope) -> tuple[BrowserPool, SpyRenderer, Handle]:
    """A _wait_available task provably suspended on an EMPTY queue, with the
    renderer it will be handed. The pool starts empty: for_testing pre-fills it,
    so a stray queued renderer would be popped before the test plants anything."""
    pool, spy = _popped_empty_pool()
    handle = await scope.spawn(lambda: pool._wait_available())
    for _ in range(3):
        await asyncio.sleep(0)
    assert not handle.task.done(), "the waiter finished instead of suspending"
    return pool, spy, handle


async def test_a_swept_renderer_popped_in_the_wait_is_never_requeued() -> None:
    """Mechanism: the _wait_available requeue is ownership-checked too. A renderer
    popped just as close() sweeps it is dropped, never put back for a reopen."""
    async with _waiter_scope() as scope:
        pool, spy, handle = await _suspended_waiter(scope)
        # Queue the delivery and the cancel without yielding between: FIFO order
        # runs get_task (the pop) before the waiter resumes with CancelledError.
        pool._available.put_nowait(spy)
        pool._closing.set()
        pool._renderers.clear()  # close()'s sweep, same lock in production
        await scope.stop(handle, Grace(1.0))
        assert pool._available.qsize() == 0, "a swept renderer was requeued by the wait"


async def test_a_closing_pool_never_requeues_a_renderer_it_still_lists() -> None:
    """The closing conjunct is live on its own: close() sets the flag before the
    sweep, and a popped renderer in that window is dropped -- the sweep owns it."""
    async with _waiter_scope() as scope:
        pool, spy, handle = await _suspended_waiter(scope)
        pool._available.put_nowait(spy)
        pool._closing.set()  # close() in progress, the sweep has not run yet
        await scope.stop(handle, Grace(1.0))
        assert spy in pool._renderers, "the arrangement cleared ownership by mistake"
        assert pool._available.qsize() == 0, "a closing pool took a renderer back"


async def test_a_reopened_pool_never_takes_back_the_renderer_a_waiter_held() -> None:
    """Ownership conjunct alone: a renderer held across close()+initialize() is
    dropped when the waiter refuses after the reopen, with closing already clear."""
    async with _waiter_scope() as scope:
        pool, spy = _popped_empty_pool()
        handle = await scope.spawn(lambda: pool.acquire(timeout=1.0))
        for _ in range(3):
            await asyncio.sleep(0)
        pool._available.put_nowait(spy)
        await asyncio.sleep(0)  # the waiter popped it and parks on the closing helper
        await pool.close()
        await pool.initialize()
        with pytest.raises(BrowserPoolExhaustedError):
            await handle.task
        assert pool._available.qsize() == pool.pool_size, "the reopened pool took the swept renderer back"
        for _ in range(2):
            live = await pool.acquire(timeout=1.0)
            assert live is not spy, "the reopened pool handed out the renderer close() swept"
            pool.release(live)
        await pool.close()


async def test_a_closed_pool_lists_no_renderer() -> None:
    """Why the old `not _closed` conjunct was dead: close() clears _renderers
    under the lock that sets _closed, so the two states never coexist."""
    pool = BrowserPool.for_testing([SpyRenderer()])
    await pool.close()
    assert pool._closed
    assert not pool._renderers


async def test_initialize_discards_a_swept_renderer_a_racing_requeue_left() -> None:
    """Backstop mechanism: a requeue racing close()'s drain can still plant one."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    await pool.close()
    # The race window: close() already swept and drained, a late requeue lands.
    pool._available.put_nowait(spy)

    try:
        live = await _live_after_reopen(pool, spy, "initialize() kept a swept renderer in the queue")
        pool.release(live)
    finally:
        await pool.close()
