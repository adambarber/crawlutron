"""One process gate: the governor is built on it and its lag probe is opt-in.

A governor built on a fresh ``ResourceGate`` never sees the sampled lag, so a
working sensor feeds a throttle no admission decision consults.
"""

from __future__ import annotations

import asyncio

from crawlutron_admit import Count, Want
from tests._clocks import lagged_gate

_LAGGING_OVERSHOOT = 0.40
_TICKS_TO_SATURATE = 8


async def test_a_lagged_process_gate_throttles_admission(monkeypatch):
    """The governor admits through the process gate, so its sampled lag sets the scale.

    Mutant: ``resource_governor`` building a fresh ``ResourceGate()`` reads no
    scripted lag and grants the same unit at full scale.
    """
    from crawlutron.orchestration import resource_governor as rg

    gate = lagged_gate(lag=_LAGGING_OVERSHOOT)
    monkeypatch.setattr(rg, "resource_gate", lambda: gate)
    gate.start_lag_probe()
    try:
        for _ in range(_TICKS_TO_SATURATE):
            await asyncio.sleep(0)
        async with rg.resource_governor().admit(Want.of(general=Count(1), heavy=Count(0))) as granted:
            assert granted.scale.value == 0.0
    finally:
        gate.close()


async def test_a_process_state_reset_stops_the_sampler_it_drops():
    """The reset closes the gate before dropping it, so no probe task is orphaned.

    Mutant: ``_reset`` dropping the reference without ``close()`` leaves the old
    gate's sampler live, so this row reads active straight after the reset.
    """
    from crawlutron.orchestration.resource_governor import resource_gate
    from crawlutron.runtime import process_state

    gate = resource_gate()
    gate.start_lag_probe()
    assert gate.lag_probe_active() is True
    process_state.reset_all_process_state()
    await asyncio.sleep(0)
    assert gate.lag_probe_active() is False
    assert resource_gate() is not gate


async def test_the_process_gate_is_built_with_the_probe_enabled():
    """The process gate carries the sampler, off until the lifespan starts it.

    Mutant: composing the process gate without ``lag_probe_enabled=True`` makes
    ``start_lag_probe`` a no-op, so the sampler is never live in production.
    """
    from crawlutron.orchestration.resource_governor import resource_gate

    # The suite's per-test process-state reset builds this gate fresh, so closing
    # it here cannot leak into the next test.
    gate = resource_gate()
    assert gate.lag_probe_active() is False
    gate.start_lag_probe()
    try:
        assert gate.lag_probe_active() is True
    finally:
        gate.close()
