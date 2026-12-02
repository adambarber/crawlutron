"""Scale tolerance eps: near-1.0 scale counts as full-scale for growth."""

from __future__ import annotations

from crawlutron_admit import Count, FloorDivisor, Multiplier, PacingPolicy, Ratio, Want
from tests._support._doors import _finish, _live
from tests._support._gate_factory import GateSpec, build_gate

_GENERAL = Want.of(general=Count(1), heavy=Count(0))


def test_eps_field_defaults_to_0001() -> None:
    policy = PacingPolicy(
        ramp_floor=Count(1),
        ramp_max=Count(64),
        ramp_multiplier=Multiplier(1.10),
        floor_fraction=FloorDivisor(4),
    )
    assert policy.eps.value == 0.001


async def test_scale_near_one_still_counts_as_full_scale() -> None:
    """scale 0.9995 >= 1.0 - eps(0.001) = 0.999 → growth fires despite decay."""
    gate, _ = build_gate(
        GateSpec(
            ramp_floor=1,
            ramp_max=100,
            initial_ramp=9,
            ramp_multiplier=5.0,
            ramp_growth_window=2,
            memory_usage=0.2,
            cpu_usage=0.2,
            loop_lag_fn=lambda: Ratio(0.9995),
        )
    )
    for _ in range(2):
        cm, granted = await _live(gate, _GENERAL)
        await _finish(cm)
    # Old code: scale 0.9995 < 1.0 → streak resets → decay only → ramp = 7
    # New code: scale 0.9995 >= 0.999 → growth fires → ramp >= 39
    assert gate.ramp().value >= 10


async def test_scale_below_eps_threshold_resets_streak() -> None:
    """scale 0.998 < 1.0 - eps = 0.999 → streak resets, no growth (decay only)."""
    gate, _ = build_gate(
        GateSpec(
            ramp_floor=1,
            ramp_max=100,
            initial_ramp=9,
            ramp_multiplier=5.0,
            ramp_growth_window=2,
            memory_usage=0.2,
            cpu_usage=0.2,
            loop_lag_fn=lambda: Ratio(0.998),
        )
    )
    for _ in range(2):
        cm, granted = await _live(gate, _GENERAL)
        await _finish(cm)
    # Both old and new code: scale below threshold → no growth → ramp decays
    assert gate.ramp().value < 9
