"""Resource-derived pool and concurrency widths: one home, one rule (#1649).

Every width is a function of measured RAM and the CPU allowance, clamped into a
named floor and ceiling, so a container and a large host both behave sanely.
"""

from __future__ import annotations

import logging
import os

from crawlutron.config.env import get_env_float, get_env_int, get_env_text, in_range
from crawlutron.runtime import process_state
from crawlutron_admit.sensing.pressure_memory import read_memory_stats
from crawlutron_admit.sensing.pressure_probes import read_cpu_quota

__all__ = [
    "BROWSER_RSS_BYTES",
    "BROWSER_POOL_FLOOR",
    "BROWSER_RAM_FRACTION",
    "MAX_BROWSER_RENDERS_PER_CPU",
    "CONCURRENT_CRAWL_FLOOR",
    "MAX_HTTP_CONCURRENCY",
    "MAX_OPERATOR_CONCURRENCY",
    "available_cpus",
    "derived_browser_pool_ceiling",
    "derived_webhook_concurrency",
    "document_extraction_concurrency",
    "dns_worker_count",
    "doc_worker_count",
    "store_worker_count",
    "webhook_crawl_width",
    "worker_count",
]

#: One renderer's RSS is a bandwidth, not a free parameter: below the floor is a
#: units mistake (700 meaning MB reads as 700 bytes), above it is no renderer.
_BROWSER_RSS_FLOOR_BYTES = 64 * 1024 * 1024
_BROWSER_RSS_CEILING_BYTES = 4 * 1024 * 1024 * 1024


def _bounded_browser_rss(value: int) -> int | None:
    """Refuse below the floor; clamp above the cap and name the clamp.

    Falling back to the default for an over-cap value would be a silent downgrade:
    700 MiB derives five renderers where the cap derives one.
    """
    if value < _BROWSER_RSS_FLOOR_BYTES:
        return None
    if value > _BROWSER_RSS_CEILING_BYTES:
        logging.getLogger(__name__).warning(
            "browser_ram_budget_clamped",
            extra={"env_value": value, "clamped": _BROWSER_RSS_CEILING_BYTES},
        )
        return _BROWSER_RSS_CEILING_BYTES
    return value


#: One renderer's RSS: the pool's RAM weight (admission uses its own task weight).
#: Below the floor it is refused by name; above the cap it clamps down to it.
BROWSER_RSS_BYTES = get_env_int(
    "CRAWLUTRON_BROWSER_RAM_BYTES",
    700 * 1024 * 1024,
    lo=_BROWSER_RSS_FLOOR_BYTES,
    hi=_BROWSER_RSS_CEILING_BYTES,
    validate=_bounded_browser_rss,
    validate_event="browser_ram_budget_out_of_range",
)
#: The share of the container limit the browser fleet may budget.
BROWSER_RAM_FRACTION = get_env_float("CRAWLUTRON_BROWSER_RAM_FRACTION", 0.5, lo=0.0, hi=1.0)
#: A browser fleet floor: one renderer is always affordable, never zero.
BROWSER_POOL_FLOOR = 1
#: Renderers a core can usefully drive (each render is mostly single-threaded).
MAX_BROWSER_RENDERS_PER_CPU = 2
#: CPU-derived crawl ceilings share one floor: a single crawl always drains.
CONCURRENT_CRAWL_FLOOR = 1
#: The in-flight HTTP connection ceiling; the operator ceiling tracks it.
MAX_HTTP_CONCURRENCY = get_env_int("CRAWLUTRON_MAX_HTTP_CONCURRENCY", 512, lo=1)
#: Operator ceiling for the concurrency primitives: the same cap, so they cannot drift.
MAX_OPERATOR_CONCURRENCY = MAX_HTTP_CONCURRENCY
#: Document extraction is CPU-bound parsing: two jobs per core, within [2, 8].
_DOC_CONCURRENCY_FLOOR = 2
_DOC_CONCURRENCY_CEILING = 8
#: DNS resolves are I/O-bound: four per core, within [4, 32] worker threads.
_DNS_WORKER_FLOOR = 4
_DNS_WORKER_CEILING = 32
#: SQLite offload threads: the store lock serializes anyway, within [2, 8].
_STORE_WORKER_FLOOR = 2
_STORE_WORKER_CEILING = 8
#: Default persistent extractor count; a per-process knob with a documented floor.
_DEFAULT_DOC_WORKERS = 2


#: Sensed once per process; see ``available_cpus``.
_CPU_ALLOWANCE: list[float] = []


def available_cpus() -> float:
    """The CPU allowance this process really has: cgroup quota, else host cores.

    Sensed once per process: the sibling pools size themselves a single time, and a
    sysfs read per admission is loop I/O for a value only a container resize changes.
    """
    if _CPU_ALLOWANCE:
        return _CPU_ALLOWANCE[0]
    quota = read_cpu_quota()
    allowance = float(quota) if quota is not None and quota > 0 else float(os.cpu_count() or 1)
    _CPU_ALLOWANCE.append(allowance)
    return allowance


