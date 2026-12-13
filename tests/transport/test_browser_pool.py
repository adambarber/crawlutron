"""Browser pool: worker acquisition, timeout, sizing and global worker edges."""

import inspect

import pytest

import crawlutron.transport.browser_pool as bp
from crawlutron.runtime import pressure_sizing as rp
from crawlutron.transport.browser_pool import (
    BROWSER_POOL_ACQUIRE_TIMEOUT_SECONDS,
    BrowserPool,
    BrowserPoolExhaustedError,
    close_browser_pool,
    get_browser_pool,
    set_browser_pool,
)
from tests._browser_doubles import FakeBrowserPool


class TestAcquireTimeout:
    async def test_acquire_times_out_with_diagnostics(self):
        pool = BrowserPool(pool_size=1)
        await pool.initialize()
        held = await pool.acquire()
        try:
            try:
                await pool.acquire(timeout=0.05)
            except BrowserPoolExhaustedError as error:
                message = str(error)
            else:
                raise AssertionError("second acquire should have timed out")
            assert "pool_size=1" in message
            assert "available=0" in message
        finally:
            pool.release(held)
        # After release the pool serves again.
        renderer = await pool.acquire(timeout=1.0)
        pool.release(renderer)

    def test_acquire_default_timeout_is_bounded(self):
        params = inspect.signature(BrowserPool.acquire).parameters
        default = params["timeout"].default
        assert default == BROWSER_POOL_ACQUIRE_TIMEOUT_SECONDS
        assert default is not None and default > 0


def _clear():
    set_browser_pool(None)


def test_get_browser_pool_returns_none_before_initialize():
    # Contract: calling getters before startup must NOT silently construct a BrowserPool with settings-unaware
    # default size. It must be None.
    _clear()
    assert get_browser_pool() is None
    _clear()


def test_get_browser_pool_returns_set_pool():
    stub = FakeBrowserPool()
    try:
        set_browser_pool(stub)
        assert get_browser_pool() is stub
    finally:
        _clear()


@pytest.mark.asyncio
async def test_close_browser_pool_nulls_global():
    stub = FakeBrowserPool()
    try:
        set_browser_pool(stub)
        await close_browser_pool()
        assert stub._closed
        assert get_browser_pool() is None
    finally:
        _clear()


class _Mem:
    def __init__(self, total_bytes):
        self.total_bytes = total_bytes
        self.used_bytes = 0


def test_the_pool_override_env_is_gone(monkeypatch):
    """The pool is derived, not tunable: the retired override changes nothing.

    Kills the mutant that re-reads CRAWLUTRON_BROWSER_POOL_SIZE: the pool would
    then be 3 on this 3 GiB box instead of the derived 2.
    """
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(3 * 1024**3))
    monkeypatch.setattr(rp, "worker_count", lambda: 1)
    monkeypatch.setenv("CRAWLUTRON_BROWSER_POOL_SIZE", "3")
    assert bp.derive_browser_pool_size() == 2
