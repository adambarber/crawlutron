"""initial_ramp falls back only when None; Count(0) is truthy (no __bool__)."""

from __future__ import annotations

from tests._support._gate_factory import GateSpec, build_gate


def test_none_initial_ramp_falls_back_to_floor_quarter() -> None:
    """initial_ramp=None must yield max(1, floor//4) = Count(1) with floor=4."""
    gate, _ = build_gate(GateSpec(ramp_floor=4, ramp_max=64, initial_ramp=None, loop_lag=1.0))
    assert gate.ramp().value == 1


def test_zero_initial_ramp_is_used_as_is() -> None:
    """initial_ramp=Count(0) is not None, so it is used verbatim (ramp = 0)."""
    gate, _ = build_gate(GateSpec(ramp_floor=4, ramp_max=64, initial_ramp=0, loop_lag=1.0))
    assert gate.ramp().value == 0


def test_positive_initial_ramp_is_used() -> None:
    """initial_ramp=Count(8) yields ramp = 8."""
    gate, _ = build_gate(GateSpec(ramp_floor=4, ramp_max=64, initial_ramp=8, loop_lag=1.0))
    assert gate.ramp().value == 8
