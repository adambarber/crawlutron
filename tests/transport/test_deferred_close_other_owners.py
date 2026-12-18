"""The other DeferredClose owners are bounded and record displaced closes (#2414)."""

from __future__ import annotations

import asyncio
import gc
import threading

from crawlutron.runtime import process_state
from crawlutron.runtime.resource_lifecycle import (
    clear_declined_closes,
    declined_closes,
    last_reset_declined_closes,
)
from crawlutron.transport import browser_pool as browser_pool_module
from crawlutron.transport import pooled_clients
from crawlutron.transport.browser_pool import (
    BrowserPool,
    close_browser_pool,
    get_browser_pool,
    set_browser_pool,
)
from crawlutron.transport.pooled_client_release import PooledClient, clear_pending_client_closes
from crawlutron.transport.pooled_clients import LoopBoundPooledClient
from tests._browser_doubles import GatedCloseRenderer, owned_browser_pool
from tests._deferred_close_harnesses import (
    assert_closed_loop_retired_clean,
    assert_reset_clean,
    close_loop_with_events,
    start_on_idle_loop,
)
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
    assert process_state.owner_has_state(pooled_clients.__name__) is True, (
        "reset dropped the settling superseded close before it settled"
    )
    await await_until(
        lambda: not process_state.owner_has_state(pooled_clients.__name__),
        "the reset to cancel and settle the superseded close",
    )
    assert process_state.has_any_process_state() is False
    assert client.closed is False


def _closed_loop_superseded_close() -> tuple[list[_GatedPooledClient], list[dict[str, object]]]:
    """Schedule one superseded close on an idle loop and close the loop with events."""
    holder = [_GatedPooledClient()]
    loop = start_on_idle_loop(lambda: _supersede_via_public_pool(holder[0]), holder[0])
    return holder, close_loop_with_events(loop)


def test_closed_loop_superseded_close_reset_retires_and_records() -> None:
    """Mutant: reset drops a closed-loop superseded close without retiring it."""
    clear_declined_closes()
    holder, events = _closed_loop_superseded_close()
    try:
        assert process_state.owner_has_state(pooled_clients.__name__) is True
        process_state.reset_all_process_state()
        assert_closed_loop_retired_clean(pooled_clients.__name__, "_GatedPooledClient")
        holder.clear()
        gc.collect()
        assert events == [], f"the closed loop reported task destruction: {events!r}"
    finally:
        clear_declined_closes()


def test_double_reset_after_closed_loop_retirement_stays_clean() -> None:
    """Mutant: a stale reset-time decline leaves a second reset dirty."""
    clear_declined_closes()
    holder, events = _closed_loop_superseded_close()
    try:
        process_state.reset_all_process_state()
        assert_closed_loop_retired_clean(pooled_clients.__name__, "_GatedPooledClient")
        process_state.reset_all_process_state()
        assert_reset_clean(pooled_clients.__name__)
        assert last_reset_declined_closes() == {}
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
            assert process_state.owner_has_state(browser_pool_module.__name__) is True, (
                "reset dropped the singleton before the cancelled retired close settled"
            )
            await await_until(
                lambda: not process_state.owner_has_state(browser_pool_module.__name__),
                "the reset to cancel and settle the retired close",
            )
            assert get_browser_pool() is None, "the settled singleton stayed retained after reset"
            assert process_state.has_any_process_state() is False
            assert renderer.closed == 1
        finally:
            await _finish_browser_retired_closes(created, pool)


def _retire_browser_on_closed_loop(
    pool: BrowserPool, renderer: GatedCloseRenderer
) -> list[dict[str, object]]:
    """Start one retired browser close on an idle loop, then close the loop."""
    loop = start_on_idle_loop(lambda: _retire_one_renderer(pool), renderer)
    return close_loop_with_events(loop)


