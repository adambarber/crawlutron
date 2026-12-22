"""The spawned cffi child's hang guard is derived from a measured cost.

A fixed ``join_timeout`` was a magic number against a load-sensitive cost
(#1109): the bound is the measured floor plus the caller's timeout, times the factor."""

import pytest

from crawlutron.transport.timeouts import stream_read_wait_seconds
from tests._clocks import HANG_GUARD_SECONDS
from tests._fetcher_factories import _capture_join_bound, real_cffi_fetch_outcome, run_isolated_probe

# The guard's stated factor, pinned beside the derivation it guards: a silent
# edit of the factor reds here, naming the change.
_GUARD_FACTOR = 8.0


@pytest.mark.real_cffi
@pytest.mark.parametrize(("timeout_seconds", "measured_floor"), [(1.0, 1.0), (2.5, 0.5), (0.25, 0.26)])
def test_the_hang_guard_covers_the_doors_own_wait(
    monkeypatch, timeout_seconds: float, measured_floor: float
) -> None:
    """The join bound covers the child's worst case: its boot floor plus the
    door's per-wait bound (pure headroom -- the caller's total deadline binds first).

    Stubbing the floor, the recorded bound asserts both the formula and its band.
    """
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "1")
    recorded = _capture_join_bound(
        monkeypatch,
        "tests._transport_doubles.join_or_kill",
        "tests._transport_doubles._measured_child_floor_seconds",
        measured_floor,
    )

    real_cffi_fetch_outcome("http://127.0.0.1:1/", timeout_seconds=timeout_seconds)

    door_wait = stream_read_wait_seconds(timeout_seconds)
    worst_case = measured_floor + door_wait
    assert recorded[0] >= worst_case, (
        f"the guard {recorded[0]}s would reap an honest child before its door bound {worst_case}s"
    )
    assert recorded == [measured_floor * _GUARD_FACTOR + door_wait]
    assert recorded[0] < 120.0, "the guard must fire inside the global pytest timeout"


def _noop_probe_child() -> None:
    """Spawned probe child that exits at once."""


def _record_probe_join(monkeypatch, measured_floor: float) -> list[float]:
    """Stub the probe floor and join, recording each derived bound the join receives."""
    return _capture_join_bound(
        monkeypatch,
        "tests._transport_doubles.join_or_kill",
        "tests._transport_doubles._measured_child_floor_seconds",
        measured_floor,
    )


@pytest.mark.parametrize("measured_floor", [1.0, 3.0])
def test_the_isolated_probe_join_bound_derives_from_the_measured_child_floor(
    monkeypatch, measured_floor: float
) -> None:
    """Mutant killers: flat HANG_GUARD_SECONDS and a silent _GUARD_FACTOR edit both red this exact bound."""
    recorded = _record_probe_join(monkeypatch, measured_floor)
    run_isolated_probe(_noop_probe_child, "the isolated probe child")
    expected = measured_floor * _GUARD_FACTOR + 2.0 * HANG_GUARD_SECONDS
    assert recorded == [expected]
    assert recorded[0] < 120.0, f"the probe join bound {recorded[0]}s must fire inside the pytest timeout"


def test_the_isolated_probe_join_bound_covers_the_inner_allowance_above_a_tiny_floor(monkeypatch) -> None:
    """Mutant killer: dropping the floor term leaves the bound at the inner allowance, not above it."""
    recorded = _record_probe_join(monkeypatch, 0.01)
    run_isolated_probe(_noop_probe_child, "the isolated probe child")
    assert recorded[0] > 2.0 * HANG_GUARD_SECONDS


def test_the_isolated_probe_join_bound_scales_past_floor_times_factor(monkeypatch) -> None:
    """Mutant killer: dropping the inner-allowance term leaves the bound equal to floor * factor."""
    recorded = _record_probe_join(monkeypatch, 10.0)
    run_isolated_probe(_noop_probe_child, "the isolated probe child")
    assert recorded[0] > 10.0 * _GUARD_FACTOR


def test_the_isolated_probe_join_bound_stays_inside_the_pytest_timeout(monkeypatch) -> None:
    """Mutant killer: an inside floor (3.0 -> bound 34.0) stays under the 120s timeout."""
    recorded = _record_probe_join(monkeypatch, 3.0)
    run_isolated_probe(_noop_probe_child, "the isolated probe child")
    assert recorded == [34.0]
    assert recorded[0] < 120.0


def test_the_isolated_probe_join_bound_refuses_a_bound_past_the_pytest_timeout(monkeypatch) -> None:
    """Mutant killer: deleting the 120s cap refusal assert reds here (DID NOT RAISE)."""
    _record_probe_join(monkeypatch, 15.0)
    with pytest.raises(AssertionError, match="120s pytest timeout"):
        run_isolated_probe(_noop_probe_child, "the isolated probe child")


def test_the_isolated_probe_join_bound_refuses_a_bound_at_the_pytest_timeout(monkeypatch) -> None:
    """Mutant killers: `<` -> `<=` and cap 120.0 -> 125.0 both pass floor 13.75 (bound 120.0)."""
    recorded = _record_probe_join(monkeypatch, 13.75)
    with pytest.raises(AssertionError, match="probe bound 120.00s exceeds the 120s pytest timeout"):
        run_isolated_probe(_noop_probe_child, "the isolated probe child")
    assert recorded == []
