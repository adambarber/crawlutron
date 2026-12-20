"""Persisted throttle stamps live in a restart-agnostic domain (#1931).

A shared bucket outlives the process that stamped it, so its window and cooldown are
wall-epoch stamps: a monotonic origin from a dead boot cannot reinterpret them.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from crawlutron.service.errors import KeyVerifyThrottled
from crawlutron.storage.coordination_throttle_store import CoordinationThrottleStore
from crawlutron.storage.safe_db import txn_read
from crawlutron_rest.api.throttle import ANON_MAX_REQUESTS, Throttle, Throttled
from tests._clocks import arrange_clock

_SECRET = "ck_0123456789abcdef.domain"
_REMOTE = "203.0.113.9"

#: A realistic wall-epoch instant and the window/cooldown the throttle declares.
_WALL = 1_700_000_000.0
_WINDOW = 60.0
_KV_COOLDOWN = 60.0

#: Two boots' monotonic origins: an old, long-running process and a fresh one.
_BOOT_A_MONO = 500_000.0
_BOOT_B_MONO = 1.0


def _boot(mono_start: float, wall_clock: Callable[[], float], db: Path) -> Throttle:
    """A throttle bound to the shared db, reading one boot's monotonic origin."""
    _, clock = arrange_clock(start=mono_start)
    return Throttle(clock=clock, wall_clock=wall_clock, shared_db_path=db)


def _wall_boot(db: Path):
    """Open the wall-domain writer boot with its mutable clock state."""
    wall_state, wall_clock = arrange_clock(start=_WALL)
    return wall_state, wall_clock, _boot(_BOOT_A_MONO, wall_clock, db)


def _arm_cooldown(throttle: Throttle) -> None:
    """Trip the key-verify ladder so its bucket carries a cooldown."""
    for _ in range(Throttle.MAX_FAILURES):
        throttle.record_failure(_SECRET)


def _stored_bucket(throttle: Throttle, kind: str, bucket_key: str) -> tuple[float, int]:
    """The persisted ``(cooldown_until, count)`` row of one bucket."""
    store = throttle._store
    assert store is not None, "the shared store was not bound"
    with txn_read(store._conn, owner="test"):
        row = store._conn.execute(
            "SELECT cooldown_until, count FROM coordination_throttle_buckets "
            "WHERE kind = ? AND bucket_key = ?",
            (kind, bucket_key),
        ).fetchone()
    assert row is not None, "the ladder never persisted a bucket"
    return float(row[0]), int(row[1])


def _persisted_cooldown(throttle: Throttle, secret: str) -> float:
    """The stored key-verify ``cooldown_until`` for ``secret``'s bucket."""
    return _stored_bucket(throttle, "key_verify", hashlib.sha256(secret.encode("utf-8")).hexdigest())[0]


def _spend_an_anonymous_window(throttle: Throttle) -> None:
    """Spend every anonymous unit for ``_REMOTE`` in one window."""
    for _ in range(ANON_MAX_REQUESTS):
        throttle.check_anon(_REMOTE)


def test_the_persisted_cooldown_is_stamped_in_the_wall_domain(tmp_path: Path) -> None:
    """The stored expiry is wall-epoch, never the writer's monotonic reading."""
    db = tmp_path / "stamped.db"
    _wall_state, wall_clock, writer = _wall_boot(db)
    try:
        _arm_cooldown(writer)
        stamped = _persisted_cooldown(writer, _SECRET)
        assert _WALL < stamped <= _WALL + _KV_COOLDOWN, (
            f"persisted cooldown {stamped} is outside the wall-clock domain at {_WALL}"
        )
    finally:
        writer.unbind_shared_db()


