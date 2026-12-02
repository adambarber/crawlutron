"""Saturation is transient, never terminal: the floor survives pressure.

A hard-saturated gauge zeroes the scaled capacity, so the kernel grants the floor's
one unit (or parks) instead of raising the terminal OVERSIZE.
"""

from __future__ import annotations

import pytest

from tests._support._doors import AdmissionRefused, Count, IdleReason, LaneId, Want
from tests._support._gate_factory import GateSpec, build_gate

_SATURATED = GateSpec(memory_usage=0.95, cpu_usage=0.95)


async def test_hard_saturated_box_grants_the_floor() -> None:
    """At 95% memory and CPU (past the 0.9 hard line) a GENERAL want still grants one."""
    gate, _ = build_gate(_SATURATED)
    async with gate.admit(Want.of(general=Count(1), heavy=Count(0))) as granted:
        # Mutant: letting the scaled capacity (0) cancel the floor raises OVERSIZE.
        assert granted.allocation.for_lane(LaneId.GENERAL).value == 1
        assert granted.scale.value == 0.0


async def test_oversize_stays_terminal_only_for_a_want_that_cannot_fit() -> None:
    """Pressure never terminalizes a fittable want; an unfittable one stays OVERSIZE."""
    fittable, _ = build_gate(_SATURATED)
    async with fittable.admit(Want.of(general=Count(1), heavy=Count(0))) as granted:
        assert granted.allocation.total.value == 1

    unfittable, _ = build_gate(
        GateSpec(memory_usage=0.95, cpu_usage=0.95, heavy_cost_mib=700, memory_budget_mib=600)
    )
    with pytest.raises(AdmissionRefused) as exc:
        async with unfittable.admit(Want.of(general=Count(0), heavy=Count(1))):
            pass
    # Mutant: reading pressure as impossibility reddens the first half; dropping the
    # intrinsic fit test reddens this half (a lie about what the box can hold).
    assert exc.value.reason is IdleReason.OVERSIZE
