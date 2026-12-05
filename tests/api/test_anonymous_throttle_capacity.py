"""Anonymous bucket capacity is fail-closed (#981): only expired windows are reclaimed.

IP churn past the ledger cap must never reset an active bucket into a fresh budget,
and a caller arriving at a full ledger with no expired window is refused outright.
"""

from __future__ import annotations

from crawlutron_rest.api.throttle import ANON_MAX_REQUESTS, Throttle, Throttled
from tests._clocks import ClockState, advance_clock, arrange_clock

_ANON_CAP = 1024
_WINDOW = 60.0
#: A wall-epoch instant: the shared store compares persisted stamps in this domain.
_WALL = 1_700_000_000.0


def _arranged(start: float = 0.0) -> tuple[ClockState, Throttle]:
    """An arranged clock and the throttle that reads it."""
    handles, clock = arrange_clock(start=start)
    return handles, Throttle(clock=clock)


def _ip(index: int) -> str:
    """The ``index``-th distinct IPv4 address of a flood."""
    return f"10.1.{index // 256}.{index % 256}"


def _refused(throttle: Throttle, remote: str) -> bool:
    """Whether one metered request is refused, without letting the refusal escape."""
    try:
        throttle.check_anon(remote)
    except Throttled:
        return True
    return False


def test_ip_churn_past_capacity_cannot_evict_an_active_bucket():
    """An active IP keeps its spent ledger through a full-cap churn: its next touch refuses."""
    _state, throttle = _arranged()
    for _ in range(ANON_MAX_REQUESTS):
        throttle.check_anon("203.0.113.7")
    churn = [_refused(throttle, _ip(index)) for index in range(_ANON_CAP)]
    assert any(churn), "the cap admitted every churning caller"
    assert _refused(throttle, "203.0.113.7"), "churn reset the active IP's bucket"
    assert throttle.residence() <= _ANON_CAP


def test_capacity_with_no_expired_window_refuses_the_new_caller():
    """At the cap with every window live, a new caller is refused instead of evicting one."""
    _state, throttle = _arranged()
    for index in range(_ANON_CAP):
        throttle.check_anon(_ip(index))
    assert _refused(throttle, "203.0.113.250"), "the cap admitted a new caller by evicting an active one"
    assert throttle.residence() == _ANON_CAP
    assert _refused(throttle, "203.0.113.250"), "a refused caller minted a bucket anyway"


def test_expired_windows_are_reclaimed_at_capacity():
    """The cap is not a permanent outage: a lapsed window frees its slot for a new caller."""
    state, throttle = _arranged()
    for index in range(_ANON_CAP):
        throttle.check_anon(_ip(index))
    advance_clock(state, 2 * _WINDOW)
    assert not _refused(throttle, "203.0.113.250"), "an expired window was never reclaimed"
    assert throttle.residence() <= _ANON_CAP


def test_shared_store_capacity_never_evicts_an_active_bucket(tmp_path):
    """The cross-worker store applies the same law: expired-only reclaim, otherwise refuse."""
    _state, clock = arrange_clock(start=_WALL)
    throttle = Throttle(clock=clock, wall_clock=clock, shared_db_path=tmp_path / "throttle.sqlite3")
    try:
        for _ in range(ANON_MAX_REQUESTS):
            throttle.check_anon("203.0.113.7")
        assert _refused(throttle, "203.0.113.7")
        refused = [_refused(throttle, _ip(index)) for index in range(_ANON_CAP)]
        assert any(refused), "the shared store admitted every caller past its capacity"
        assert _refused(throttle, "203.0.113.7"), "shared-store churn reset the active IP's bucket"
        assert _refused(throttle, "198.51.100.9"), "the shared store evicted an active bucket"
    finally:
        throttle.unbind_shared_db()
