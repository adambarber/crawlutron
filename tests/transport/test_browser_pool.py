"""Browser pool: worker acquisition, timeout, sizing and global worker edges."""

import inspect

import pytest

import crawlutron.transport.browser_pool as bp
from crawlutron.runtime import pressure_sizing as rp
from crawlutron.runtime import resource_budget as rb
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


@pytest.fixture(autouse=True)
def _clear_pool_env(monkeypatch):
    # Ensure no explicit override leaks between tests.
    monkeypatch.delenv("CRAWLUTRON_BROWSER_POOL_SIZE", raising=False)
    yield


def test_explicit_override_wins(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_BROWSER_POOL_SIZE", "3")
    assert bp.derive_browser_pool_size() == 3


def test_explicit_override_rejects_garbage(monkeypatch):
    monkeypatch.setenv("CRAWLUTRON_BROWSER_POOL_SIZE", "not-a-number")
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(3 * 1024**3))
    # garbled override -> falls through to budget derivation (3GiB -> 2)
    assert bp.derive_browser_pool_size() == 2


@pytest.mark.parametrize("raw", ["0", "-5", "  "])
def test_nonpositive_or_blank_override_falls_through(monkeypatch, raw):
    # An override that cannot mean a pool size (zero, negative, blank) is garbage, not a clamp-to-1 request:
    # derivation owns the sizing.
    monkeypatch.setenv("CRAWLUTRON_BROWSER_POOL_SIZE", raw)
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(3 * 1024**3))
    assert bp.derive_browser_pool_size() == 2


def test_budget_derivation_3g_defaults(monkeypatch):
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(3 * 1024**3))
    # 0.5 * 3GiB / 700MiB ~= 2.19 -> floor 2
    assert bp.derive_browser_pool_size() == 2


def test_budget_derivation_on_a_big_host_uses_the_ram_budget(monkeypatch):
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(64 * 1024**3))
    monkeypatch.setattr(rb, "available_cpus", lambda: 64.0)
    # 0.5 * 64GiB / 700MiB ~= 46: RAM and CPU both afford it, so the pool is 46.
    assert bp.derive_browser_pool_size() == 46


def test_no_limit_falls_back_to_one(monkeypatch):
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(0))
    assert bp.derive_browser_pool_size() == 1


def _three_gib_memory(monkeypatch) -> None:
    """The derived-size branch's memory reading: 3 GiB derives a pool of two."""
    monkeypatch.setattr(rp, "read_memory_stats", lambda: _Mem(3 * 1024**3))


def test_pool_uses_derived_size(monkeypatch):
    _three_gib_memory(monkeypatch)
    pool = bp.BrowserPool()
    assert pool.pool_size == 2


def test_explicit_pool_size_arg_wins(monkeypatch):
    _three_gib_memory(monkeypatch)
    pool = bp.BrowserPool(pool_size=1)
    assert pool.pool_size == 1


class TestCloseLeavesNoStaleRendererToAcquire:
    """close() retired renderers but kept handing them out."""

    @staticmethod
    def _pool(pool_size: int = 2) -> BrowserPool:
        # A real BrowserRenderer never launches a browser at construction, so the pool, its renderers and the
        # whole
        return BrowserPool(pool_size=pool_size)

    async def test_acquire_after_a_recycle_returns_a_live_renderer(self):
        pool = self._pool()
        await pool.initialize()
        in_use = await pool.acquire()
        pool.release(in_use)

        await pool.close()
        await pool.initialize()

        # The recycled generation answers acquire with a usable renderer.
        renderer = await pool.acquire()
        try:
            pool.release(renderer)
        finally:
            await pool.close()

    async def test_a_recycled_pool_hands_out_only_live_renderers(self):
        """A recycled generation serves exactly ``pool_size`` renders and
        never a renderer the prior generation retired. Plants the one real
        leak path -- release after close -- and asserts acquire is clean."""
        pool = self._pool()
        await pool.initialize()
        # Plant the leak: a renderer checked out when close() runs, then released
        # back afterwards -- the one caller able to re-queue a retired renderer.
        checked_out = await pool.acquire()
        await pool.close()
        pool.release(checked_out)

        await pool.initialize()
        try:
            acquired = [await pool.acquire() for _ in range(pool.pool_size)]
            try:
                # A resurrected renderer in the queue would be handed out here.
                assert all(r is not checked_out for r in acquired)
                # A leaked queued renderer would make a pool_size+1-th acquire
                # succeed; a clean pool must be exhausted instead.
                with pytest.raises(BrowserPoolExhaustedError):
                    await pool.acquire(timeout=0.05)
            finally:
                for renderer in acquired:
                    pool.release(renderer)
        finally:
            await pool.close()
        assert len(pool) == 0, "close left closed renderers in the queue"

    async def test_releasing_a_renderer_after_close_does_not_resurrect_it(self):
        """The other route to the same retired renderer.

        A renderer checked out when ``close`` runs comes back afterwards -- the
        one caller able to re-queue it, so the drop belongs in ``release``.
        """
        pool = self._pool()
        await pool.initialize()
        checked_out = await pool.acquire()

        await pool.close()
        pool.release(checked_out)

        assert len(pool) == 0, "a closed renderer was returned to the pool"

        # And the live generation still accepts its own renderers.
        await pool.initialize()
        try:
            live = await pool.acquire()
            pool.release(live)
            assert len(pool) == pool.pool_size
        finally:
            await pool.close()
