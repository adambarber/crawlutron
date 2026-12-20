"""#590: close() racing an acquire suspended on the empty queue must never hand
the waiter a renderer the sweep closed -- the wake is re-validated under the
pool's lock.
"""

from typing import cast

import pytest

from crawlutron.transport.browser_pool import BrowserPool, BrowserPoolExhaustedError
from tests._browser_doubles import GatedCloseRenderer, close_mid_sweep


async def test_close_never_hands_a_suspended_acquire_a_swept_renderer():
    """A release requeues its renderer and wakes a suspended waiter; close()'s
    sweep must not close that renderer into the waiter's hands. The waiter's
    wake is re-checked under the pool lock, so it gets a clean refusal."""
    from tests._browser_pool_helpers import raced_close_acquire

    spy, pool, waiter = await raced_close_acquire()

    with pytest.raises(BrowserPoolExhaustedError):
        await waiter
    assert spy.closed == 1, "the requeued renderer was never reaped by the sweep"


async def test_close_reaps_a_renderer_released_during_its_sweep():
    """A release landing while close's sweep is running must not enqueue the
    renderer into a pool being torn down, nor leak it: the closing flag routes
    the release to the retired close, which close's own drain joins."""
    spy = GatedCloseRenderer()
    pool = BrowserPool.for_testing([spy])
    holder = await pool.acquire(timeout=1.0)
    close_task = await close_mid_sweep(pool, cast(GatedCloseRenderer, holder))

    await close_task
    await pool.wait_for_retired_closes()
    assert spy.closed == 1, "a renderer released into a closing pool was leaked"
