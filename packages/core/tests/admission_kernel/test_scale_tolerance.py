"""Scale tolerance eps: near-1.0 scale counts as full-scale for growth."""

from __future__ import annotations

from crawlutron_admit import Ratio
from tests._support._doors import _GENERAL_ONE, _finish, _live
from tests._support._gate_factory import GateSpec, build_gate


def test_eps_field_defaults_to_0001() -> None:
    assert GateSpec().pacing().eps.value == 0.001


async def _ramp_after_scaled_grants(scale: float) -> int:
    gate, _ = build_gate(
        GateSpec(
            ramp_floor=1,
            ramp_max=100,
            initial_ramp=9,
            ramp_multiplier=5.0,
            ramp_growth_window=2,
            memory_usage=0.2,
            cpu_usage=0.2,
            loop_lag_fn=lambda: Ratio(scale),
        )
    )
    for _ in range(2):
        cm, _granted = await _live(gate, _GENERAL_ONE)
        await _finish(cm)
    return gate.ramp().value


async def test_scale_near_one_still_counts_as_full_scale() -> None:
    """scale 0.9995 >= 1.0 - eps(0.001) = 0.999 → growth fires despite decay."""
    # Old code: scale 0.9995 < 1.0 → streak resets → decay only → ramp = 7
    # New code: scale 0.9995 >= 0.999 → growth fires → ramp >= 39
    assert await _ramp_after_scaled_grants(0.9995) >= 10


async def test_scale_below_eps_threshold_resets_streak() -> None:
    """scale 0.998 < 1.0 - eps = 0.999 → streak resets, no growth (decay only)."""
    # Both old and new code: scale below threshold → no growth → ramp decays
    assert await _ramp_after_scaled_grants(0.998) < 9
