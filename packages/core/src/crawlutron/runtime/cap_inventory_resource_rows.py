"""Resource-derived widths and operator-configurable caps, floor and ceiling named."""

from __future__ import annotations

from typing import Final

from crawlutron.runtime.cap_inventory_model import CONFIGURED, DERIVED, CapRow

RESOURCE_CAPS: Final[tuple[CapRow, ...]] = (
    CapRow(
        "packages/core/src/crawlutron/runtime/pressure_sizing.py",
        "_DEFAULT_EXECUTOR_FLOOR",
        DERIVED,
        "floor of the shared to_thread pool so a small box still offloads I/O",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/pressure_sizing.py",
        "_DEFAULT_EXECUTOR_CAP",
        DERIVED,
        "ceiling of the shared to_thread pool, matching CPython's own bound",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "BROWSER_POOL_FLOOR",
        DERIVED,
        "one renderer is always affordable; the floor is never zero",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "MAX_BROWSER_RENDERS_PER_CPU",
        DERIVED,
        "two renders per core: each render is mostly single-threaded",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "CONCURRENT_CRAWL_FLOOR",
        DERIVED,
        "background crawls drain one at a time even on half a core",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_DEFAULT_DOC_WORKERS",
        CONFIGURED,
        "default persistent extractor count for the 3 GiB reference box",
        knob="CRAWLUTRON_EXTRACTION_DOC_WORKERS",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_DOC_CONCURRENCY_FLOOR",
        DERIVED,
        "two concurrent document parses keep a single-core box usable",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_DOC_CONCURRENCY_CEILING",
        DERIVED,
        "eight concurrent parses: parsing is CPU-bound, more threads only thrash",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_DNS_WORKER_FLOOR",
        DERIVED,
        "four resolver threads keep a constrained container resolving",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_DNS_WORKER_CEILING",
        DERIVED,
        "thirty-two resolver threads bound uncancellable getaddrinfo threads",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_STORE_WORKER_FLOOR",
        DERIVED,
        "two store threads let a single-core box read and write concurrently",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_STORE_WORKER_CEILING",
        DERIVED,
        "the store lock serializes writes, so more than eight threads only queue",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_BROWSER_RSS_FLOOR_BYTES",
        DERIVED,
        "units-mistake floor for the browser RAM claim; below it the value is refused by name",
    ),
    CapRow(
        "packages/core/src/crawlutron/runtime/resource_budget.py",
        "_BROWSER_RSS_CEILING_BYTES",
        DERIVED,
        "the browser RAM claim clamps here, so a huge value cannot derive an absurd pool",
    ),
    CapRow(
        "packages/core/src/crawlutron/transport/content_cache_key.py",
        "_MIN_PER_PAGE_BYTES",
        DERIVED,
        "the in-flight page-body budget divided by workers never shrinks below this",
    ),
)
