"""The throttle ledger's untyped SQLite scalars are total: a corrupt cell is a named refusal.

SQLite hands back whatever a writer stored, so the old bare coercions could crash on a blob,
poison every comparison with NaN, or silently open a fresh window; the door names the column.
"""

from __future__ import annotations

import math
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.storage.coordination_throttle_store import CoordinationThrottleStore

_WINDOW = 60.0
_CAPACITY = 8
_MAX_REQUESTS = 8


def _store(tmp_path: Path) -> CoordinationThrottleStore:
    return CoordinationThrottleStore(tmp_path / "scalars.db")


def _seed(
    store: CoordinationThrottleStore,
    bucket_key: str,
    *,
    window_started: object,
    count: object,
) -> None:
    """Write one bucket row around the store, the way a corrupt writer would."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute(
            "INSERT INTO coordination_throttle_buckets (kind, bucket_key, window_started, "
            "count, failures, cooldown_until, max_failures, touched_at) "
            "VALUES ('anonymous', ?, ?, ?, 0, 0.0, 0, 0.0)",
            (bucket_key, window_started, count),
        )
        conn.commit()


def _reserve(store: CoordinationThrottleStore, bucket_key: str, *, now: float = 1.0):
    return store.reserve_anonymous(
        bucket_key,
        now=now,
        window_seconds=_WINDOW,
        max_requests=_MAX_REQUESTS,
        batch=1,
        capacity=_CAPACITY,
    )


class TestTheLedgerReadsRefuseInsteadOfGuessing:
    """Through ``reserve_anonymous``: a refusal is a ValueError naming the column.

    Silent default (a tuple: ``now, 0, True`` re-budgets a spent caller) and crash
    (TypeError/OverflowError) are the distinguishable alternatives this refuses.
    """

    @pytest.mark.parametrize(
        ("window_started", "count", "column"),
        [
            ("nan", 0, "window_started"),
            ("inf", 0, "window_started"),
            (0.0, "nan", "count"),
            (0.0, b"\x00\xff", "count"),
        ],
        ids=["nan-window", "inf-window", "nan-count", "blob-count"],
    )
    def test_a_corrupt_bucket_is_refused_by_column_name(
        self,
        tmp_path: Path,
        window_started: object,
        count: object,
        column: str,
    ) -> None:
        store = _store(tmp_path)
        try:
            _seed(store, "corrupt", window_started=window_started, count=count)
            with pytest.raises(ValueError, match=column):
                _reserve(store, "corrupt")
        finally:
            store.close()

    def test_a_finite_window_keeps_its_stored_value_and_count(self, tmp_path: Path) -> None:
        """The quiet direction: a REAL 12.5 and an INTEGER 3 read exactly as stored."""
        store = _store(tmp_path)
        try:
            _seed(store, "live", window_started=12.5, count=3)
            granted, window_started, grant = _reserve(store, "live", now=13.0)
            assert (granted, window_started, grant) == (True, 12.5, 1)
        finally:
            store.close()

    def test_an_expired_window_still_opens_a_fresh_one(self, tmp_path: Path) -> None:
        store = _store(tmp_path)
        try:
            _seed(store, "expired", window_started=0.0, count=_MAX_REQUESTS)
            granted, window_started, grant = _reserve(store, "expired", now=_WINDOW + 1.0)
            assert (granted, window_started, grant) == (True, _WINDOW + 1.0, 1)
        finally:
            store.close()


def _seed_key_bucket(
    store: CoordinationThrottleStore,
    bucket_key: str,
    *,
    failures: object = 0,
    window_started: object = 0.0,
    cooldown_until: object = 0.0,
) -> None:
    """Write one key-verify bucket row around the store."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute(
            "INSERT INTO coordination_throttle_buckets (kind, bucket_key, window_started, "
            "count, failures, cooldown_until, max_failures, touched_at) "
            "VALUES ('key_verify', ?, ?, 0, ?, ?, 0, 0.0)",
            (bucket_key, window_started, failures, cooldown_until),
        )
        conn.commit()


def _touched_at(store: CoordinationThrottleStore, bucket_key: str) -> float:
    """Read the stored touched_at of one key-verify bucket."""
    with closing(sqlite3.connect(store.db_path)) as conn:
        row = conn.execute(
            "SELECT touched_at FROM coordination_throttle_buckets "
            "WHERE kind = 'key_verify' AND bucket_key = ?",
            (bucket_key,),
        ).fetchone()
    assert row is not None, "the seeded key bucket is missing"
    return float(row[0])


