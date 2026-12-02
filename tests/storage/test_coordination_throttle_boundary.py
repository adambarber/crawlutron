"""Coordination throttle store boundary: spent-but-live buckets must not be reclaimed.

The reclaim query must use strict ``<`` (not ``<=``) so a bucket at the exact window
boundary (``now == window_started + window_seconds``) is NOT reclaimed and re-budgeted.
"""

from __future__ import annotations

from pathlib import Path

from crawlutron.storage.coordination_throttle_store import CoordinationThrottleStore

_WINDOW = 60.0
_CAP = 3
_SPENT = 1


def _spent_ledger(tmp_path: Path) -> CoordinationThrottleStore:
    """A store whose yielded ledger is full of spent buckets opened at t=0."""
    store = CoordinationThrottleStore(tmp_path / "boundary.db")
    for index in range(_CAP):
        granted, _, _ = store.reserve_anonymous(
            f"ip_{index}",
            now=0.0,
            window_seconds=_WINDOW,
            max_requests=_SPENT,
            batch=1,
        )
        assert granted
    return store


def test_spent_live_bucket_is_not_reclaimed_at_the_exact_boundary(tmp_path: Path) -> None:
    """A bucket spent at exactly ``now == window_started + 60`` is still live."""
    store = _spent_ledger(tmp_path)
    granted_at_boundary, _, _ = store.reserve_anonymous(
        "ip_0", now=_WINDOW, window_seconds=_WINDOW, max_requests=_SPENT, batch=1
    )
    assert not granted_at_boundary, "the boundary bucket was re-budgeted inside its own window"
    granted, _, _ = store.reserve_anonymous(
        "other_ip", now=_WINDOW, window_seconds=_WINDOW, max_requests=_SPENT, batch=1, capacity=_CAP
    )
    assert not granted, "a spent-but-live bucket at the exact boundary must not be reclaimed"
    assert store.count_buckets("anonymous") == _CAP, "the refusal must not evict a live bucket"


def test_expired_bucket_is_reclaimed(tmp_path: Path) -> None:
    """A bucket whose window has expired MUST be reclaimed."""
    store = _spent_ledger(tmp_path)
    granted, _, _ = store.reserve_anonymous(
        "new_ip", now=_WINDOW + 0.001, window_seconds=_WINDOW, max_requests=_SPENT, batch=1, capacity=_CAP
    )
    assert granted, "an expired bucket must be reclaimed for a new key"
    assert store.count_buckets("anonymous") == _CAP