def test_closed_loop_browser_pool_reset_retires_and_records_without_events() -> None:
    """Mutant: reset drops a closed-loop browser retired close without retiring it."""
    clear_declined_closes()
    renderer = GatedCloseRenderer("r0")
    pool = BrowserPool.for_testing([renderer])
    try:
        with owned_browser_pool(pool):
            events = _retire_browser_on_closed_loop(pool, renderer)
            assert process_state.owner_has_state(browser_pool_module.__name__) is True
            process_state.reset_all_process_state()
            assert_closed_loop_retired_clean(browser_pool_module.__name__, "GatedCloseRenderer")
            assert get_browser_pool() is None
        assert renderer.closed == 1
        del pool, renderer
        gc.collect()
        assert events == [], f"the closed loop reported task destruction: {events!r}"
    finally:
        clear_declined_closes()


class _RetiresOnClosePool(BrowserPool):
    """A pool whose close leaves one freshly retired renderer close pending."""

    async def close(self) -> None:
        renderer = await self.acquire(timeout=1.0)
        await super().close()
        self.release(renderer)


async def test_close_browser_pool_retains_singleton_until_retired_close_settles() -> None:
    """Mutant: close drops the global pool while a retired close is still pending."""
    clear_declined_closes()
    renderer = GatedCloseRenderer("pending")
    pool = _RetiresOnClosePool.for_testing([renderer])
    try:
        set_browser_pool(pool)
        await close_browser_pool()
        assert get_browser_pool() is pool, "close dropped the singleton while a retired close was pending"
        assert process_state.owner_has_state(browser_pool_module.__name__) is True
        renderer.gate.set()
        await await_until(
            lambda: get_browser_pool() is None,
            "the retained singleton to drop when the retired close settles",
        )
        assert process_state.owner_has_state(browser_pool_module.__name__) is False
        assert renderer.closed == 1
    finally:
        renderer.gate.set()
        set_browser_pool(None)
        clear_declined_closes()


async def test_reset_then_synchronous_late_browser_schedule_keeps_singleton(monkeypatch) -> None:
    """Mutant: on_empty drops the singleton while a late replacement close is scheduled."""
    clear_declined_closes()
    pool, created = _gated_browser_pool(monkeypatch)
    try:
        with owned_browser_pool(pool):
            await pool.initialize()
            first = await pool.acquire(timeout=1.0)
            await pool.close()
            await pool.initialize()
            second = await pool.acquire(timeout=1.0)
            await pool.close()
            pool.release(first)
            assert len(created) == 2
            await await_until(lambda: created[0].started.is_set(), "the first retired close to start")
            process_state.reset_all_process_state()
            assert process_state.owner_has_state(browser_pool_module.__name__) is True
            pool.release(second)
            assert get_browser_pool() is pool, (
                "the replacement schedule dropped the retained singleton before owning the new close"
            )
            assert process_state.owner_has_state(browser_pool_module.__name__) is True
            created[1].gate.set()
            await await_until(
                lambda: get_browser_pool() is None,
                "the settled replacement close to drop the singleton",
            )
            assert process_state.owner_has_state(browser_pool_module.__name__) is False
            assert created[1].closed == 1
    finally:
        _open_renderer_gates(created)
        await _finish_browser_retired_closes(created, pool)


async def test_other_pool_settling_does_not_clear_another_retained_singleton() -> None:
    """Mutant: an unconditional empty drop lets another pool drop the retained singleton."""
    clear_declined_closes()
    first_renderer = GatedCloseRenderer("first")
    other_renderer = GatedCloseRenderer("other")
    first_pool = _RetiresOnClosePool.for_testing([first_renderer])
    other_pool = _RetiresOnClosePool.for_testing([other_renderer])
    try:
        set_browser_pool(first_pool)
        await close_browser_pool()
        assert get_browser_pool() is first_pool
        assert process_state.owner_has_state(browser_pool_module.__name__) is True
        await other_pool.close()
        other_renderer.gate.set()
        await other_pool.wait_for_retired_closes()
        assert get_browser_pool() is first_pool
        first_renderer.gate.set()
        await await_until(
            lambda: get_browser_pool() is None,
            "the retained singleton to drop when its own close settles",
        )
        assert process_state.owner_has_state(browser_pool_module.__name__) is False
    finally:
        first_renderer.gate.set()
        other_renderer.gate.set()
        await first_pool.wait_for_retired_closes()
        await other_pool.wait_for_retired_closes()
        set_browser_pool(None)
        clear_declined_closes()
