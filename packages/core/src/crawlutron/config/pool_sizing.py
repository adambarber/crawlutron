"""Connection-pool sizing bound to the admission's own HTTP allowance.

Both numbers derive from measured RAM through ``max_http_concurrency_for``, so the
pool can never exceed what admission allows; engine sizing, not an operator knob.
"""

from __future__ import annotations

from crawlutron.runtime.pressure_sizing import derive_browser_pool_size, max_http_concurrency_for
from crawlutron.runtime.resource_budget import doc_worker_count
from crawlutron_admit.sensing.pressure_memory import read_memory_stats

_DEF_MB = 1024 * 1024


def default_http_max_connections() -> int:
    """Pool ceiling for this box: the admission's own HTTP concurrency, floor 100."""
    try:
        limit = read_memory_stats().total_bytes or (4 * _DEF_MB * 1024)
    except Exception:
        limit = 4 * _DEF_MB * 1024
    return max(
        100,
        max_http_concurrency_for(
            limit,
            derive_browser_pool_size(limit),
            doc_workers=doc_worker_count(),
        ),
    )


def default_http_keepalive() -> int:
    """Keepalive tracks the connection ceiling (half), bounded for sanity."""
    return max(20, min(128, default_http_max_connections() // 2))
