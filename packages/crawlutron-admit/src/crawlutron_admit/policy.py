"""The gate's configuration objects: pacing policy and per-lane specification.

Validated value objects consumed by :class:`~crawlutron_admit.gate.AdmissionGate`; the seam
produces ceilings/costs, never the kernel's internals.
"""

from __future__ import annotations

from dataclasses import dataclass

from crawlutron_admit.values import (
    Cost,
    Count,
    Duration,
    FloorDivisor,
    Multiplier,
    Ratio,
    ScaleSource,
)

__all__ = ["LaneSpec", "PacingPolicy"]


@dataclass(frozen=True)
class LaneSpec:
    """One lane's ceiling, per-unit cost and scale source.

    ``ceiling`` is the hard concurrency cap; ``cost`` is the per-unit byte price;
    ``scale_source`` tracks resource pressure (MIN_ALL, or RIDE the CPU scale)."""

    ceiling: Count
    cost: Cost
    scale_source: ScaleSource


class _RefusesZeroColdProbe:
    """A build-time refusal: ``0 >= 0`` would park every cold decision forever.

    Kept a private base so the policy module stays a pair of data declarations.
    """

    __slots__ = ()
    cold_probe: Count
    ramp_floor: Count
    ramp_max: Count
    stale_bound: Duration

    def __post_init__(self) -> None:
        if self.cold_probe.value < 1:
            raise ValueError(
                f"cold_probe must be >= 1, got {self.cold_probe.value}: zero permanently parks cold admission"
            )
        if self.ramp_floor.value > self.ramp_max.value:
            raise ValueError(
                "ramp_floor must be <= ramp_max: "
                f"floor={self.ramp_floor.value} max={self.ramp_max.value}. "
                "The ramp would oscillate between a low growth cap and a high decay floor."
            )
        if self.stale_bound.value == 0:
            raise ValueError(
                "stale_bound must be > 0: "
                f"got {self.stale_bound.value}; zero cancels the park wait before its body runs"
            )


@dataclass(frozen=True)
class PacingPolicy(_RefusesZeroColdProbe):
    """The ramp/park posture of an :class:`~crawlutron_admit.gate.AdmissionGate`.

    ``floor_fraction`` is a positive integer denominator (the retype of the legacy
    ``saturated_dispatch_floor`` divisor); ``ramp_floor`` is the decay floor."""

    ramp_floor: Count
    ramp_max: Count
    ramp_multiplier: Multiplier
    floor_fraction: FloorDivisor
    ramp_growth_window: Count = Count(3)
    cold_probe: Count = Count(1)
    stale_bound: Duration = Duration(30.0)
    eps: Ratio = Ratio(0.001)
    initial_ramp: Count | None = None
