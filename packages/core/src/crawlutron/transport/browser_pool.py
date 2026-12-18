"""Browser pool: manages N persistent BrowserRenderer instances.

reads time.monotonic() for pool deadlines

wall-consumer
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.browser_pool_exhausted import BrowserPoolExhaustedError
from crawlutron.models.crawl_job import CrawlJob
from crawlutron.models.crawl_result import CrawlResult
from crawlutron.models.taxonomy import CrawlStrategyName
from crawlutron.runtime import process_state
from crawlutron.runtime.pool import AsyncPool
from crawlutron.runtime.pressure_sizing import (
    derive_browser_pool_size as derive_browser_pool_size,
)
from crawlutron.runtime.resource_budget import (
    BROWSER_RAM_FRACTION,
)
from crawlutron.runtime.resource_lifecycle import DeferredClose, record_declined_close
from crawlutron.transport.browser import BrowserRenderer
from crawlutron.transport.results import crawl_result_from_exception
from crawlutron.vocabulary.strategies import BROWSER_HEADED_WARMED, BROWSER_HEADLESS

logger = logging.getLogger(__name__)


# Default bound for BrowserPool.acquire. Renders carry their own per-URL budget;
# this only stops a leaked renderer from hanging waiters with no diagnostics.
BROWSER_POOL_ACQUIRE_TIMEOUT_SECONDS: float = 60.0

# --- RAM-budget-aware browser pool sizing ---
# Each renderer holds ~600-900 MiB; sizing lives in derive_browser_pool_size.


def _record_retired_close_evicted(renderer: BrowserRenderer) -> None:
    """Record a retired renderer close displaced by the pool-size ceiling."""
    record_declined_close("retired_close_evicted", type(renderer).__name__)


def _record_retired_close_abandoned(renderer: BrowserRenderer) -> None:
    """Record a retired renderer close released unsettled past the ceiling."""
    record_declined_close("retired_close_abandoned", type(renderer).__name__)


def _drop_retained_singleton(owner: DeferredClose[BrowserRenderer]) -> None:
    """Drop the global pool once reset-retained retired closes reach zero."""
    global _browser_pool_singleton, _RETAINED_RETIRED_CLOSES
    if _RETAINED_RETIRED_CLOSES is not owner or owner.pending_count != 0:
        return
    _RETAINED_RETIRED_CLOSES = None
    if _browser_pool_singleton is not None and _browser_pool_singleton._retired_closes is owner:
        _browser_pool_singleton = None


class BrowserPool:
    """Pool of persistent BrowserRenderer instances.

    Provides acquire/release semantics so multiple concurrent crawl requests
    share a fixed set of browser processes.
    """

    def __init__(
        self,
        *,
        pool_size: int | None = None,
        settings: CrawlerSettings | None = None,
        warmup_urls: list[str] | None = None,
    ) -> None:
        self._pool_size = pool_size or derive_browser_pool_size()
        self._settings = settings
        self._warmup_urls = warmup_urls
        self._renderers: list[BrowserRenderer] = []
        self._available: asyncio.Queue[BrowserRenderer] = asyncio.Queue()
        # Renderers currently checked out: close() must not sweep them mid-render.
        self._checked_out: set[BrowserRenderer] = set()
        # Renderers close() skipped as checked out: release() closes EXACTLY
        # these -- never inferred from the initialized flag (#589).
        self._retired: set[BrowserRenderer] = set()
        # Renderers whose close is scheduled: the single ownership chokepoint,
        # neither release() nor the sweep may close one of these again (#590).
        self._close_owned: set[BrowserRenderer] = set()
        self._retired_closes = DeferredClose[BrowserRenderer](
            aclose=lambda r: r.close(),
            max_pending=self._pool_size,
            on_evict=_record_retired_close_evicted,
            on_abandon=_record_retired_close_abandoned,
            on_empty=_drop_retained_singleton,
        )
        self._lock = asyncio.Lock()
        self._initialized = False
        # Acquires suspended on the queue: close() wakes each with a clean
        # refusal instead of letting one starve or take a swept renderer (#590).
        self._closing = asyncio.Event()
        #: A closed pool stays closed until an explicit initialize() reopens it.
        self._closed = False

    @property
    def pool_size(self) -> int:
        """The number of renderers this pool manages."""
        return self._pool_size

    @classmethod
    def for_testing(cls, renderers: list[BrowserRenderer]) -> BrowserPool:
        """A pre-initialized pool over the GIVEN renderers -- the public door for
        tests that need a live pool without real browser processes. Not a
        production path: initialize() is where real renderers come from."""
        pool = cls(pool_size=len(renderers))
        for renderer in renderers:
            pool._renderers.append(renderer)
            pool._available.put_nowait(renderer)
        pool._initialized = True
        return pool

    async def initialize(self) -> None:
        """Create and warm up all browser renderers."""
        async with self._lock:
            if self._initialized:
                return
            # A reopen starts a fresh generation: an entry close() did not hand
            # out -- a racing requeue of a swept renderer -- has no owner here (#2096).
            kept: list[BrowserRenderer] = []
            while not self._available.empty():
                queued = self._available.get_nowait()
                if queued in self._renderers:
                    kept.append(queued)
            for queued in kept:
                self._available.put_nowait(queued)
            for i in range(self._pool_size):
                # warmup_urls is the one renderer knob the pool forwards; declared
                # as its own typed parameter rather than an opaque kwargs bag.
                renderer = BrowserRenderer(settings=self._settings, warmup_urls=self._warmup_urls)
                self._renderers.append(renderer)
                await self._available.put(renderer)
                logger.info("browser_pool_renderer_created", extra={"index": i})
            self._initialized = True
            self._closed = False
            logger.info(
                "browser_pool_initialized",
                extra={"pool_size": self._pool_size, "ram_fraction": BROWSER_RAM_FRACTION},
            )
            self._closing.clear()

    async def acquire(self, timeout: float | None = BROWSER_POOL_ACQUIRE_TIMEOUT_SECONDS) -> BrowserRenderer:
        """Acquire a renderer from the pool; the wait is bounded so a leaked renderer
        shrinks capacity loudly. ``timeout=None`` only when the caller owns a deadline.
        A suspended acquire re-checks under the lock after a close() wake (#590).
        """
        if self._closed:
            # A closed pool refuses rather than silently rebuilding a fresh generation.
            raise BrowserPoolExhaustedError("The pool is closed; acquire refuses rather than rebuild it.")
        if not self._initialized:
            await self.initialize()
        if timeout is None:
            renderer = await self._wait_available()
        else:
            try:
                renderer = await asyncio.wait_for(self._wait_available(), timeout)
            except TimeoutError:
                self._log_exhaustion(timeout)
                raise BrowserPoolExhaustedError(
                    f"No browser renderer available within {timeout}s "
                    f"(available={self._available.qsize()}, pool_size={self._pool_size}). "
                    "The pool is exhausted or a renderer leaked; try again later."
                ) from None
        try:
            async with self._lock:
                if self._closing.is_set() or not self._initialized or renderer not in self._renderers:
                    # close() swept this renderer out from under the suspended wait;
                    # the pool no longer owns it, so the acquire is refused (#590).
                    raise BrowserPoolExhaustedError(
                        "The pool closed while this acquire was waiting; no renderer was handed out."
                    )
                self._checked_out.add(renderer)
        except BaseException:
            # Popped by _wait_available but never checked out: a cancelled
            # acquire returns it; a swept or closing one is not requeued (#2096).
            self._requeue_owned(renderer)
            raise
        logger.debug("browser_pool_acquired", extra={"available": self._available.qsize()})
        return renderer

    async def _wait_available(self) -> BrowserRenderer:
        """One wait on the queue, raced against the closing flag: close() sets the
        flag and a suspended waiter wakes refused, never holding a swept renderer.
        If the wait is cancelled after the queue delivers, the renderer is requeued."""
        get_task = asyncio.ensure_future(self._available.get())
        closing_task = asyncio.ensure_future(self._closing.wait())
        try:
            await asyncio.wait({get_task, closing_task}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            # Exceptional exit (including cancellation): if get_task completed
            # normally with a renderer, requeue it before propagating.
            if get_task.done() and not get_task.cancelled():
                self._requeue_owned(get_task.result())
            raise
        finally:
            # Await cancelled helpers to avoid ghost waiters; suppress only
            # CancelledError.
            closing_task.cancel()
            try:
                await closing_task
            except asyncio.CancelledError:
                pass
            if not get_task.done():
                get_task.cancel()
                try:
                    await get_task
                except asyncio.CancelledError:
                    pass
        # If the pool is closing and get_task didn't complete normally,
        # refuse cleanly.
        if self._closing.is_set() and (not get_task.done() or get_task.cancelled()):
            raise BrowserPoolExhaustedError("The pool is closing; no renderer was handed out.")
        return get_task.result()

    def _requeue_owned(self, renderer: BrowserRenderer) -> None:
        """The one requeue for a popped, un-handed-out renderer: it returns only
        while the pool owns and serves it. A closing pool drops it -- close() owns
        its close, and a post-drain requeue would poison the next generation."""
        if renderer in self._renderers and not self._closing.is_set():
            self._available.put_nowait(renderer)

    def _log_exhaustion(self, timeout: float | None) -> None:
        available = self._available.qsize()
        logger.warning(
            "browser_pool_acquire_timeout",
            extra={"available": available, "pool_size": self._pool_size, "timeout_seconds": timeout},
        )

    def release(self, worker: BrowserRenderer) -> None:
        """The release state machine, exact on pool state. Renderer closes have one
        ownership chokepoint: ``_close_owned`` plus disjoint ownership sets -- a
        renderer leaving ``_retired`` leaves ``_checked_out`` then (#589-#641).
        """
        if worker in self._retired:
            self._retired.discard(worker)
            self._checked_out.discard(worker)
            self._close_owned.add(worker)
            self._retired_closes.schedule(worker)
            return
        if self._closing.is_set() and worker in self._checked_out:
            # A release landing during close's sweep: the renderer is closed
            # here, not enqueued into a dead pool (#590) -- owned at schedule time.
            self._checked_out.discard(worker)
            self._close_owned.add(worker)
            self._retired_closes.schedule(worker)
            return
        if self._initialized and worker in self._checked_out:
            self._checked_out.discard(worker)
            self._available.put_nowait(worker)
            logger.debug("browser_pool_released", extra={"available": self._available.qsize()})
            return
        if self._initialized and any(r is worker for r in self._renderers):
            logger.warning(
                "browser_pool_release_refused_not_checked_out",
                extra={"renderer": type(worker).__name__, "checked_out": bool(worker in self._checked_out)},
            )
            return
        logger.warning(
            "browser_pool_release_refused_foreign",
            extra={"renderer": type(worker).__name__, "initialized": self._initialized},
        )

    async def close(self) -> None:
        """Close all idle renderers and drain the queue; CHECKED-OUT renderers are
        not swept mid-render -- their reap belongs to release()'s retired path.
        The queue drains BEFORE the sweep (#590)."""
        async with self._lock:
            self._closing.set()
            while True:
                try:
                    self._available.get_nowait()
                except asyncio.QueueEmpty:
                    break
            for renderer in self._renderers:
                if renderer in self._close_owned:
                    continue
                if renderer in self._checked_out:
                    # Not swept mid-render: release() owes this renderer its
                    # close via the retired path, which the drain below joins.
                    self._retired.add(renderer)
                    continue
                try:
                    # Every close the pool performs enters the chokepoint, so a
                    # renderer the sweep closed is owned from that moment.
                    self._close_owned.add(renderer)
                    await renderer.close()
                except Exception as e:
                    logger.warning("browser_pool_renderer_close_failed", extra={"error": str(e)})
            self._renderers.clear()
            self._checked_out.clear()
            # _retired is deliberately NOT cleared: entries parked here owe their
            # close to a LATER release (the #C6 leak path survives pool death).
            self._initialized = False
            self._closed = True
            await self._retired_closes.drain()
            logger.info("browser_pool_closed", extra={"available": self._available.qsize()})

    async def wait_for_retired_closes(self) -> None:
        """Await every in-flight retired close -- the deterministic join for
        release-then-assert flows; close() waits the same drain."""
        await self._retired_closes.drain()

    def __len__(self) -> int:
        """How many renderers the pool holds (before init, none)."""
        return len(self._renderers)

    @property
    def browser_strategy(self) -> CrawlStrategyName:
        """The ``CrawlStrategyName`` label for this pool's homogeneous renders.

        The first renderer's profile stands for the pool (headed-warmed if it
        carries warmup URLs, else plain headless); before init, the kwargs decide.
        """
        warmup = self._warmup_urls
        if self._renderers:
            # The renderers resolve warmup URLs from the environment when the
            # constructor did not pass them, so the live list is authoritative.
            warmup = self._renderers[0].warmup_urls
        if warmup:
            return BROWSER_HEADED_WARMED
        return BROWSER_HEADLESS


if TYPE_CHECKING:
    # Static conformance, checked by mypy (the type gate): BrowserPool must satisfy
    # AsyncPool[BrowserRenderer]. A drift in acquire/release/__len__ fails the gate.
    _BROWSER_POOL_IS_AN_ASYNC_POOL: AsyncPool[BrowserRenderer] = BrowserPool(pool_size=1)


_BROWSER_STRATEGIES: frozenset[CrawlStrategyName] = frozenset({BROWSER_HEADLESS, BROWSER_HEADED_WARMED})


class PooledBrowserWorker:
    """Callable that acquires a renderer, renders, and releases -- the
    ``browser_worker`` callback for crawl and render requests. Its failure path
    returns the contracted ``CrawlResult`` shape rather than raising.
    """

    def __init__(self, pool: BrowserPool, *, strategy: CrawlStrategyName | None = None) -> None:
        self._pool = pool
        # Explicit when the caller names the chain entry; otherwise the pool's
        # renderer config supplies the mode. Validated here, not at use.
        if strategy is not None and strategy not in _BROWSER_STRATEGIES:
            raise ValueError(
                f"browser worker strategy must be one of {sorted(_BROWSER_STRATEGIES)}, got {strategy!r}"
            )
        self._strategy: CrawlStrategyName | None = strategy

    def _configured_strategy(self) -> CrawlStrategyName:
        if self._strategy is not None:
            return self._strategy
        # The pool publishes browser_strategy as the same CrawlStrategyName alias,
        # so the returned value is a declared member and nothing needs narrowing.
        return self._pool.browser_strategy

    async def __call__(self, job: CrawlJob) -> CrawlResult:
        started = time.monotonic()
        # The browser mode this pool actually renders with, resolved before any
        # attempt so the success and failure paths label the result identically.
        strategy = self._configured_strategy()
        try:
            renderer = await self._pool.acquire()
            try:
                result = await renderer.render(job.url, job.options, policy=job.host_policy)
                # The renderer does not know the pool's configured mode, so it
                # leaves the slot empty; fill it here, at the one boundary that does.
                if result.attempt.strategy is None:
                    result = replace(result, attempt=replace(result.attempt, strategy=strategy))
                return result
            finally:
                self._pool.release(renderer)
        except Exception as error:
            # Acquire must not escape: an exception would land in the scheduler's
            # blanket envelope and lose the re-queue, so return the contracted shape.
            return crawl_result_from_exception(
                error=error,
                url=job.url,
                domain=job.domain,
                strategy=strategy,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )


# Global pool instance (initialized at startup)
_browser_pool_singleton: BrowserPool | None = None
_RETAINED_RETIRED_CLOSES: DeferredClose[BrowserRenderer] | None = None


def _retain_or_drop_singleton(pool: BrowserPool | None) -> None:
    """Drop the global pool when its retired closes are clean, else retain it."""
    global _browser_pool_singleton, _RETAINED_RETIRED_CLOSES
    if pool is None:
        return
    if pool._retired_closes.pending_count > 0:
        _RETAINED_RETIRED_CLOSES = pool._retired_closes
        return
    _RETAINED_RETIRED_CLOSES = None
    if _browser_pool_singleton is pool:
        _browser_pool_singleton = None


def get_browser_pool() -> BrowserPool | None:
    """Get the global browser pool (set up during lifespan), or None before it;
    never lazily constructs a divergent, wrongly-sized pool -- the size comes
    from settings at startup, not re-derived here.
    """
    return _browser_pool_singleton


def set_browser_pool(pool: BrowserPool | None) -> BrowserPool | None:
    """Set the global browser pool (for testing). Returns previous pool."""
    global _browser_pool_singleton, _RETAINED_RETIRED_CLOSES
    old = _browser_pool_singleton
    if pool is not _browser_pool_singleton:
        _RETAINED_RETIRED_CLOSES = None
    _browser_pool_singleton = pool
    return old


async def initialize_browser_pool(settings: CrawlerSettings | None = None) -> BrowserPool:
    """Initialize the global browser pool with settings."""
    global _browser_pool_singleton, _RETAINED_RETIRED_CLOSES
    _RETAINED_RETIRED_CLOSES = None
    _browser_pool_singleton = BrowserPool(settings=settings)
    await _browser_pool_singleton.initialize()
    return _browser_pool_singleton


async def close_browser_pool() -> None:
    """Close the global browser pool, keeping it tracked while retired closes settle."""
    pool = _browser_pool_singleton
    if pool is not None:
        await pool.close()
        _retain_or_drop_singleton(pool)


def _reset() -> None:
    """Settle the process-wide pool's retired closes and drop it once clean."""
    pool = _browser_pool_singleton
    if pool is None:
        return
    pool._retired_closes.cancel_and_settle()
    _retain_or_drop_singleton(pool)


def _has() -> bool:
    """Whether the process-wide pool still owns pending retired closes."""
    return _browser_pool_singleton is not None and _browser_pool_singleton._retired_closes.pending_count > 0


process_state.register(__name__, _reset, _has)
