"""Shared arrange helpers and door symbols for kernel acceptance tests.

Lets a test acquire a live grant and exit it deliberately; re-exports the
admission door symbols so sibling test files share one import preamble.
"""

from __future__ import annotations

import dataclasses

from crawlutron_admit import (
    AdmissionRefused,
    Allocation,
    Count,
    Duration,
    Granted,
    IdleReason,
    LaneId,
    StallGuard,
    Want,
    WrongGateError,
)

_GENERAL_ONE = Want.of(general=Count(1), heavy=Count(0))

__all__ = [
    "AdmissionRefused",
    "Allocation",
    "Count",
    "Duration",
    "Granted",
    "IdleReason",
    "LaneId",
    "StallGuard",
    "Want",
    "WrongGateError",
    "_GENERAL_ONE",
    "_auto",
    "_ceiling_one_gate",
    "_finish",
    "_followup_grants",
    "_hold_one",
    "_live",
    "granted_scale",
    "seam_admission",
    "seam_policy",
]


async def _live(gate, want: Want):
    """Enter the gate and return ``(cm, granted)`` with the lease still live."""
    cm = gate.admit(want)
    granted = await cm.__aenter__()
    return cm, granted


async def _finish(cm) -> None:
    """Exit the context manager, releasing the lease cleanly."""
    await cm.__aexit__(None, None, None)


async def _auto(gate, want: Want) -> Allocation:
    """Grant and auto-release on body exit: reads the allocation only."""
    async with gate.admit(want) as granted:
        return granted.allocation


async def _hold_one(gate):
    """A live single-GENERAL grant and its still-open context manager."""
    return await _live(gate, _GENERAL_ONE)


async def _followup_grants(gate, want: Want) -> int:
    """A fresh admit after a release still grants exactly one GENERAL unit."""
    cm = gate.admit(want)
    g = await cm.__aenter__()
    got = g.allocation.for_lane(LaneId.GENERAL).value
    g.lease.release(work_completed=True)
    await cm.__aexit__(None, None, None)
    return got


def seam_policy():
    """The seam's conservative policy for a 3 GiB box."""
    from crawlutron.runtime.pressure_sizing import TaskRamBudget, build_admission_policy

    return build_admission_policy(
        3 * 1024 * 1024 * 1024, pool_size=2, max_concurrent_pages=3, budget=TaskRamBudget()
    )


def seam_admission(gate):
    """The seam's admission gate over ``gate`` with its conservative policy."""
    from crawlutron.runtime.pressure_sizing import TaskRamBudget, build_admission_gate

    return build_admission_gate(gate, seam_policy(), TaskRamBudget())


async def granted_scale(gate) -> float:
    """Admit one general unit through the seam and report the scale it granted at."""
    admission = seam_admission(gate)
    async with admission.admit(_GENERAL_ONE) as granted:
        return granted.scale.value


def _ceiling_one_gate():
    """A gate with GENERAL ceiling 1 plus the single-GENERAL want that fills it."""
    from tests._support._gate_factory import GateSpec, build_gate

    gate, _ = build_gate(dataclasses.replace(GateSpec(), general_ceiling=1))
    return gate, _GENERAL_ONE
