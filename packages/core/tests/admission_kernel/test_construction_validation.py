"""Construction is admission: illegal pacing policies refuse at build."""

from __future__ import annotations

import dataclasses

import pytest

from crawlutron_admit import (
    AdmissionGate,
    Bytes,
    Count,
    Duration,
    FloorDivisor,
    Instant,
    LaneId,
    LaneSpec,
    Limits,
    Multiplier,
    PacingPolicy,
    Ratio,
    ResourceId,
    Sensing,
    SensorBinding,
)
from tests._support._gate_factory import GateSpec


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
    return GateSpec(
        general_cost_mib=memory_budget_mib, heavy_cost_mib=0, general_ceiling=4, heavy_ceiling=0
    ).lanes()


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


def _gate(lanes: dict[LaneId, LaneSpec], *, reserved_mib: int) -> AdmissionGate:
    return AdmissionGate(
        pacing=_base_policy(),
        lanes=lanes,
        sensing=_sensing(),
        clock=_Clock(),
        signal=_Signal(),
        reserved=Bytes(reserved_mib * 1024 * 1024),
    )


def test_reserved_exceeds_memory_budget_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="reserved"):
        _gate(_lanes(memory_budget_mib=48), reserved_mib=64)


def test_reserved_equal_to_budget_is_legal() -> None:
    _gate(_lanes(memory_budget_mib=48), reserved_mib=48)
