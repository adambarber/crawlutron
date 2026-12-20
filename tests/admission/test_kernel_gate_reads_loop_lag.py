"""The production seam feeds the kernel the loop-lag probe.

A neutral ``loop_lag`` default leaves the kernel's lag multiplier at 1.0
permanently, so a lagging event loop admits at full scale.
"""

from __future__ import annotations

import asyncio

from tests._clocks import assert_lag_probe_lifecycle, lagged_gate
from tests._support._doors import granted_scale

# Above the probe's 0.30 s hard threshold, so the smoothed lag crosses it
# within a few scripted ticks and the multiplier reaches an exact 0.0.
_LAGGING_OVERSHOOT = 0.40
_TICKS_TO_SATURATE = 8


async def test_the_kernel_gate_carries_the_event_loop_lag_probe():
    """A lagging loop's multiplier must reach the kernel plate, not stop at the gauge.

    Mutant: ``build_admission_gate`` omitting the gate's lag reader leaves the
    multiplier at its neutral default and this grant at full scale.
    """
    gate = lagged_gate(lag=_LAGGING_OVERSHOOT)
    gate.start_lag_probe()
    try:
        for _ in range(_TICKS_TO_SATURATE):
            await asyncio.sleep(0)
        assert gate.lag_ratio() == 0.0
        assert await granted_scale(gate) == 0.0
    finally:
        gate.close()


async def test_an_unsampled_loop_grants_at_full_scale():
    """The same gate with no sampled lag is neutral: the discriminator is two-sided."""
    gate = lagged_gate(lag=_LAGGING_OVERSHOOT)
    assert gate.lag_ratio() == 1.0
    assert await granted_scale(gate) == 1.0


async def test_the_gate_reports_its_lag_probe_lifecycle():
    """The opt-in is observable: off until started, live while sampling, off on close."""
    assert_lag_probe_lifecycle(lagged_gate())
