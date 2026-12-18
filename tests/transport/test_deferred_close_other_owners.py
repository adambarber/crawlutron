"""The other DeferredClose owners are bounded and record displaced closes (#2414)."""

from __future__ import annotations

import asyncio
import gc
import threading

from crawlutron.runtime import process_state
from crawlutron.runtime.resource_lifecycle import clear_declined_closes, declined_closes
from crawlutron.transport import browser_pool as browser_pool_module
from crawlutron.transport import pooled_clients
from crawlutron.transport.browser_pool import BrowserPool
from crawlutron.transport.pooled_client_release import PooledClient, clear_pending_client_closes
from crawlutron.transport.pooled_clients import LoopBoundPooledClient
from tests._browser_doubles import GatedCloseRenderer, owned_browser_pool
from tests._deferred_close_harnesses import close_loop_with_events, start_on_idle_loop
from tests._timing_harnesses import await_until


class _GatedPooledClient:
    """A pooled client whose async close waits until its gate opens."""

    def __init__(self, bound_loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._bound_loop = bound_loop
        self.started = threading.Event()
        self.gate = asyncio.Event()
        self.closed = False

    async def aclose(self) -> None:
        self.started.set()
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
    pool: LoopBoundPooledClient = LoopBoundPooledClient(
        slot="slot",
        build=_build_gated_pooled,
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


def _build_gated_pooled(_settings: object = None) -> PooledClient:
    """Build an unbound gated pooled client for the loop-bound pool descriptor."""
    return _GatedPooledClient()


def _supersede_via_public_pool(client: _GatedPooledClient) -> None:
    """Supersede one client through the public loop-bound pool descriptor."""
    namespace: dict[str, PooledClient | None] = {"slot": client}
    pool: LoopBoundPooledClient = LoopBoundPooledClient(
        slot="slot",
        build=_build_gated_pooled,
        is_closed=lambda candidate: bool(getattr(candidate, "closed", False)),
        lock=threading.Lock(),
        consults_settings=False,
        namespace=namespace,
    )
    pool.get()
    clear_pending_client_closes()


async def test_superseded_close_is_visible_to_process_state_and_reset_cancels_it() -> None:
    """Mutant: reset and has-state ignore the superseded close owner while pending."""
    clear_declined_closes()
    client = _GatedPooledClient()
    _supersede_via_public_pool(client)
    assert process_state.owner_has_state(pooled_clients.__name__) is True
    process_state.reset_all_process_state()
    await await_until(
        lambda: not process_state.owner_has_state(pooled_clients.__name__),
        "the reset to cancel and settle the superseded close",
    )
    assert client.closed is False


def test_closed_loop_superseded_close_reset_retires_and_records() -> None:
    """Mutant: reset drops a closed-loop superseded close without retiring it."""
    clear_declined_closes()
    holder = [_GatedPooledClient()]
    loop = start_on_idle_loop(lambda: _supersede_via_public_pool(holder[0]), holder[0])
    events = close_loop_with_events(loop)
    try:
        assert process_state.owner_has_state(pooled_clients.__name__) is True
        process_state.reset_all_process_state()
        assert process_state.owner_has_state(pooled_clients.__name__) is False
        assert declined_closes().get(("loop_closed", "_GatedPooledClient")) == 1
        holder.clear()
        gc.collect()
        assert events == [], f"the closed loop reported task destruction: {events!r}"
    finally:
        clear_declined_closes()


def _gated_browser_pool(monkeypatch) -> tuple[BrowserPool, list[GatedCloseRenderer]]:
    """Install a gated renderer factory and a one-slot pool over it."""
    created: list[GatedCloseRenderer] = []

    def _factory(*, settings=None, warmup_urls=None) -> GatedCloseRenderer:
        del settings, warmup_urls
        renderer = GatedCloseRenderer(f"r{len(created)}")
        created.append(renderer)
        return renderer

    monkeypatch.setattr(browser_pool_module, "BrowserRenderer", _factory)
    return BrowserPool(pool_size=1), created


async def _retire_one_renderer(pool: BrowserPool) -> None:
    """Check out the renderer, close the pool, then release it into a retired close."""
    await pool.initialize()
    first = await pool.acquire(timeout=1.0)
    await pool.close()
    pool.release(first)


def _open_renderer_gates(created: list[GatedCloseRenderer]) -> None:
    """Open every gated renderer close so retired closes can finish."""
    for renderer in created:
        renderer.gate.set()


async def _finish_browser_retired_closes(created: list[GatedCloseRenderer], pool: BrowserPool) -> None:
    """Open every renderer gate, join retired closes, and clear decline records."""
    _open_renderer_gates(created)
    await pool.wait_for_retired_closes()
    clear_declined_closes()


async def test_browser_pool_retired_close_owner_is_bounded_by_pool_size(monkeypatch) -> None:
    """Mutant: an unbounded retired-close owner retains every wedged renderer close."""
    clear_declined_closes()
    pool, created = _gated_browser_pool(monkeypatch)
    close_task: asyncio.Future[tuple[None, None]] | None = None
    try:
        await _retire_one_renderer(pool)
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
        _open_renderer_gates(created)
        if close_task is not None:
            await close_task
        await _finish_browser_retired_closes(created, pool)


async def test_browser_pool_retired_closes_visible_to_process_state_and_reset(monkeypatch) -> None:
    """Mutant: pending retired closes are invisible to process-state reset and has-state."""
    clear_declined_closes()
    pool, created = _gated_browser_pool(monkeypatch)
    with owned_browser_pool(pool):
        try:
            await _retire_one_renderer(pool)
            renderer = created[0]
            await await_until(lambda: renderer.closed == 1, "the retired close to start")
            assert process_state.owner_has_state(browser_pool_module.__name__) is True
            process_state.reset_all_process_state()
            await await_until(
                lambda: not process_state.owner_has_state(browser_pool_module.__name__),
                "the reset to cancel and settle the retired close",
            )
            assert renderer.closed == 1
        finally:
            await _finish_browser_retired_closes(created, pool)
