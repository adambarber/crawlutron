"""A legal pacing policy must admit; ``cold_probe=0`` permanently parks cold admission."""

from __future__ import annotations

import pytest

from crawlutron_admit import AdmissionGate, Count, FloorDivisor, Multiplier, PacingPolicy
from tests._support._doors import _finish, _hold_one
from tests._support._gate_factory import FakeGauge, GateSpec, build_gate


def _policy(*, cold_probe: int) -> PacingPolicy:
    """The minimal legal policy with the cold-probe knob varied."""
    return PacingPolicy(
        ramp_floor=Count(1),
        ramp_max=Count(64),
        ramp_multiplier=Multiplier(1.10),
        floor_fraction=FloorDivisor(4),
        cold_probe=Count(cold_probe),
    )


def test_zero_cold_probe_is_refused_at_construction() -> None:
    """``0 >= 0`` parks every cold decision forever; the refusal is a build error."""
    with pytest.raises(ValueError, match="cold_probe"):
        _policy(cold_probe=0)


def test_a_subclass_cannot_shadow_the_refusal_at_the_gate() -> None:
    """A sibling __post_init__ must not bypass the gate's own admission check."""

    class Shadows(PacingPolicy):
        def __post_init__(self) -> None:
            return None

    shadow = Shadows(
        ramp_floor=Count(1),
        ramp_max=Count(64),
        ramp_multiplier=Multiplier(1.10),
        floor_fraction=FloorDivisor(4),
        cold_probe=Count(0),
    )
    gate, _ = build_gate(GateSpec(cold_probe=1))
    with pytest.raises(ValueError, match="cold_probe"):
        AdmissionGate(
            pacing=shadow,
            lanes=gate._lanes,
            sensing=gate._sensing,
            clock=gate._clock,
            signal=gate._signal,
            loop_lag=gate._loop_lag,
        )


async def test_a_positive_cold_probe_still_admits_a_cold_grant() -> None:
    """The refusal must not catch legal values: one cold probe admits one grant."""
    gate, _ = build_gate(
        GateSpec(
            cold_probe=1,
            mem_gauge=FakeGauge(0.2, warm=False),
            cpu_gauge=FakeGauge(0.2, warm=False),
        )
    )
    cm, granted = await _hold_one(gate)
    assert granted.allocation.total.value >= 1
    assert gate.cold_in_flight().value == 1
    await _finish(cm)