@pytest.mark.parametrize(
    ("failures", "window_started", "cooldown_until", "column"),
    [
        ("not-a-number", 0.0, 0.0, "failures"),
        (0, b"\x00\xff", 0.0, "window_started"),
        (0, 0.0, "nan", "cooldown_until"),
    ],
    ids=["failures-text", "window-blob", "cooldown-nan"],
)
def test_a_corrupt_key_bucket_scalar_refuses_by_column_name(
    tmp_path: Path,
    failures: object,
    window_started: object,
    cooldown_until: object,
    column: str,
) -> None:
    """Kills the mutants that keep bare int()/float() on the key-failure columns."""
    store = _store(tmp_path)
    try:
        _seed_key_bucket(
            store,
            "corrupt-key",
            failures=failures,
            window_started=window_started,
            cooldown_until=cooldown_until,
        )
        with pytest.raises(ValueError, match=column):
            store.record_key_failure(
                "corrupt-key",
                now=100.0,
                max_failures=3,
                failure_window_seconds=60.0,
                cooldown_seconds=30.0,
                bucket_capacity=8,
            )
    finally:
        store.close()


@pytest.mark.parametrize(
    "cooldown_until",
    [
        pytest.param("not-a-number", id="text-garbage"),
        pytest.param(b"\x00\xff", id="blob"),
        pytest.param("-inf", id="text-negative-inf"),
        pytest.param("nan", id="text-nan"),
        pytest.param("inf", id="text-positive-inf"),
        pytest.param("TRUE", id="text-true"),
        pytest.param(float("-inf"), id="real-negative-inf"),
        pytest.param(float("inf"), id="real-positive-inf"),
    ],
)
def test_a_corrupt_key_cooldown_fails_closed_without_raising(tmp_path: Path, cooldown_until: object) -> None:
    """Kills M1 (raises/-inf admits), M2 (uncaught), M3 (fail-open), M4 (skips touch);
    text, blob, text non-finite and REAL ±inf all refuse through stored_number and touch."""
    store = _store(tmp_path)
    try:
        _seed_key_bucket(store, "corrupt-cooldown", cooldown_until=cooldown_until)
        result = store.check_key_bucket("corrupt-cooldown", now=100.0)
        assert result == (True, math.inf), f"corrupt cooldown {cooldown_until!r} read as {result!r}"
        assert _touched_at(store, "corrupt-cooldown") == 100.0
    finally:
        store.close()


@pytest.mark.parametrize(
    ("seed", "expected"),
    [(50.0, 50.0), (999, 999.0), ("999.0", 999.0)],
    ids=["real-50.0", "int-999-stored-real-999.0", "text-999.0-stored-real-999.0"],
)
def test_a_finite_key_cooldown_keeps_its_exact_value_and_touches(
    tmp_path: Path, seed: object, expected: float
) -> None:
    """Kills M5 (sentinel on a finite REAL) and M6 (dropped touch); REAL affinity stores
    int 999 and text '999.0' as the same REAL 999.0 value, so all three seeds are REAL."""
    store = _store(tmp_path)
    try:
        _seed_key_bucket(store, "finite-cooldown", cooldown_until=seed)
        cooling, until = store.check_key_bucket("finite-cooldown", now=10.0)
        assert (cooling, until) == (True, expected)
        assert _touched_at(store, "finite-cooldown") == 10.0
    finally:
        store.close()


def test_true_is_stored_as_the_finite_real_one_not_a_corrupt_bool(tmp_path: Path) -> None:
    """Kills M5: REAL affinity stores Python/SQL TRUE as finite REAL 1.0, a quiet cell."""
    store = _store(tmp_path)
    try:
        _seed_key_bucket(store, "true-cooldown", cooldown_until=True)
        cooling, until = store.check_key_bucket("true-cooldown", now=100.0)
        assert (cooling, until) == (False, 1.0)
        assert _touched_at(store, "true-cooldown") == 100.0
    finally:
        store.close()


def test_an_expired_key_cooldown_admits_and_touches(tmp_path: Path) -> None:
    """Kills M5 (always fail-closed sentinel) and M6 (dropped touch) on the expired side."""
    store = _store(tmp_path)
    try:
        _seed_key_bucket(store, "expired-cooldown", cooldown_until=0.0)
        cooling, until = store.check_key_bucket("expired-cooldown", now=100.0)
        assert (cooling, until) == (False, 0.0)
        assert _touched_at(store, "expired-cooldown") == 100.0
    finally:
        store.close()


def test_a_missing_key_bucket_admits_without_creating_a_row(tmp_path: Path) -> None:
    """Kills M7 (refusing a missing bucket as cooling)."""
    store = _store(tmp_path)
    try:
        assert store.check_key_bucket("missing-key", now=100.0) == (False, 0.0)
        assert store.count_buckets("key_verify") == 0
    finally:
        store.close()
