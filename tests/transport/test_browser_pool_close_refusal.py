"""#2096: a close() refusal must not poison the next generation."""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.models.browser_pool_exhausted import BrowserPoolExhaustedError
from crawlutron.transport.browser_pool import BrowserPool
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, TaskScope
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


async def test_a_reopened_pool_serves_a_live_renderer_after_a_close_refusal() -> None:
    """The whole defect: refused, reopened, and then the first acquire must work."""
    async with _waiter_scope() as scope:
        pool, spy = await _refused_waiter_over_a_popped_renderer(scope)

        await pool.initialize()
        try:
            live = await asyncio.wait_for(pool.acquire(timeout=1.0), timeout=_BOUND_SECONDS)
            assert live is not spy, "the reopened pool handed out the renderer close() swept"
            pool.release(live)
        finally:
            await pool.close()


async def test_a_close_refusal_does_not_requeue_the_renderer_it_swept() -> None:
    """Mechanism: the refusal path itself leaves no swept renderer in the queue."""
    async with _waiter_scope() as scope:
        pool, spy = await _refused_waiter_over_a_popped_renderer(scope)

    assert pool._available.qsize() == 0, f"the swept renderer was requeued ({pool._available.qsize()} queued)"
    assert spy.closed == 1, "the sweep did not close it exactly once"


async def test_initialize_discards_a_swept_renderer_a_racing_requeue_left() -> None:
    """Backstop mechanism: a requeue racing close()'s drain can still plant one."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    await pool.close()
    # The race window: close() already swept and drained, a late requeue lands.
    pool._available.put_nowait(spy)

    await pool.initialize()
    try:
        live = await asyncio.wait_for(pool.acquire(timeout=1.0), timeout=_BOUND_SECONDS)
        assert live is not spy, "initialize() kept a swept renderer in the queue"
        pool.release(live)
    finally:
        await pool.close()
