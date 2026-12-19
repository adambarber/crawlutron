"""Bounds on the shared throttle's in-process reservation and proven-key tables."""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.service.errors import KeyVerifyThrottled
from crawlutron_rest.api.throttle import ANON_MAX_REQUESTS, Throttle, Throttled
from tests._clocks import Clock, ClockState, advance_clock, arrange_clock

#: Independent pin for the bounded table ceiling; changing it must change this row.
_CAP = 1024
_WINDOW = 60.0
#: A wall-epoch instant: the shared store compares persisted stamps in this domain.
_WALL = 1_700_000_000.0


def _bound(
    tmp_path: Path,
    *,
    mono_start: float = 1000.0,
    wall_start: float = _WALL,
) -> tuple[Throttle, ClockState, Clock, ClockState, Clock, Path]:
    """A store-bound throttle with separate owned monotonic and wall clocks."""
    mono_state, mono_clock = arrange_clock(start=mono_start)
    wall_state, wall_clock = arrange_clock(start=wall_start)
    db = tmp_path / "throttle.sqlite3"
    throttle = Throttle(clock=mono_clock, wall_clock=wall_clock, shared_db_path=db)
    return throttle, mono_state, mono_clock, wall_state, wall_clock, db


def _stored_anon_window(db: Path, remote: str) -> tuple[float, int]:
    """The persisted ``(window_started, count)`` row of one anonymous remote."""
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute(
            "SELECT window_started, count FROM coordination_throttle_buckets "
            "WHERE kind = 'anonymous' AND bucket_key = ?",
            (remote,),
        ).fetchone()
    assert row is not None, "the shared store never persisted the anonymous bucket"
    return float(row[0]), int(row[1])


def _hits_store(throttle: Throttle, db: Path, remote: str) -> bool:
    """Whether one admission missed the local reservation and consulted the store."""
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "DELETE FROM coordination_throttle_buckets WHERE kind = 'anonymous' AND bucket_key = ?",
            (remote,),
        )
        conn.commit()
    throttle.check_anon(remote)
    with closing(sqlite3.connect(db)) as conn:
        row = conn.execute(
            "SELECT 1 FROM coordination_throttle_buckets WHERE kind = 'anonymous' AND bucket_key = ?",
            (remote,),
        ).fetchone()
    return row is not None


def test_reservation_sweep_drops_monotonic_expired_entries(tmp_path: Path) -> None:
    """Kills mutants ``no_sweep_reservations``, ``same_key_expiry_only``, ``reservation_missing_admits``."""
    throttle, mono_state, _mono_clock, wall_state, _wall_clock, _db = _bound(tmp_path)
    try:
        throttle.check_anon("203.0.113.10")
        throttle.check_anon("203.0.113.11")
        assert throttle.bounded_state().reservations == 2
        advance_clock(mono_state, _WINDOW + 1.0)
        advance_clock(wall_state, 1.0)
        throttle.check_anon("203.0.113.12")
        assert throttle.bounded_state().reservations == 1
    finally:
        throttle.unbind_shared_db()


def test_wall_expiry_never_sweeps_a_live_monotonic_reservation(tmp_path: Path) -> None:
    """Kills mutant ``wall_domain_sweep``; pins zero store I/O on live hits."""
    throttle, mono_state, _mono_clock, wall_state, _wall_clock, db = _bound(tmp_path)
    try:
        remote = "203.0.113.20"
        throttle.check_anon(remote)
        assert _stored_anon_window(db, remote) == (_WALL, 8)
        advance_clock(wall_state, _WINDOW + 1.0)
        advance_clock(mono_state, 1.0)
        throttle.check_anon("203.0.113.21")
        assert throttle.bounded_state().reservations == 2, "wall expiry swept a live monotonic reservation"
        throttle.check_anon(remote)
        assert _stored_anon_window(db, remote) == (_WALL, 8), "a live reservation hit touched the store"
    finally:
        throttle.unbind_shared_db()


