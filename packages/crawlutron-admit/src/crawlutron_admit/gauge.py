"""The sensor Protocol the gate consumes, with the fail-closed doctrine (7).

A gauge is healthy / unhealthy / cold / stale; raising gauges are hard-saturated
and nothing propagates to the admit caller.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from crawlutron_admit.values import Ratio

__all__ = ["ResourceGauge"]


@runtime_checkable
class ResourceGauge(Protocol):
    """A sensor whose usage gates a resource; it is read OUTSIDE the gate lock.

    Implementations MUST be thread-safe: ``is_warm``, ``last_sample_age`` and
    ``read_usage`` run concurrently with admits, never under the gate's lock.
    """

    def is_warm(self) -> bool:
        """Whether this resource has a trustworthy, current sample."""
        ...

    def read_usage(self) -> Ratio:
        """The current measured usage as a fraction; raises when unhealthy."""
        ...

    def last_sample_age(self, clock_now: float) -> float:
        """Seconds since the last sample, on the kernel's injected clock."""
        ...
