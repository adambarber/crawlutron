"""Key-bucket eviction: the store must stay bounded and evict the oldest non-cooling bucket first.

Cooling buckets are preferred against; when every bucket cools, the soonest-expiring
cooldown is given up so the cap still binds.
"""

from __future__ import annotations

from pathlib import Path

from crawlutron.storage.coordination_throttle_store import CoordinationThrottleStore
from crawlutron.storage.safe_db import txn_read

_KIND = "key_verify"
_CAP = 3


def _store(tmp_path: Path) -> CoordinationThrottleStore:
    return CoordinationThrottleStore(tmp_path / "eviction.db")


def _buckets(store) -> list[tuple[str, float]]:
    """Observable bucket state: (bucket_key, touched_at) for the key_verify kind."""
    with txn_read(store._conn, owner="test"):
        rows = store._conn.execute(
            "SELECT bucket_key, touched_at FROM coordination_throttle_buckets WHERE kind = ?",
            (_KIND,),
        ).fetchall()
    return [(str(k), float(t)) for k, t in rows]


def _fail(store, key: str, now: float, *, max_failures: int = 3, cooldown: float = 0.0) -> None:
    store.record_key_failure(
        key,
        now=now,
        max_failures=max_failures,
        failure_window_seconds=60.0,
        cooldown_seconds=cooldown,
        bucket_capacity=_CAP,
    )


def test_eviction_keeps_count_bounded_at_capacity(tmp_path: Path) -> None:
    """At capacity + 1 distinct keys the count stays at capacity, never capacity + 1."""
    store = _store(tmp_path)
    try:
        for index in range(_CAP - 1):
            _fail(store, f"k{index}", now=float(index))
        assert store.count_buckets(_KIND) == _CAP - 1, "capacity - 1 must not evict"

        _fail(store, f"k{_CAP - 1}", now=float(_CAP - 1))
        assert store.count_buckets(_KIND) == _CAP, "capacity must not evict"

        _fail(store, "k_extra", now=float(_CAP))
        assert store.count_buckets(_KIND) == _CAP, "capacity + 1 must still be bounded at capacity"
    finally:
        store.close()


def test_eviction_removes_the_oldest_non_cooling_bucket_first(tmp_path: Path) -> None:
    """The victim is the least-recently-touched non-cooling bucket (LRU by touched_at)."""
    store = _store(tmp_path)
    try:
        _fail(store, "oldest", now=10.0)  # touched 10
        _fail(store, "middle", now=20.0)  # touched 20
        _fail(store, "newest", now=30.0)  # touched 30, count now == capacity
        _fail(store, "newcomer", now=40.0)  # triggers eviction

        keys = {key for key, _ in _buckets(store)}
        assert "oldest" not in keys, "oldest non-cooling bucket must be evicted first"
        assert "newcomer" in keys, "the new bucket must be present after eviction"
        assert store.count_buckets(_KIND) == _CAP
    finally:
        store.close()


def test_cooling_bucket_is_exempt_from_eviction(tmp_path: Path) -> None:
    """A cooling bucket (cooldown_until in the future) is never the eviction victim."""
    store = _store(tmp_path)
    try:
        _fail(store, "cooling", now=10.0, max_failures=1, cooldown=1000.0)  # cooling until 1010
        _fail(store, "victim", now=20.0)  # non-cooling, touched 20
        _fail(store, "survivor", now=30.0)  # non-cooling, touched 30
        _fail(store, "newcomer", now=40.0)  # triggers eviction

        keys = {key for key, _ in _buckets(store)}
        assert "cooling" in keys, "a cooling bucket must be exempt from eviction"
        assert "victim" not in keys, "the oldest non-cooling bucket must be evicted instead"
        assert store.count_buckets(_KIND) == _CAP
    finally:
        store.close()


def test_a_full_cooling_ledger_still_honours_its_cap(tmp_path: Path) -> None:
    """With no non-cooling victim the soonest-expiring cooldown is given up.

    The ledger's memory is attacker-controlled, so the cap binds even when every
    bucket cools; the cooldowns that survive are the longest-lived.
    """
    store = _store(tmp_path)
    try:
        _fail(store, "soonest", now=10.0, max_failures=1, cooldown=900.0)  # until 910
        _fail(store, "middle", now=20.0, max_failures=1, cooldown=1000.0)  # until 1020
        _fail(store, "longest", now=30.0, max_failures=1, cooldown=1100.0)  # until 1130
        _fail(store, "newcomer", now=40.0, max_failures=1, cooldown=1200.0)  # triggers eviction

        keys = {key for key, _ in _buckets(store)}
        assert store.count_buckets(_KIND) == _CAP, "the cap binds even with every bucket cooling"
        assert "soonest" not in keys, "the soonest-expiring cooldown is the sacrifice"
        assert {"middle", "longest", "newcomer"} <= keys
    finally:
        store.close()
