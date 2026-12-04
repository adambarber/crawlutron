"""A closed pool stays closed: acquire must not build a second generation."""

from __future__ import annotations

import pytest

from crawlutron.models.browser_pool_exhausted import BrowserPoolExhaustedError
from crawlutron.transport.browser_pool import BrowserPool


async def test_acquire_after_close_refuses_instead_of_rebuilding() -> None:
    pool = BrowserPool(pool_size=2)
    await pool.initialize()

    await pool.close()

    with pytest.raises(BrowserPoolExhaustedError, match="closed"):
        await pool.acquire()
    assert len(pool) == 0, "a refused acquire rebuilt the pool"


async def test_an_explicit_initialize_still_reopens_it() -> None:
    pool = BrowserPool(pool_size=2)
    await pool.initialize()
    await pool.close()

    await pool.initialize()
    try:
        renderer = await pool.acquire()
        pool.release(renderer)
    finally:
        await pool.close()
