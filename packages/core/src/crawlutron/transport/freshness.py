"""One freshness voice for both caches: a TTL-to-expiry rule and a boundary.

ContentCache and HttpCache decided expiry in two places; both now route through this single rule.

wall-consumer: reads time.time() for TTL expiry
"""

from __future__ import annotations

import math
import time


def expiry_for(now: float, ttl: float) -> float | None:
    """Expiry for ``ttl`` at ``now``; ``None`` means OFF (``ttl <= 0``), by the
    OFF convention: a 0 can never silently mean 'forever'."""
    return None if ttl <= 0 else now + ttl


def stores_for_ttl(ttl: float) -> bool:
    """Whether a TTL admits the entry at all under the OFF convention.

    A non-finite TTL is refused like a non-positive one: ``inf`` persists an
    expiry no read can expire and ``nan`` compares false against everything."""
    return math.isfinite(ttl) and ttl > 0


def is_expired(now: float, expires: float | None) -> bool:
    """Whether an entry expiring at ``expires`` is stale at ``now``.

    ``None`` never expires and the boundary is inclusive; ``not (expires > now)``
    reads an unordered NaN as stale instead of immortal.
    """
    return expires is not None and not (expires > now)


def default_clock() -> float:
    """The wall clock behind every TTL decision; injectable for tests."""
    return time.time()
