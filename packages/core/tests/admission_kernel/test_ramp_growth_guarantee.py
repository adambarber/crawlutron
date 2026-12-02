"""Ramp growth must advance by at least 1 when growth is due."""

from __future__ import annotations

from crawlutron_admit import Count, Want
from tests._support._doors import _finish, _live
from tests._support._gate_factory import GateSpec, build_gate

_GENERAL = Want.of(general=Count(1), heavy=Count(0))


async def test_ramp_grows_by_at_least_one_when_growth_due() -> None:
    """ramp 9, multiplier 1.10, window 3: after 3 full-scale grants ramp >= 10."""
    gate, _ = build_gate(
        GateSpec(
            ramp_floor=1,
            ramp_max=100,
            initial_ramp=9,
            ramp_multiplier=1.10,
            ramp_growth_window=3,
            memory_usage=0.2,
            cpu_usage=0.2,
            loop_lag=1.0,
        )
    )
    for _ in range(3):
        cm, granted = await _live(gate, _GENERAL)
        await _finish(cm)
    assert gate.ramp().value >= 10


async def test_ramp_never_grows_past_ramp_max() -> None:
    """Growth guarantee is bounded by ramp_max; ramp at max stays at max."""
    gate, _ = build_gate(
        GateSpec(
            ramp_floor=1,
            ramp_max=9,
            initial_ramp=9,
            ramp_multiplier=1.10,
            ramp_growth_window=3,
            memory_usage=0.2,
            cpu_usage=0.2,
            loop_lag=1.0,
        )
    )
    for _ in range(3):
        cm, granted = await _live(gate, _GENERAL)
        await _finish(cm)
    assert gate.ramp().value == 9
