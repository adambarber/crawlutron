"""Shared cancellation-race scenario for the browser-pool test suites."""

from __future__ import annotations

import asyncio

from crawlutron.transport.browser_pool import BrowserPool
from tests._browser_doubles import SpyRenderer


async def raced_close_acquire():
    """Acquire a renderer while a waiter is suspended, then close the pool mid-race."""
    spy = SpyRenderer()
    pool = BrowserPool.for_testing([spy])
    holder = await pool.acquire(timeout=1.0)
    waiter = asyncio.ensure_future(pool.acquire(timeout=1.0))
    await asyncio.sleep(0)
    pool.release(holder)
    await pool.close()
    return spy, pool, waiter
