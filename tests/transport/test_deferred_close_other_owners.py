"""The other DeferredClose owners are bounded and record displaced closes (#2414)."""

from __future__ import annotations

import asyncio
import threading

from crawlutron.runtime.resource_lifecycle import clear_declined_closes, declined_closes
from crawlutron.transport import browser_pool as browser_pool_module
from crawlutron.transport import pooled_clients
from crawlutron.transport.browser_pool import BrowserPool
from crawlutron.transport.pooled_client_release import PooledClient, clear_pending_client_closes
from crawlutron.transport.pooled_clients import LoopBoundPooledClient
from tests._browser_doubles import GatedCloseRenderer
from tests._timing_harnesses import await_until


class _GatedPooledClient:
    """A pooled client whose async close waits until its gate opens."""

    def __init__(self, bound_loop: asyncio.AbstractEventLoop) -> None:
        self._bound_loop = bound_loop
        self.gate = asyncio.Event()
        self.closed = False

    async def aclose(self) -> None:
        await self.gate.wait()
        self.closed = True

    async def close(self) -> None:
        await self.aclose()


async def test_superseded_close_owner_is_bounded_and_records_displacement() -> None:
    """Mutant: an unbounded superseded-close owner retains every wedged client close."""
    clear_declined_closes()
    clear_pending_client_closes()
    cap = pooled_clients.PENDING_CLIENT_CLOSE_MAX
    foreign = asyncio.new_event_loop()
    foreign.close()
    namespace: dict[str, PooledClient | None] = {"slot": None}

    def _build(_settings: object = None) -> PooledClient:
        del _settings
        return _GatedPooledClient(foreign)

    pool: LoopBoundPooledClient = LoopBoundPooledClient(
        slot="slot",
        build=_build,
        is_closed=lambda client: bool(getattr(client, "closed", False)),
        lock=threading.Lock(),
        consults_settings=False,
        namespace=namespace,
    )
    scheduled: list[_GatedPooledClient] = []
    try:
        for _ in range(cap + 1):
            superseded = _GatedPooledClient(foreign)
            scheduled.append(superseded)
            namespace["slot"] = superseded
            pool.get()
        assert declined_closes().get(("superseded_close_evicted", "_GatedPooledClient"), 0) >= 1
        assert declined_closes().get(("superseded_close_abandoned", "_GatedPooledClient"), 0) >= 1
    finally:
        for client in scheduled:
            client.gate.set()
        await await_until(
            lambda: sum(client.closed for client in scheduled) >= cap,
            "the bounded superseded closes to finish",
        )
        clear_declined_closes()
        clear_pending_client_closes()


async def test_browser_pool_retired_close_owner_is_bounded_by_pool_size(monkeypatch) -> None:
    """Mutant: an unbounded retired-close owner retains every wedged renderer close."""
    clear_declined_closes()
    created: list[GatedCloseRenderer] = []

    def _factory(*, settings=None, warmup_urls=None) -> GatedCloseRenderer:
        del settings, warmup_urls
        renderer = GatedCloseRenderer(f"r{len(created)}")
        created.append(renderer)
        return renderer

    monkeypatch.setattr(browser_pool_module, "BrowserRenderer", _factory)
    pool = BrowserPool(pool_size=1)
    close_task: asyncio.Future[tuple[None, None]] | None = None
    try:
        await pool.initialize()
        first = await pool.acquire(timeout=1.0)
        await pool.close()
        pool.release(first)
        await pool.initialize()
        second = await pool.acquire(timeout=1.0)

        async def _release_during_close() -> None:
            await asyncio.sleep(0)
            pool.release(second)

        close_task = asyncio.gather(pool.close(), _release_during_close())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert declined_closes().get(("retired_close_evicted", "GatedCloseRenderer")) == 1
        assert declined_closes().get(("retired_close_abandoned", "GatedCloseRenderer")) == 1
    finally:
        for renderer in created:
            renderer.gate.set()
        if close_task is not None:
            await close_task
        await pool.wait_for_retired_closes()
        clear_declined_closes()
