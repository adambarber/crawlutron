"""Saturated admission never silently returns (0,0): the floor law.

A saturated box must grant a floor (>= 1) or refuse OVERSIZE inside the admit,
never yield a silent zero that makes the recursive loop spin.
"""

from __future__ import annotations

import pytest

from crawlutron.runtime.pressure_sizing import (
    TaskRamBudget,
    build_admission_gate,
    build_admission_policy,
)
from crawlutron_admit import Count, IdleReason, Want
from crawlutron_admit.errors import AdmissionRefused
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from tests._support._gate_factory import GateSpec, build_gate


def _saturated_policy():
    return build_admission_policy(
        3 * 1024 * 1024 * 1024,
        pool_size=2,
        max_concurrent_pages=3,
        budget=TaskRamBudget(),
    )


async def test_saturated_batch_grants_a_floor_or_refuses_oversize_never_stale():
    """A saturated want yields a floor or an OVERSIZE refusal, never (0,0).

    Both are progress; a STALE refusal means the gauge is stale, not the box,
    so it must never be conflated with the progress-or-terminal outcomes."""
    gate = ResourceGate(memory_ratio=lambda: 0.99, cpu_ratio=lambda: 0.99)
    gate.memory.target = 0.85
    gate.memory.hard = 0.90
    gate.cpu.target = 0.90
    gate.cpu.hard = 0.95
    admission = build_admission_gate(gate, _saturated_policy(), TaskRamBudget())
    want = Want.of(general=Count(2), heavy=Count(0))
    granted_total: int | None = None
    refusal: AdmissionRefused | None = None
    try:
        async with admission.admit(want) as granted:
            granted_total = granted.allocation.total.value
    except AdmissionRefused as refused:
        refusal = refused
    if refusal is not None:
        # Mutant: returning STALE where OVERSIZE is decided must RED this row.
        assert refusal.reason is IdleReason.OVERSIZE, (
            f"saturated admission refused for the wrong reason: {refusal.reason}"
        )
    else:
        assert granted_total is not None and granted_total >= 1, (
            "saturated admission granted 0 -- the (0,0)-spin must be dead"
        )


async def test_an_unholdable_want_refuses_oversize_not_stale():
    """A want no lane can ever hold is OVERSIZE; STALE is the other terminal.

    The zero-ceiling lane makes intrinsic capacity zero, so the refusal is the
    box-shape terminal, not a gauge-staleness park that happened to give up."""
    gate, _handles = build_gate(GateSpec(general_ceiling=0))
    with pytest.raises(AdmissionRefused) as refused:
        async with gate.admit(Want.of(general=Count(1), heavy=Count(0))):
            pytest.fail("a want no lane can hold must refuse, not grant")
    assert refused.value.reason is IdleReason.OVERSIZE