def test_reservation_cap_evicts_oldest_and_keeps_store_authority(tmp_path: Path) -> None:
    """Kills mutants ``reservation_cap_no_eviction`` and ``reservation_clear_all_at_cap``."""
    throttle, mono_state, mono_clock, wall_state, wall_clock, db = _bound(tmp_path)
    prober: Throttle | None = None
    try:
        older = [f"10.9.0.{index}" for index in range(_CAP)]
        for remote in older:
            throttle.check_anon(remote)
        assert throttle.bounded_state().reservations == _CAP
        advance_clock(wall_state, _WINDOW + 1.0)
        advance_clock(mono_state, 1.0)
        fresh = [f"10.9.1.{index}" for index in range(10)]
        for remote in fresh:
            throttle.check_anon(remote)
        assert throttle.bounded_state().reservations == _CAP
        assert not _hits_store(throttle, db, older[10]), "a retained reservation missed locally"
        assert not _hits_store(throttle, db, fresh[-1]), "the newest reservation was evicted"
        assert _hits_store(throttle, db, older[9]), "the oldest reservation was not evicted"
        prober = Throttle(clock=mono_clock, wall_clock=wall_clock, shared_db_path=db)
        victim = older[0]
        for _ in range(ANON_MAX_REQUESTS):
            prober.check_anon(victim)
        with pytest.raises(Throttled):
            prober.check_anon(victim)
        with pytest.raises(Throttled):
            throttle.check_anon(victim)
    finally:
        if prober is not None:
            prober.unbind_shared_db()
        throttle.unbind_shared_db()


def test_reservation_live_hit_refreshes_lru_order_at_cap(tmp_path: Path) -> None:
    """Kills mutant ``reservation_no_lru_touch``: a live hit moves to the LRU end."""
    throttle, mono_state, _mono_clock, wall_state, _wall_clock, db = _bound(tmp_path)
    try:
        remotes = [f"10.8.0.{index}" for index in range(_CAP)]
        for remote in remotes:
            throttle.check_anon(remote)
        advance_clock(wall_state, _WINDOW + 1.0)
        advance_clock(mono_state, 1.0)
        throttle.check_anon(remotes[0])
        throttle.check_anon("10.8.1.0")
        assert throttle.bounded_state().reservations == _CAP
        assert not _hits_store(throttle, db, remotes[0]), "the touched reservation was evicted"
        assert not _hits_store(throttle, db, "10.8.1.0"), "the new reservation was evicted"
        assert _hits_store(throttle, db, remotes[1]), "the untouched neighbor was not evicted"
    finally:
        throttle.unbind_shared_db()


def test_reservation_expiry_exact_window_boundary_is_live_then_expired(tmp_path: Path) -> None:
    """Kills mutant ``expired_ge`` (>= instead of >) at the exact _ANON_WINDOW boundary."""
    throttle, mono_state, _mono_clock, _wall_state, _wall_clock, db = _bound(tmp_path)
    try:
        remote = "203.0.113.30"
        throttle.check_anon(remote)
        assert _stored_anon_window(db, remote) == (_WALL, 8)
        advance_clock(mono_state, _WINDOW)
        throttle.check_anon(remote)
        assert _stored_anon_window(db, remote) == (_WALL, 8), "reservation expired at the exact boundary"
        advance_clock(mono_state, 1.0)
        throttle.check_anon(remote)
        assert _stored_anon_window(db, remote)[1] == 16, "reservation outlived _ANON_WINDOW + 1"
    finally:
        throttle.unbind_shared_db()


def test_reservation_sweep_exact_boundary_keeps_entries_then_drops_after_window(tmp_path: Path) -> None:
    """Kills mutant ``expired_ge`` in the save sweep at the exact _ANON_WINDOW boundary."""
    throttle, mono_state, _mono_clock, wall_state, _wall_clock, _db = _bound(tmp_path)
    try:
        throttle.check_anon("203.0.113.40")
        throttle.check_anon("203.0.113.41")
        advance_clock(mono_state, _WINDOW)
        advance_clock(wall_state, 1.0)
        throttle.check_anon("203.0.113.42")
        assert throttle.bounded_state().reservations == 3
        advance_clock(mono_state, 1.0)
        advance_clock(wall_state, 1.0)
        throttle.check_anon("203.0.113.43")
        assert throttle.bounded_state().reservations == 2
    finally:
        throttle.unbind_shared_db()


