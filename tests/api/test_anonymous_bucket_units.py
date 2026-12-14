"""The anonymous bucket as a unit: budget, window rollover, per-IP isolation, residency.

Split from ``test_anonymous_throttle`` along the seam between the meter's own arithmetic
and the middleware's surface sweep (#2238).
"""

from __future__ import annotations

from crawlutron_rest.api.throttle import ANON_MAX_REQUESTS, Throttle, Throttled, shared_throttle
from tests._clocks import ClockState, arrange_clock


def _burst(throttle: Throttle, remote: str | None, count: int) -> int:
    refused = 0
    for _ in range(count):
        try:
            throttle.check_anon(remote)
        except Throttled:
            refused += 1
    return refused


def _throttle_on_arranged_time(start: float = 0.0) -> tuple[ClockState, Throttle]:
    """A :class:`Throttle` over an arrange clock the caller advances."""
    state, clock = arrange_clock(start=start)
    return state, Throttle(clock=clock)


def test_burst_over_budget_refuses_under_budget_passes():
    """The budget is a real ceiling: MAX requests pass, the next one refuses."""
    _state, throttle = _throttle_on_arranged_time()
    assert _burst(throttle, "10.0.0.1", ANON_MAX_REQUESTS) == 0
    assert _burst(throttle, "10.0.0.1", 1) == 1


def test_window_rollover_restores_the_budget():
    """A lapsed window resets the bucket: the caller gets a fresh budget."""
    state, throttle = _throttle_on_arranged_time()
    assert _burst(throttle, "10.0.0.1", ANON_MAX_REQUESTS + 5) == 5
    state["now"] = 61.0
    assert _burst(throttle, "10.0.0.1", 1) == 0


def test_per_ip_isolation_two_ips_do_not_share_a_bucket():
    """One IP exhausting its budget leaves another IP's budget untouched."""
    _state, throttle = _throttle_on_arranged_time()
    assert _burst(throttle, "10.0.0.1", ANON_MAX_REQUESTS) == 0
    assert _burst(throttle, "10.0.0.2", 1) == 0


def test_no_client_ip_shares_one_fixed_bucket():
    """Transports providing no remote address pool into one fixed bucket, so
    varying nothing cannot mint unlimited buckets."""
    _state, throttle = _throttle_on_arranged_time()
    assert _burst(throttle, None, ANON_MAX_REQUESTS) == 0
    assert _burst(throttle, None, 1) == 1


def test_residence_is_the_probe_door():
    """The meter exposes its live bucket count (the #621 has/reset walk)."""
    _state, throttle = _throttle_on_arranged_time()
    assert throttle.residence() == 0
    throttle.check_anon("10.0.0.1")
    assert throttle.residence() == 1


def test_meters_are_registered_process_state():
    """The merged throttle registers a reset/probe pair with the registry."""
    from crawlutron.runtime import process_state

    process_state.reset_all_process_state()
    assert process_state.owner_has_state("crawlutron_rest.api.throttle") is False
    shared_throttle().check_anon("10.0.0.1")
    assert process_state.owner_has_state("crawlutron_rest.api.throttle") is True
