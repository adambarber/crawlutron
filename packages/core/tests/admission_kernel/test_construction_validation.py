"""Construction is admission: illegal pacing policies refuse at build."""

from __future__ import annotations

import dataclasses

import pytest

from crawlutron_admit import (
    AdmissionGate,
    Bytes,
    Cost,
    Count,
    Duration,
    FloorDivisor,
    Instant,
    LaneId,
    LaneSpec,
    Limits,
    MinAll,
    Multiplier,
    PacingPolicy,
    Ratio,
    ResourceId,
    Sensing,
    SensorBinding,
)


class _Clock:
    def now(self) -> Instant:
        return Instant.of(0.0)


class _Signal:
    async def wait(self, timeout=None):
        return False

    def set(self) -> None:
        pass

    def clear(self) -> None:
        pass


def _base_policy() -> PacingPolicy:
    return PacingPolicy(
        ramp_floor=Count(4),
        ramp_max=Count(64),
        ramp_multiplier=Multiplier(1.10),
        floor_fraction=FloorDivisor(4),
        cold_probe=Count(1),
        stale_bound=Duration(1.0),
    )


def _lanes(memory_budget_mib: int) -> dict[LaneId, LaneSpec]:
    mib = 1024 * 1024
    return {
        LaneId.GENERAL: LaneSpec(
            ceiling=Count(4),
            cost=Cost(Bytes(int(memory_budget_mib * mib))),
            scale_source=MinAll(),
        ),
        LaneId.HEAVY: LaneSpec(
            ceiling=Count(0),
            cost=Cost(Bytes(0)),
            scale_source=MinAll(),
        ),
    }


def _sensing() -> Sensing:
    gauge = SensorBinding(Limits(target=Ratio(0.6), hard=Ratio(0.9)), object())
    return Sensing({ResourceId.MEMORY: gauge, ResourceId.CPU: gauge})


def test_ramp_floor_exceeds_ramp_max_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="ramp_floor"):
        dataclasses.replace(_base_policy(), ramp_floor=Count(100), ramp_max=Count(64))


def test_ramp_max_exceeds_ramp_floor_is_legal() -> None:
    dataclasses.replace(_base_policy(), ramp_floor=Count(4), ramp_max=Count(64))


def test_stale_bound_zero_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="stale_bound"):
        dataclasses.replace(_base_policy(), stale_bound=Duration(0.0))


def test_stale_bound_positive_is_legal() -> None:
    dataclasses.replace(_base_policy(), stale_bound=Duration(1.0))


def test_reserved_exceeds_memory_budget_is_refused_at_construction() -> None:
    lanes = _lanes(memory_budget_mib=48)
    with pytest.raises(ValueError, match="reserved"):
        AdmissionGate(
            pacing=_base_policy(),
            lanes=lanes,
            sensing=_sensing(),
            clock=_Clock(),
            signal=_Signal(),
            reserved=Bytes(64 * 1024 * 1024),
        )


def test_reserved_equal_to_budget_is_legal() -> None:
    lanes = _lanes(memory_budget_mib=48)
    AdmissionGate(
        pacing=_base_policy(),
        lanes=lanes,
        sensing=_sensing(),
        clock=_Clock(),
        signal=_Signal(),
        reserved=Bytes(48 * 1024 * 1024),
    )