def test_proven_keys_plateau_at_cap_and_evict_oldest() -> None:
    """Kills mutants ``proven_no_cap`` and ``proven_clear_all_at_cap``."""
    _state, clock = arrange_clock(start=100.0)
    throttle = Throttle(clock=clock)
    for index in range(1100):
        throttle.record_success(f"ck_{index:016x}.proven")
    assert throttle.bounded_state().proven == _CAP
    oldest = "ck_0000000000000000.proven"
    newest = f"ck_{1099:016x}.proven"
    remote = "203.0.113.70"
    for index in range(Throttle.IP_MAX_FAILURES):
        throttle.record_failure(f"ck_{9000 + index:016x}.bad", remote)
    throttle.check(newest, remote)
    with pytest.raises(KeyVerifyThrottled):
        throttle.check(oldest, remote)


def test_record_success_refreshes_proven_lru_order_at_cap() -> None:
    """Kills mutant ``proven_no_lru_touch``: repeated success refreshes LRU order."""
    _state, clock = arrange_clock(start=100.0)
    throttle = Throttle(clock=clock)
    refreshed = "ck_0000000000000001.proven"
    neighbor = "ck_0000000000000002.proven"
    throttle.record_success(refreshed)
    for index in range(2, _CAP + 1):
        throttle.record_success(f"ck_{index:016x}.proven")
    throttle.record_success(refreshed)
    throttle.record_success("ck_ffffffffffffffff.proven")
    remote = "203.0.113.71"
    for index in range(Throttle.IP_MAX_FAILURES):
        throttle.record_failure(f"ck_{9100 + index:016x}.bad", remote)
    throttle.check(refreshed, remote)
    with pytest.raises(KeyVerifyThrottled):
        throttle.check(neighbor, remote)


def test_record_failure_revokes_the_proven_exemption() -> None:
    """Kills mutant ``failure_leaves_proven``: record_failure revokes the key."""
    _state, clock = arrange_clock(start=100.0)
    throttle = Throttle(clock=clock)
    good = "ck_0123456789abcdef.revoked"
    remote = "203.0.113.72"
    throttle.record_success(good, remote)
    for index in range(Throttle.IP_MAX_FAILURES):
        throttle.record_failure(f"ck_{9200 + index:016x}.bad", remote)
    throttle.check(good, remote)
    throttle.record_failure(good, remote)
    with pytest.raises(KeyVerifyThrottled):
        throttle.check(good, remote)
    throttle.record_success(good, remote)
    throttle.check(good, remote)


def test_record_failure_store_error_revokes_proven_before_write(tmp_path: Path) -> None:
    """Kills mutant ``failure_order_after_record``: store failure leaves no live exemption."""
    _state, clock = arrange_clock(start=100.0)
    db = tmp_path / "store-error.db"
    throttle = Throttle(clock=clock, wall_clock=clock, shared_db_path=db)
    good = "ck_0123456789abcdef.store-error"
    remote = "203.0.113.73"
    try:
        for index in range(Throttle.IP_MAX_FAILURES):
            throttle.record_failure(f"ck_{9300 + index:016x}.bad", remote)
        throttle.record_success(good, remote)
        throttle.check(good, remote)
        key = hashlib.sha256(good.encode("utf-8")).hexdigest()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(
                "CREATE TRIGGER store_error_before_key_insert BEFORE INSERT ON "
                "coordination_throttle_buckets "
                f"WHEN NEW.kind = 'key_verify' AND NEW.bucket_key = '{key}' "
                "BEGIN SELECT RAISE(ABORT, 'store failure'); END"
            )
            conn.commit()
        with pytest.raises(sqlite3.Error):
            throttle.record_failure(good, remote)
        with pytest.raises(KeyVerifyThrottled):
            throttle.check(good, remote)
    finally:
        throttle.unbind_shared_db()


def test_record_success_alone_marks_the_meter_held() -> None:
    """Kills mutants ``has_omits_proven`` and ``reset_keeps_proven``."""
    from crawlutron.runtime import process_state
    from crawlutron_rest.api.throttle import shared_throttle

    owner = "crawlutron_rest.api.throttle"
    process_state.reset_all_process_state()
    try:
        assert process_state.owner_has_state(owner) is False
        shared_throttle().record_success("ck_0123456789abcdef.held")
        assert process_state.owner_has_state(owner) is True
        process_state.reset_all_process_state()
        assert process_state.owner_has_state(owner) is False
    finally:
        process_state.reset_all_process_state()
