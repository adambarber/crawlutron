"""Prometheus metrics: shared counters, process-local gauges, optional store."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from typing import TYPE_CHECKING

from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.runtime import process_state
from crawlutron.runtime.metrics_exposition import FAMILIES, CountersSnapshot, render_exposition
from crawlutron.storage.safe_db import allow_on_loop

if TYPE_CHECKING:
    from crawlutron.storage.coordination_counters import CoordinationCounters

# Labelled families: the store keys a family under "<prefix><label>"; one prefix read yields every series.
_STRATEGY_PREFIX = "strategy:"
_CLASSIFICATION_PREFIX = "classification:"
_PROVIDER_PREFIX = "search_provider:"
_CALLER_PREFIX = "caller:"
_SEARCH_CALLER_PREFIX = "search_caller:"

# Fail-closed bound: 256 caller-labelled series per family; new callers past
# it fold into one reserved overflow series so bare and sum stay exact.
_MAX_CALLER_SERIES = 256
_OVERFLOW_SERIES = "__overflow__"


class MetricsStore:
    """Service counters, optionally shared across worker processes."""

    def __init__(self, counters: CoordinationCounters | None = None) -> None:
        self._counters = counters
        #: Bumped on every binding publish; a restore compares the value it captured.
        self._binding_generation = 0
        #: One dict for every counter and label; a counter is added in one place, store-attached or not.
        self._local: dict[str, float] = {}
        #: One write lock serializes the local RMW and binding publish across threads.
        self._write_lock = threading.RLock()
        #: Serializes cold caller-series admission (source read + cap check + insert)
        #: so the series cap stays exact; only off-loop admission takes it, never the loop.
        self._series_lock = threading.Lock()
        #: (prefix, caller_id) -> admitted series; __overflow__ fold decisions are remembered.
        self._known_series: dict[tuple[str, str], str] = {}
        self.resource_memory_utilization: float = 0.0
        self.resource_cpu_utilization: float = 0.0
        #: Shared cookie writes refused for want of an encryption key; process-local
        #: because the refusing store is per-process even when counters are shared.
        self.cookie_writes_refused: float = 0.0

    # Writes happen in observe/record; reads build one CountersSnapshot from one source dict.

    def _add(self, key: str, delta: float) -> None:
        # The binding publish holds this lock, so an add can never land in a store
        # a rebind already flushed: it commits before the swap or goes to the new one.
        with self._write_lock:
            store = self._counters
            if store is not None:
                store.add_pending(key, delta)
                return
            self._local[key] = self._local.get(key, 0.0) + delta

    def _flush_pending(self) -> None:
        """Commit accumulated deltas to the shared store in one transaction."""
        store = self._counters
        if store is not None:
            store.flush()

    def _source(self) -> dict[str, float]:
        store = self._counters
        if store is None:
            with self._write_lock:
                return dict(self._local)
        return store.snapshot()

    def _labelled(self, source: dict[str, float], prefix: str) -> dict[str, float]:
        return {key.removeprefix(prefix): value for key, value in source.items() if key.startswith(prefix)}

    def _caller_series(self, source: dict[str, float], prefix: str, caller_id: str) -> str:
        """Caller series under the cap: new callers past it fold into the one
        overflow series, keeping bare and sum(labels) exact."""
        key = prefix + caller_id
        if key in source:
            return caller_id
        distinct = sum(1 for existing in source if existing.startswith(prefix))
        return _OVERFLOW_SERIES if distinct >= _MAX_CALLER_SERIES else caller_id

    async def snapshot(self) -> CountersSnapshot:
        """Every counter as one typed record."""
        store = self._counters
        if store is not None:
            source = await store.asnapshot()
        else:
            # Copy under the write lock so exposition never iterates a resizing dict.
            with self._write_lock:
                source = dict(self._local)
        return CountersSnapshot(
            crawl_requests_total=source.get("crawl_requests_total", 0.0),
            crawl_requests_accepted_total=source.get("crawl_requests_accepted_total", 0.0),
            crawl_results_total=source.get("crawl_results_total", 0.0),
            crawl_success_total=source.get("crawl_success_total", 0.0),
            crawl_failure_total=source.get("crawl_failure_total", 0.0),
            crawl_errors_total=source.get("crawl_errors_total", 0.0),
            total_elapsed_ms=source.get("total_elapsed_ms", 0.0),
            search_requests_total=source.get("search_requests_total", 0.0),
            search_results_total=source.get("search_results_total", 0.0),
            search_errors_total=source.get("search_errors_total", 0.0),
            search_total_elapsed_ms=source.get("search_total_elapsed_ms", 0.0),
            resource_throttle_batches_total=source.get("resource_throttle_batches_total", 0.0),
            extraction_doc_pool_unavailable_total=source.get("extraction_doc_pool_unavailable_total", 0.0),
            auth_refusals_total=source.get("auth_refusals_total", 0.0),
            key_verify_throttle_trips_total=source.get("key_verify_throttle_trips_total", 0.0),
            anonymous_throttle_refusals_total=source.get("anonymous_throttle_refusals_total", 0.0),
            admin_auth_failures_total=source.get("admin_auth_failures_total", 0.0),
            strategy_counts=self._labelled(source, _STRATEGY_PREFIX),
            classification_counts=self._labelled(source, _CLASSIFICATION_PREFIX),
            search_provider_counts=self._labelled(source, _PROVIDER_PREFIX),
            caller_counts=self._labelled(source, _CALLER_PREFIX),
            search_caller_counts=self._labelled(source, _SEARCH_CALLER_PREFIX),
        )

    def _try_record_warm_caller(self, prefix: str, caller_id: str) -> bool:
        """Record an empty or warm caller tally inline; False means a cold miss.
        The lookup and add share ``_write_lock`` so they are atomic with a bind's cache
        clear and swap: a warm add lands in the store it looked up against."""
        if not caller_id:
            return True
        with self._write_lock:
            series = self._known_series.get((prefix, caller_id))
            if series is None:
                return False
            self._add(prefix + series, 1)
            return True

    def _record_caller_series(self, prefix: str, caller_id: str) -> None:
        """Caller series under the cap: warm inline, else read the store once under
        the series lock and remember the fold-or-mint decision. The source read stays
        outside the write lock; a bind or reset makes a stale generation retry."""
        if self._try_record_warm_caller(prefix, caller_id):
            return
        with self._series_lock:
            if self._try_record_warm_caller(prefix, caller_id):
                return
            while True:
                with self._write_lock:
                    generation = self._binding_generation
                source = self._source()
                with self._write_lock:
                    if generation != self._binding_generation:
                        continue
                    series = self._caller_series(source, prefix, caller_id)
                    #: only own-series admissions are remembered; __overflow__
                    #: resolutions are re-derived from the store so the dict stays capped.
                    if series != _OVERFLOW_SERIES:
                        self._known_series[(prefix, caller_id)] = series
                    self._add(prefix + series, 1)
                    return

    async def _observe_caller(self, prefix: str, caller_id: str) -> None:
        """Record one caller tally: empty and warm ids stay on the loop; only a miss hops."""
        if self._try_record_warm_caller(prefix, caller_id):
            return
        await asyncio.to_thread(self._record_caller_series, prefix, caller_id)

    def admitted_series_count(self) -> int:
        """Caller series admitted under their own names (never overflow); bounded by the series cap."""
        return len(self._known_series)

    def parked_local_increment(self, key: str, parked: threading.Event, released: threading.Event) -> None:
        """Test seam: one local-path increment read-modify-written with the write
        lock held and parked between read and write; bind_counters starts parked so carryover is flushed."""
        with self._write_lock:
            old = self._local.get(key, 0.0)
            parked.set()
            released.wait(timeout=5)
            self._local[key] = old + 1.0

    def write_lock_held(self) -> bool:
        """Test seam: whether another thread holds the write lock right now."""
        acquired = self._write_lock.acquire(blocking=False)
        if acquired:
            self._write_lock.release()
        return not acquired

    def series_lock_held(self) -> bool:
        """Test seam: whether a cold caller-series admission holds the series lock."""
        return self._series_lock.locked()

    async def observe_crawl(
        self,
        *,
        accepted: bool = False,
        results: Sequence[EngineCrawlResult] | None = None,
        elapsed_ms: float = 0.0,
        errors: int = 0,
        caller_id: str = "",
    ) -> None:
        self._add("crawl_requests_total", 1)
        await self._observe_caller(_CALLER_PREFIX, caller_id)
        if accepted:
            self._add("crawl_requests_accepted_total", 1)
        if results:
            self._add("crawl_results_total", len(results))
            for result in results:
                if result.status == "success":
                    self._add("crawl_success_total", 1)
                else:
                    self._add("crawl_failure_total", 1)
                classification = result.classification
                if classification:
                    self._add(_CLASSIFICATION_PREFIX + str(classification), 1)
                strategy = result.selected_strategy
                if strategy:
                    self._add(_STRATEGY_PREFIX + str(strategy), 1)
        self._add("total_elapsed_ms", elapsed_ms)
        self._add("crawl_errors_total", errors)
        store = self._counters
        if store is not None:
            await store.aflush()

    async def observe_search(
        self,
        *,
        provider: str,
        results: int = 0,
        elapsed_ms: float = 0.0,
        errors: int = 0,
        caller_id: str = "",
    ) -> None:
        self._add("search_requests_total", 1)
        self._add("search_results_total", results)
        self._add("search_errors_total", errors)
        if provider:
            self._add(_PROVIDER_PREFIX + provider, results)
        await self._observe_caller(_SEARCH_CALLER_PREFIX, caller_id)
        self._add("search_total_elapsed_ms", elapsed_ms)
        store = self._counters
        if store is not None:
            await store.aflush()

    async def _commit(self, name: str) -> None:
        """Record one counter and commit the batch off the event loop."""
        self._add(name, 1)
        store = self._counters
        if store is not None:
            await store.aflush()

    def _record(self, name: str) -> None:
        """Count one event, then commit the batch in one transaction."""
        self._add(name, 1)
        self._flush_pending()

    def record_cookie_write_refusal(self) -> None:
        """Count one shared cookie write the store refused to persist."""
        self.cookie_writes_refused += 1.0

    async def record_throttle(self) -> None:
        await self._commit("resource_throttle_batches_total")

    def record_doc_pool_unavailable(self) -> None:
        self._record("extraction_doc_pool_unavailable_total")

    async def record_auth_refusal(self) -> None:
        await self._commit("auth_refusals_total")

    def record_key_verify_throttle_trip(self) -> None:
        self._record("key_verify_throttle_trips_total")

    def record_anonymous_throttle_refusal(self) -> None:
        self._record("anonymous_throttle_refusals_total")

    def record_admin_auth_failure(self) -> None:
        self._record("admin_auth_failures_total")

    @property
    def counters(self) -> CoordinationCounters | None:
        """The shared storage backing these counters, or None before binding."""
        return self._counters

    @property
    def local_counters(self) -> dict[str, float]:
        """Increments held locally, not yet carried into a bound store."""
        with self._write_lock:
            return dict(self._local)

    def _publish_binding(self, counters: CoordinationCounters | None) -> int:
        """Set the binding and return its generation; the caller holds the write lock."""
        self._counters = counters
        self._binding_generation += 1
        return self._binding_generation

    async def bind_counters(self, counters: CoordinationCounters) -> None:
        """Attach shared storage mid-life: carry local counters over, flush the displaced store.

        The swap is not a teardown: the displaced store's close belongs to its owner.
        """
        with self._write_lock:
            previous = self._counters
            if previous is None:
                carried = self._local
                self._local = {}
            else:
                carried = {}
            generation = self._publish_binding(counters)
            self._known_series.clear()
        if previous is not None:
            try:
                await previous.aflush()
            except BaseException:
                with self._write_lock:
                    if self._binding_generation == generation:
                        self._publish_binding(previous)
                raise
        elif carried:
            try:
                await counters.a_add_many(carried)
            except BaseException:
                with self._write_lock:
                    if self._binding_generation == generation:
                        self._publish_binding(previous)
                    for name, value in carried.items():
                        self._local[name] = self._local.get(name, 0.0) + value
                raise

    def reset(self) -> None:
        """Zero every counter and gauge; clear the admitted-series cache."""
        with self._write_lock:
            self._known_series.clear()
            self._binding_generation += 1
        if self._counters is not None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                self._counters.reset()
            else:
                with allow_on_loop():
                    self._counters.reset()
        else:
            with self._write_lock:
                self._local.clear()
        self.resource_memory_utilization = 0.0
        self.resource_cpu_utilization = 0.0
        self.cookie_writes_refused = 0.0

    async def as_prometheus(self, *, caller_detail: bool = True) -> str:
        """Render the exposition; ``caller_detail`` gates the per-caller families."""
        gauges = {family.field: float(getattr(self, family.field)) for family in FAMILIES if family.store}
        return render_exposition(await self.snapshot(), gauges, caller_detail=caller_detail)


metrics = MetricsStore()


def _reset() -> None:
    """Empty the process-local metrics store (registry route, conftest)."""
    metrics.reset()


def _has() -> bool:
    """Whether this process holds counter state right now: local totals or
    increments not yet flushed."""
    store = metrics.counters
    return bool(metrics._local) or (store is not None and store.has_pending())


process_state.register(__name__, _reset, _has)


def get_metrics() -> MetricsStore:
    """Return the metrics singleton; callers observe the current store even
    if a test or harness swaps the singleton."""
    return metrics


def unbind_metric_counters() -> None:
    """Detach the bound counters under the write lock, then close them.

    The check, detach and close are one critical section, so a concurrent
    rebind is serialized behind it; a raise still leaves the binding detached.
    """
    with metrics._write_lock:
        counters = metrics._counters
        if counters is None:
            return
        metrics._publish_binding(None)
        counters.close()
