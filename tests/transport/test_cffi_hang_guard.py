"""The spawned cffi child's hang guard is derived from a measured cost.

A fixed ``join_timeout`` was a magic number against a load-sensitive cost
(#1109): the bound is the measured floor plus the caller's timeout, times the factor."""

from multiprocessing.process import BaseProcess

import pytest

from crawlutron.transport.timeouts import stream_read_wait_seconds
from tests._fetcher_factories import real_cffi_fetch_outcome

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
    recorded: list[float] = []

    def _stub_join_or_kill(worker: BaseProcess, join_timeout: float, what: str) -> None:
        recorded.append(join_timeout)
        worker.join()

    monkeypatch.setattr(
        "tests._transport_doubles.join_or_kill",
        _stub_join_or_kill,
    )
    monkeypatch.setattr(
        "tests._transport_doubles._measured_child_floor_seconds",
        lambda floor=measured_floor: floor,
    )

    real_cffi_fetch_outcome("http://127.0.0.1:1/", timeout_seconds=timeout_seconds)

    door_wait = stream_read_wait_seconds(timeout_seconds)
    worst_case = measured_floor + door_wait
    assert recorded[0] >= worst_case, (
        f"the guard {recorded[0]}s would reap an honest child before its door bound {worst_case}s"
    )
    assert recorded == [measured_floor * _GUARD_FACTOR + door_wait]
    assert recorded[0] < 120.0, "the guard must fire inside the global pytest timeout"
