"""The gate's state lock never spans gauge reads, cgroup I/O or callbacks (#1142)."""

from __future__ import annotations

import threading

import pytest

from crawlutron_admit import AdmissionGate, Instant, Ratio
from tests._lock_scope_walks import calls_in_function, calls_inside_self_lock
from tests._support._doors import _finish, _hold_one
from tests._support._gate_factory import FakeGauge, GateHandles, GateSpec, build_gate

_GATE = "packages/crawlutron-admit/src/crawlutron_admit/gate.py"
_DECISIONS = "packages/crawlutron-admit/src/crawlutron_admit/gate_decisions.py"


class _LockProbe:
    """Records whether the gate's state lock was held at each external call."""

    def __init__(self) -> None:
        self._lock: threading.Lock | None = None
        self.calls: list[tuple[str, bool]] = []

    def bind(self, lock: threading.Lock) -> None:
        self._lock = lock

    def record(self, name: str) -> None:
        lock = self._lock
        if lock is None:
            raise RuntimeError("the lock probe is unbound")
        free = lock.acquire(blocking=False)
        self.calls.append((name, not free))
        if free:
            lock.release()

    def names(self) -> set[str]:
        return {name for name, _held in self.calls}

    def under_lock(self) -> list[str]:
        return [name for name, held in self.calls if held]


class _ProbeGauge:
    """A healthy gauge that reports every read to the lock probe."""

    def __init__(self, probe: _LockProbe, usage: float) -> None:
        self._probe = probe
        self._usage = usage

    def is_warm(self) -> bool:
        self._probe.record("gauge.is_warm")
        return True

    def read_usage(self) -> Ratio:
        self._probe.record("gauge.read_usage")
        return Ratio(self._usage)

    def last_sample_age(self, now: float) -> float:
        self._probe.record("gauge.last_sample_age")
        return 0.0


def _record(probe: _LockProbe, name: str, value: Ratio) -> Ratio:
    """Record a callback site and return its value."""
    probe.record(name)
    return value


def _instrument(
    monkeypatch: pytest.MonkeyPatch, gate: AdmissionGate, handles: GateHandles, probe: _LockProbe
) -> None:
    """Bind the probe to the gate's lock and record the clock and signal callbacks."""
    probe.bind(gate._lock)
    read_clock = gate._clock.now

    def recorded_now() -> Instant:
        probe.record("clock.now")
        return read_clock()

    monkeypatch.setattr(gate._clock, "now", recorded_now)
    signal = handles.signal
    assert signal is not None
    set_signal = signal.set

    def recorded_set() -> None:
        probe.record("signal.set")
        set_signal()

    monkeypatch.setattr(signal, "set", recorded_set)


def _assert_off_lock(probe: _LockProbe, expected: set[str]) -> None:
    """Every recorded call ran off the lock, and the probe saw the expected sites."""
    assert probe.names() >= expected, f"probe saw {sorted(probe.names())}, wanted {sorted(expected)}"
    assert probe.under_lock() == [], f"external calls ran under the state lock: {probe.under_lock()}"


async def test_admit_path_reads_sensors_and_lag_off_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deciding a grant must not hold the lock across a gauge read or the lag callback."""
    probe = _LockProbe()
    gate, handles = build_gate(
        GateSpec(
            mem_gauge=_ProbeGauge(probe, 0.2),
            cpu_gauge=_ProbeGauge(probe, 0.2),
            loop_lag_fn=lambda: _record(probe, "loop_lag", Ratio(1.0)),
        )
    )
    _instrument(monkeypatch, gate, handles, probe)
    cm, granted = await _hold_one(gate)
    assert granted.allocation.total.value >= 1
    await _finish(cm)
    _assert_off_lock(
        probe,
        {"clock.now", "gauge.is_warm", "gauge.last_sample_age", "gauge.read_usage", "loop_lag"},
    )


async def test_release_decay_reads_sensors_and_signals_off_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A decayed release re-reads gauges and wakes parkers outside the lock."""
    probe = _LockProbe()
    gate, handles = build_gate(
        GateSpec(
            mem_gauge=_ProbeGauge(probe, 0.75),
            cpu_gauge=_ProbeGauge(probe, 0.2),
            loop_lag_fn=lambda: _record(probe, "loop_lag", Ratio(1.0)),
        )
    )
    _instrument(monkeypatch, gate, handles, probe)
    cm, granted = await _hold_one(gate)
    assert granted.scale.value < 1.0
    await _finish(cm)
    _assert_off_lock(
        probe,
        {
            "clock.now",
            "gauge.is_warm",
            "gauge.last_sample_age",
            "gauge.read_usage",
            "loop_lag",
            "signal.set",
        },
    )


async def test_release_returns_the_reservation_when_decay_sensing_fails() -> None:
    """A sensor read moved off the lock must never strand the lease it was moved for."""
    failing = {"on": False}

    def lag() -> Ratio:
        if failing["on"]:
            raise RuntimeError("lag sensor failed")
        return Ratio(1.0)

    gate, _ = build_gate(
        GateSpec(
            general_ceiling=1,
            mem_gauge=FakeGauge(0.75),
            cpu_gauge=FakeGauge(0.2),
            loop_lag_fn=lag,
        )
    )
    cm, granted = await _hold_one(gate)
    assert granted.scale.value < 1.0
    failing["on"] = True
    await _finish(cm)
    failing["on"] = False
    again, second = await _hold_one(gate)
    assert second.allocation.total.value == 1
    await _finish(again)


def test_decide_never_reads_a_sensor() -> None:
    """``_decide`` runs under the lock: scales arrive precomputed, never sensed."""
    offenders = calls_in_function(
        _DECISIONS,
        "_decide",
        ("_scale_for", "_effective_scale", "_snapshot_readings", "read_usage", "is_warm"),
    )
    assert offenders == [], offenders


def test_decay_helper_reads_no_sensors() -> None:
    """The decay apply step is pure: the caller snapshots gauges before the lock."""
    offenders = calls_in_function(
        _DECISIONS, "_decay_ramp", ("_snapshot_readings", "_effective_scale", "now", "read_usage")
    )
    assert offenders == [], offenders


def test_release_does_no_io_or_callback_under_the_state_lock() -> None:
    """No cgroup read, lag callback, clock read or park wake may span the lock."""
    offenders = calls_inside_self_lock(
        _GATE,
        ("_release_lease",),
        (
            "set",
            "now",
            "_snapshot_readings",
            "_effective_scale",
            "_fresh_scale",
            "_release_decay_scale",
            "read_usage",
        ),
    )
    assert offenders == [], offenders
