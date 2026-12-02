"""A released lease never locks the caller out of the next acquire.

The lease marker clears before the release runs, so a release that raises cannot
strand the caller, and the released gauge is exact.
"""

from __future__ import annotations

import pytest

from tests._support._doors import Count, LaneId, Want, _auto, _live
from tests._support._gate_factory import GateSpec, build_gate

_ONE = Want.of(general=Count(1), heavy=Count(0))


async def test_acquire_release_acquire_succeeds_and_the_gauge_is_exact() -> None:
    """The freed unit is reusable at once and the gauge reads exactly zero."""
    gate, _ = build_gate(GateSpec(general_ceiling=1))
    async with gate.admit(_ONE) as first:
        assert first.allocation.for_lane(LaneId.GENERAL).value == 1
    # The release returned the unit AND its bytes: an exact gauge, not a stale one.
    assert gate._in_flight[LaneId.GENERAL] == 0
    assert gate._in_flight_bytes == 0
    # Mutant: a stale gauge or a leaked lease leaves this admit parked, never granted.
    async with gate.admit(_ONE) as second:
        assert second.allocation.for_lane(LaneId.GENERAL).value == 1


async def test_a_release_that_raises_still_clears_the_lease_marker() -> None:
    """A corrupted release leaves the caller free to acquire, never nested-locked."""
    gate, _ = build_gate()
    cm, _granted = await _live(gate, _ONE)
    # Corruption: the counter already says the unit is gone, so release raises.
    gate._in_flight[LaneId.GENERAL] = 0
    with pytest.raises(RuntimeError, match="release counter mismatch"):
        await cm.__aexit__(None, None, None)
    # Mutant: resetting the marker after the release strands the caller in
    # NestedAdmitError on this very next acquire.
    allocation = await _auto(gate, _ONE)
    assert allocation.for_lane(LaneId.GENERAL).value == 1