def test_the_default_wall_clock_persists_a_wall_stamp(tmp_path: Path) -> None:
    """No injected clock: the production default must already persist the wall domain.

    The band excludes a near-zero boot origin and any sub-second-scaled reading.
    """
    db = tmp_path / "default.db"
    throttle = Throttle(shared_db_path=db)
    try:
        _arm_cooldown(throttle)
        stamped = _persisted_cooldown(throttle, _SECRET)
        # Wall-epoch seconds fall in 2001..2286; boot seconds, monotonic_ns and a
        # decisecond-scale slip all fall outside it.
        assert 1_000_000_000.0 < stamped < 10_000_000_000.0, (
            f"persisted cooldown {stamped} is outside the wall-epoch band"
        )
    finally:
        throttle.unbind_shared_db()


def test_a_restart_still_refuses_inside_the_wall_cooldown(tmp_path: Path) -> None:
    """Quiet direction: a cooldown one wall second old is still honoured by a fresh boot."""
    db = tmp_path / "live.db"
    wall_state, wall_clock, writer = _wall_boot(db)
    try:
        _arm_cooldown(writer)
        wall_state["now"] += 1.0
        reader = _boot(_BOOT_B_MONO, wall_clock, db)
        try:
            with pytest.raises(KeyVerifyThrottled):
                reader.check(_SECRET)
        finally:
            reader.unbind_shared_db()
    finally:
        writer.unbind_shared_db()


def test_a_restart_expires_the_cooldown_on_wall_time(tmp_path: Path) -> None:
    """Red direction: once 61 wall seconds pass, a near-zero-origin boot admits.

    Paired with the refusal test, this distinguishes "honoured" from "stuck forever".
    """
    db = tmp_path / "expired.db"
    wall_state, wall_clock, writer = _wall_boot(db)
    try:
        _arm_cooldown(writer)
        wall_state["now"] += _KV_COOLDOWN + 1.0
        reader = _boot(_BOOT_B_MONO, wall_clock, db)
        try:
            reader.check(_SECRET)
        finally:
            reader.unbind_shared_db()
    finally:
        writer.unbind_shared_db()


def test_a_live_anonymous_window_survives_a_restart_with_a_later_origin(tmp_path: Path) -> None:
    """A reader whose origin is a window AHEAD must still read a 1s-old window as live."""
    db = tmp_path / "anon-live.db"
    wall_state, wall_clock, writer = _wall_boot(db)
    try:
        _spend_an_anonymous_window(writer)
        wall_state["now"] += 1.0
        reader = _boot(_BOOT_A_MONO + _WINDOW + 1.0, wall_clock, db)
        try:
            with pytest.raises(Throttled):
                reader.check_anon(_REMOTE)
        finally:
            reader.unbind_shared_db()
    finally:
        writer.unbind_shared_db()


def test_a_restart_reclaims_an_anonymous_window_after_wall_expiry(tmp_path: Path) -> None:
    """Quiet direction: a window 61 wall seconds old is fresh, even for a near-zero origin."""
    db = tmp_path / "anon-expired.db"
    wall_state, wall_clock, writer = _wall_boot(db)
    try:
        _spend_an_anonymous_window(writer)
        wall_state["now"] += _WINDOW + 1.0
        reader = _boot(_BOOT_B_MONO, wall_clock, db)
        try:
            reader.check_anon(_REMOTE)
        finally:
            reader.unbind_shared_db()
    finally:
        writer.unbind_shared_db()


def test_an_in_memory_cooldown_still_expires_on_the_injected_clock() -> None:
    """The hot path keeps one monotonic timeline: it arms and lapses on the injected clock."""
    state, clock = arrange_clock(start=_BOOT_A_MONO)
    throttle = Throttle(clock=clock)
    _arm_cooldown(throttle)
    with pytest.raises(KeyVerifyThrottled):
        throttle.check(_SECRET)
    state["now"] += _KV_COOLDOWN + 1.0
    throttle.check(_SECRET)


