"""Connection-pool sizing bound to the admission's own HTTP allowance.

Both numbers derive from measured RAM through the same derivation admission uses, so
the pool is never smaller than admission's allowance; engine sizing, not a knob.
"""

from __future__ import annotations

from crawlutron.runtime.pressure_sizing import derived_global_concurrency
from crawlutron_admit.sensing.pressure_memory import read_memory_stats

#: The fallback when memory can't be sensed: a small box, so the floor binds.
_FALLBACK_LIMIT_BYTES = 4 * 1024 * 1024 * 1024


def default_http_max_connections() -> int:
    """Pool ceiling for this box: the admission's own HTTP concurrency, floor 100."""
    try:
        limit = read_memory_stats().total_bytes or _FALLBACK_LIMIT_BYTES
    except Exception:
        limit = _FALLBACK_LIMIT_BYTES
    return max(100, derived_global_concurrency(limit_bytes=limit))


def default_http_keepalive(max_connections: int | None = None) -> int:
    """Keepalive tracks the connection ceiling (half), bounded for sanity.

    Never exceeds ``max_connections``: httpx refuses a keepalive pool larger
    than the connection pool, and a small ceiling must not be overrun.
    """
    pool = default_http_max_connections() if max_connections is None else max_connections
    return min(pool, max(20, min(128, pool // 2)))


def http_pool_limits() -> tuple[int, int]:
    """One box measurement sizes both: ``(max_connections, max_keepalive)``."""
    connections = default_http_max_connections()
    return connections, default_http_keepalive(connections)