def _cpus(cpus: float | None) -> float:
    return available_cpus() if cpus is None else cpus


def derived_browser_pool_ceiling(limit_bytes: int | None = None, *, cpus: float | None = None) -> int:
    """Fleet browser ceiling from measured RAM and CPU, floored at one render.

    RAM says how many renderers fit the budget; CPU says how many the host can
    drive. Neither alone is honest: 64 GiB on two cores is not 46 renderers.
    """
    limit = limit_bytes if limit_bytes is not None else read_memory_stats().total_bytes
    if not limit or limit <= 0:
        return BROWSER_POOL_FLOOR
    affordable = int(limit * BROWSER_RAM_FRACTION) // BROWSER_RSS_BYTES
    drivable = int(_cpus(cpus) * MAX_BROWSER_RENDERS_PER_CPU)
    return max(BROWSER_POOL_FLOOR, min(affordable, drivable))


def document_extraction_concurrency(*, cpus: float | None = None) -> int:
    """Off-loop document extractions at once: two per core within [2, 8]."""
    allowance = int(_cpus(cpus) * 2)
    return max(_DOC_CONCURRENCY_FLOOR, min(_DOC_CONCURRENCY_CEILING, allowance))


def dns_worker_count(*, cpus: float | None = None) -> int:
    """Blocking DNS resolver threads: four per core within [4, 32]."""
    allowance = int(_cpus(cpus) * 4)
    return max(_DNS_WORKER_FLOOR, min(_DNS_WORKER_CEILING, allowance))


def store_worker_count(*, cpus: float | None = None) -> int:
    """SQLite store offload threads: one per core within [2, 8]."""
    allowance = int(_cpus(cpus))
    return max(_STORE_WORKER_FLOOR, min(_STORE_WORKER_CEILING, allowance))


def worker_count() -> int:
    """How many uvicorn worker processes this deployment runs -- the single home for
    the value (a pool sized from a cgroup limit must know how many processes spend it).
    Reads through the never-raise env chokepoint, so a bad value falls back to one worker.
    """
    return get_env_int("CRAWLUTRON_WORKERS", 1, lo=1)


def doc_worker_count() -> int:
    """Persistent document-extractor worker count *for this process* -- the single home,
    so the spawned pool and the RAM reservation can't drift. The knob is per
    process (a fleet total is configured x worker_count(), exactly).
    """
    try:
        return get_env_int("CRAWLUTRON_EXTRACTION_DOC_WORKERS", _DEFAULT_DOC_WORKERS, lo=1)
    except ValueError:
        return _DEFAULT_DOC_WORKERS


def derived_webhook_concurrency(global_concurrency: int, *, cpus: float | None = None) -> int:
    """Background webhook-crawl width: the budget bounded by CPU, floored at one.

    Each accepted 202 parses a page off the loop, so the crawl count is bounded
    by cores rather than by the (much larger) in-flight request budget.
    """
    budget = max(CONCURRENT_CRAWL_FLOOR, int(global_concurrency))
    drivable = max(CONCURRENT_CRAWL_FLOOR, int(_cpus(cpus)))
    return min(budget, drivable)


#: ``(raw knob, held budget) -> width``: the derivation's memo, keyed on every input it
#: reads -- the knob text, the held budget, and the process-constant CPU allowance.
_WIDTH_MEMO: dict[tuple[str | None, int], int] = {}


def _reset_derived_widths() -> None:
    """Drop the sensed allowance and the memoized crawl widths (the reset family)."""
    _CPU_ALLOWANCE.clear()
    _WIDTH_MEMO.clear()


def _has_derived_widths() -> bool:
    """Whether this process holds a sensed allowance or a memoized width."""
    return bool(_CPU_ALLOWANCE or _WIDTH_MEMO)


process_state.register(__name__, _reset_derived_widths, _has_derived_widths)


def webhook_crawl_width(global_concurrency: int) -> int:
    """Background crawl width: the explicit knob, else the budget bounded by CPU.

    The caller resolves which settings object holds the budget. Memoized on the knob
    text and the budget so an admission does no sensing I/O and warns once per value.
    """
    raw = get_env_text("CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY")
    key = (raw, global_concurrency)
    cached = _WIDTH_MEMO.get(key)
    if cached is not None:
        return cached
    explicit = get_env_int(
        "CRAWLUTRON_MAX_WEBHOOK_CONCURRENCY",
        0,
        lo=0,
        hi=MAX_OPERATOR_CONCURRENCY,
        validate=in_range(0, MAX_OPERATOR_CONCURRENCY),
        validate_event="operator_webhook_concurrency_out_of_range",
    )
    width = explicit or derived_webhook_concurrency(global_concurrency)
    _WIDTH_MEMO[key] = width
    return width