def test_a_reservation_expires_on_the_process_monotonic_timeline(tmp_path: Path) -> None:
    """A reserved batch is stamped monotonic: past its window the store decides again.

    Kills mutant: stamping the reservation with the wall clock. ``_consume_res``
    compares monotonic, so a wall stamp never expires and the paced ledger is bypassed.
    """
    db = tmp_path / "reservation.db"
    mono_state, clock = arrange_clock(start=_BOOT_A_MONO)
    _wall_state, wall_clock = arrange_clock(start=_WALL)
    throttle = Throttle(clock=clock, wall_clock=wall_clock, shared_db_path=db)
    try:
        throttle.check_anon(_REMOTE)
        granted = _stored_bucket(throttle, "anonymous", _REMOTE)[1]
        assert granted > 0, "the store never granted the first batch"
        mono_state["now"] += _WINDOW + 1.0
        throttle.check_anon(_REMOTE)
        after = _stored_bucket(throttle, "anonymous", _REMOTE)[1]
        assert after > granted, "the reservation outlived its window: the store never saw the request"
    finally:
        throttle.unbind_shared_db()


def _seed_key_expiry(db: Path, bucket_key: str, cooldown_until: object) -> None:
    """Write one key_verify expiry cell around the store, the way a corrupt writer would."""
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO coordination_throttle_buckets (kind, bucket_key, window_started, "
            "count, failures, cooldown_until, max_failures, touched_at) "
            "VALUES ('key_verify', ?, 0.0, 0, 0, ?, 0, 0.0)",
            (bucket_key, cooldown_until),
        )
        conn.commit()


def test_a_nan_cooldown_expiry_cools_instead_of_admitting(tmp_path: Path) -> None:
    """An expiry no finite clock can order fails CLOSED: unknown keeps the bucket cooling.

    A nan never round-trips through SQLite, so an uninterpretable cell is the only way to
    reach the compare; the door guard below stops a degenerate clock before it gets there.
    """
    db = tmp_path / "nan-expiry.db"
    ledger = CoordinationThrottleStore(db)
    try:
        _seed_key_expiry(db, "nan-expiry", "nan")
        cooling, until = ledger.check_key_bucket("nan-expiry", now=_WALL)
        assert cooling, f"an expiry of {until!r} admitted the request"
    finally:
        ledger.close()


def test_a_corrupt_key_cooldown_refuses_the_throttle_check_with_429(tmp_path: Path) -> None:
    """Kills M1, M2 (ValueError/500) and M3 (fail-open admits instead of 429)."""
    db = tmp_path / "corrupt-key.db"
    throttle = Throttle(shared_db_path=db)
    try:
        bucket_key = hashlib.sha256(_SECRET.encode("utf-8")).hexdigest()
        _seed_key_expiry(db, bucket_key, "not-a-number")
        with pytest.raises(KeyVerifyThrottled) as raised:
            throttle.check(_SECRET)
        assert (raised.value.status, raised.value.code) == (429, "key_verify_throttled")
    finally:
        throttle.unbind_shared_db()


_NON_FINITE_DOORS = [
    pytest.param(lambda throttle: throttle.check_anon(_REMOTE), id="anonymous-reservation"),
    pytest.param(lambda throttle: throttle.check(_SECRET), id="key-verify-check"),
    pytest.param(lambda throttle: throttle.record_failure(_SECRET), id="key-verify-record-failure"),
]


@pytest.mark.parametrize("door", _NON_FINITE_DOORS)
def test_a_non_finite_wall_clock_refuses_at_every_store_door(tmp_path: Path, door) -> None:
    """Each store-bound door reads the guarded clock, so none binds a non-finite stamp."""
    db = tmp_path / "nan-clock.db"
    throttle = Throttle(wall_clock=lambda: float("nan"), shared_db_path=db)
    try:
        with pytest.raises(ValueError, match="finite wall-epoch"):
            door(throttle)
        assert throttle.residence() == 0, "a non-finite reading minted a bucket"
    finally:
        throttle.unbind_shared_db()
