"""Ramp growth must advance by at least 1 when growth is due."""

from __future__ import annotations

from crawlutron_admit import AdmissionGate
from tests._support._doors import _GENERAL_ONE, _finish, _live
from tests._support._gate_factory import GateSpec, build_gate


def _growth_gate(*, ramp_max: int) -> AdmissionGate:
    gate, _ = build_gate(
        GateSpec(
            ramp_floor=1,
            ramp_max=ramp_max,
            initial_ramp=9,
            ramp_multiplier=1.10,
            ramp_growth_window=3,
            memory_usage=0.2,
            cpu_usage=0.2,
            loop_lag=1.0,
        )
    )
    return gate


async def _ramp_after_full_grants(gate: AdmissionGate, *, rounds: int = 3) -> int:
    for _ in range(rounds):
        cm, _granted = await _live(gate, _GENERAL_ONE)
        await _finish(cm)
    return gate.ramp().value


async def test_ramp_grows_by_at_least_one_when_growth_due() -> None:
    """ramp 9, multiplier 1.10, window 3: after 3 full-scale grants ramp >= 10."""
    assert await _ramp_after_full_grants(_growth_gate(ramp_max=100)) >= 10


async def test_ramp_never_grows_past_ramp_max() -> None:
    """Growth guarantee is bounded by ramp_max; ramp at max stays at max."""
    assert await _ramp_after_full_grants(_growth_gate(ramp_max=9)) == 9
