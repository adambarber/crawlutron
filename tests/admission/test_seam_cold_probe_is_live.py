"""The production seam feeds the kernel its real warmth: cold_probe is live.

A seam gauge hardcoding ``is_warm = True`` makes the documented cold-probe cap and
ramp-growth suppression unreachable, so a CPU-cold host admits a full batch.
"""

from __future__ import annotations

import pytest

from crawlutron.runtime.pressure_sizing import (
    TaskRamBudget,
    build_admission_gate,
    build_admission_policy,
)
from crawlutron_admit import Count, Want
from crawlutron_admit.sensing.pressure_gates import CpuGate, ResourceGate


def _policy():
    """The seam's conservative policy for a 3 GiB box."""
    return build_admission_policy(
        3 * 1024 * 1024 * 1024, pool_size=2, max_concurrent_pages=3, budget=TaskRamBudget()
    )


async def test_seam_cold_grant_debits_one_cold_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CPU gauge with no sample yet makes the seam's first grant a cold probe."""
    gate = ResourceGate(memory_ratio=lambda: 0.10, cpu_ratio=lambda: 0.10)
    monkeypatch.setattr(CpuGate, "is_warm", lambda self: False)
    admission = build_admission_gate(gate, _policy(), TaskRamBudget())
    async with admission.admit(Want.of(general=Count(1), heavy=Count(0))) as granted:
        # Mutant: a seam gauge hardcoding warm leaves this at zero -- the policy's
        # cold_probe ceiling is documented but dead at the production seam.
        assert admission.cold_in_flight().value == 1
        assert granted.allocation.total.value >= 1
    assert admission.cold_in_flight().value == 0
