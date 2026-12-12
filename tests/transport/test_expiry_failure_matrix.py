"""The expiry failure matrix: a non-finite timestamp is dropped or loud, never immortal.

One freshness rule serves every consumer: NaN reads expired, Infinity never
expires to the RULE (a persisted door refuses it), a non-finite TTL never stores.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from contextlib import contextmanager
from typing import cast

import pytest

from crawlutron.orchestration.engine import seed_is_fresh
from crawlutron.storage.coordination_cookies import SharedCookieStore
from crawlutron.transport import freshness
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.cookie_jar import CookieJar, cookie_from
from crawlutron.transport.cookie_records import CookieRecord
from tests._cache_fixtures import entry_path, on_disk_bytes
from tests._clocks import clocked_cache
from tests._policy_factories import canonical, http_strategy_policy

NOW = 1000.0
EPS = 1e-9


@pytest.mark.parametrize(
    ("now", "expires", "expired"),
    [
        (NOW, NOW, True),  # the boundary is inclusive: an expiry AT now is stale
        (NOW, NOW + EPS, False),
        (NOW, NOW - EPS, True),
        (NOW, None, False),  # None is the documented never-expires
        (NOW, math.nan, True),  # unordered must read stale, never immortal
        (NOW, math.inf, False),  # infinity is a never-expiring instant
        (NOW, -math.inf, True),
    ],
)
def test_one_expiry_rule_over_the_whole_matrix(now: float, expires: float | None, expired: bool) -> None:
    assert freshness.is_expired(now, expires) is expired


@pytest.mark.parametrize(
    ("ttl", "stored"),
    [(math.inf, False), (math.nan, False), (0.0, False), (-1.0, False), (1.0, True)],
)
def test_a_ttl_admits_a_store_only_when_finite_and_positive(ttl: float, stored: bool) -> None:
    assert freshness.stores_for_ttl(ttl) is stored


@pytest.mark.parametrize(
    ("expires", "served"),
    [
        (math.nan, False),
        (math.inf, False),  # never-expiring to the RULE, so the persisted door must refuse it
        (-math.inf, False),
        ("NaN", False),  # a string expiry is unparseable, so it reads stale
        (True, False),  # bool is int, but an expiry is a timestamp, never a flag
        (None, True),  # None is the documented never-expires
    ],
)
def test_a_persisted_expiry_token_has_one_verdict(tmp_path, expires, served: bool) -> None:
    """The disk route is JSON text: dumps emits NaN/Infinity and loads re-admits them."""
    cache, _clock = clocked_cache(tmp_path / "matrix", default_ttl=60, clock_start=NOW)
    entry_path(cache, "k").write_text(json.dumps({"expires": expires, "cached_at": 1.0, "value": "v"}))
    assert (cache.get("k") == "v") is served


def test_the_expiry_instant_itself_is_expired_from_both_sides(tmp_path) -> None:
    cache, clock = clocked_cache(tmp_path / "boundary", default_ttl=10.0, clock_start=NOW)
    cache.set("k", "v")
    clock[0] = NOW + 10.0 - EPS
    assert cache.get("k") == "v"
    clock[0] = NOW + 10.0
    assert cache.get("k") is None


def test_a_nan_expiry_envelope_never_reads_as_a_fresh_seed(tmp_path) -> None:
    """NaN expiry beside an infinite cached_at: the seed re-crawls, it never skips forever."""
    cache, _clock = clocked_cache(tmp_path / "seed", default_ttl=60, clock_start=NOW)
    entry_path(cache, "k").write_text(json.dumps({"expires": math.nan, "cached_at": math.inf, "value": "v"}))
    assert cache.cached_at_of("k") is None


class _SeedCache:
    """The whole SeedCache protocol: one timestamp."""

    def __init__(self, cached_at: float) -> None:
        self._cached_at = cached_at

    def cached_at_of(self, key: str) -> float:
        return self._cached_at


@pytest.mark.parametrize(("cached_at", "fresh"), [(math.nan, False), (math.inf, True)])
def test_seed_freshness_compares_whatever_the_cache_door_returns(cached_at: float, fresh: bool) -> None:
    """The comparison is monotone (inf is permanently fresh), so finiteness is the door's job."""
    url = canonical("http://seed.test/page")
    assert (
        seed_is_fresh(url, "2024-01-01", _SeedCache(cached_at), http_strategy_policy(), settings=None)
        is fresh
    )


@pytest.mark.parametrize("ttl", [math.inf, math.nan])
def test_a_nonfinite_ttl_stores_nothing(tmp_path, ttl: float) -> None:
    cache, _clock = clocked_cache(tmp_path / "ttl", default_ttl=60, clock_start=NOW)
    cache.set("k", "v", ttl=ttl)
    assert cache.get("k") is None
    assert on_disk_bytes(cache) == 0


def test_a_nonfinite_default_ttl_stores_nothing(tmp_path) -> None:
    cache = ContentCache(tmp_path / "default", default_ttl=math.inf)
    cache.set("k", "v")
    assert cache.get("k") is None


async def test_a_nonfinite_ttl_stores_nothing_through_the_async_twin(tmp_path) -> None:
    """The async write has its own admission call: fixing one twin must not leave the other."""
    cache = ContentCache(tmp_path / "async", default_ttl=60)
    await cache.aset("k", "v", ttl=math.inf)
    assert await cache.aget("k") is None


def test_an_infinite_http_ttl_stores_no_validator() -> None:
    cache = HttpCache(ttl_seconds=math.inf)
    key = canonical("http://x.example/").raw
    cache.store(key, {"etag": '"v1"'})
    assert cache.conditional_headers(key) == {}


def _plant_envelope(cache, key: str, *, expires: object, cached_at: object) -> None:
    """One raw envelope on disk: the disk route is JSON text, not the finite write door."""
    entry_path(cache, key).write_text(json.dumps({"expires": expires, "cached_at": cached_at, "value": "v"}))


def test_a_huge_persisted_expiry_reads_stale_and_never_crashes(tmp_path) -> None:
    """Kills the mutant that removes the OverflowError guard around float(raw)."""
    cache, _clock = clocked_cache(tmp_path / "huge", default_ttl=60, clock_start=NOW)
    _plant_envelope(cache, "k", expires=10**400, cached_at=1.0)

    assert cache.get("k") is None
    assert cache.cached_at_of("k") is None
    assert cache.refusals.counts["expiry"] == 2
    assert cache.prune() == 1
    assert on_disk_bytes(cache) == 0


@pytest.mark.parametrize(
    "cached_at", [math.inf, -math.inf, math.nan, 10**400], ids=["inf", "-inf", "nan", "huge"]
)
def test_a_nonfinite_cached_at_is_refused_and_never_reads_as_a_fresh_seed(tmp_path, cached_at) -> None:
    """Kills the mutant that reduces the cached_at door to a type check: inf is permanently fresh."""
    cache, _clock = clocked_cache(tmp_path / "cached-at", default_ttl=60, clock_start=NOW)
    _plant_envelope(cache, "k", expires=NOW + 60, cached_at=cached_at)

    assert cache.cached_at_of("k") is None
    assert cache.refusals.counts["cached_at"] == 1
    assert cache.get("k") is None


def test_an_infinite_persisted_expiry_is_refused_and_pruned(tmp_path) -> None:
    """Kills the mutant that serves a non-finite expiry as a never-expiring instant."""
    cache, _clock = clocked_cache(tmp_path / "infinite", default_ttl=60, clock_start=NOW)
    _plant_envelope(cache, "k", expires=math.inf, cached_at=1.0)

    assert cache.get("k") is None
    assert cache.refusals.counts["expiry"] == 1
    assert cache.prune() == 1
    assert on_disk_bytes(cache) == 0


def test_each_refusal_reason_is_counted_and_logged_once(tmp_path, caplog) -> None:
    """Kills the mutant that logs every refusal: one line per reason, never the value."""
    cache, _clock = clocked_cache(tmp_path / "once", default_ttl=60, clock_start=NOW)
    _plant_envelope(cache, "huge", expires=10**400, cached_at=1.0)
    _plant_envelope(cache, "cached-at", expires=NOW + 60, cached_at=math.inf)
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            cache.get("huge")
            cache.get("cached-at")

    records = [r for r in caplog.records if r.getMessage() == "content_cache_record_refused"]
    assert sorted(r.__dict__["reason"] for r in records) == ["cached_at", "expiry"]
    assert cache.refusals.counts == {"expiry": 2, "cached_at": 2}
    assert all(10**400 not in r.__dict__.values() and math.inf not in r.__dict__.values() for r in records)


def test_the_refusal_ledger_is_per_instance(tmp_path) -> None:
    """Kills the mutant that counts in module state: a sibling cache stays zero."""
    corrupt, _ = clocked_cache(tmp_path / "corrupt", default_ttl=60, clock_start=NOW)
    clean, _ = clocked_cache(tmp_path / "clean", default_ttl=60, clock_start=NOW)
    _plant_envelope(corrupt, "k", expires=math.inf, cached_at=1.0)
    corrupt.get("k")

    assert corrupt.refusals.counts["expiry"] == 1
    assert clean.refusals.counts == {"expiry": 0, "cached_at": 0}


def _cookie_record(expires: float | None) -> CookieRecord:
    """One persisted record; expires is the field the header path converts."""
    return CookieRecord(
        value="v", domain="a.example", path="/", secure=False, expires=expires, host_only=True
    )


@contextmanager
def _jar_holding(tmp_path, expires: float):
    """A real store-backed jar whose one persisted record carries ``expires``;
    the store closes at exit so the connection ledger stays quiet."""
    store = SharedCookieStore(tmp_path / "coordination.db", encryption_key="test-cookie-key")
    store.merge("", "a.example", {"sid": json.dumps(_cookie_record(expires))})
    try:
        yield CookieJar(store=store)
    finally:
        store.close()


def test_a_nan_expiry_cookie_reads_expired_and_is_never_served(tmp_path) -> None:
    """Kills the mutant that compares ``expires <= now`` directly: NaN is unordered."""
    with _jar_holding(tmp_path, math.nan) as jar:
        assert jar.cookie_header_for(canonical("http://a.example/")) == ""


def test_an_infinite_expiry_cookie_soft_fails_to_a_session_cookie_and_is_counted(tmp_path, caplog) -> None:
    """Kills the mutant that keeps ``int(record["expires"])`` unguarded: inf crashes."""
    with _jar_holding(tmp_path, math.inf) as jar:
        with caplog.at_level(logging.WARNING):
            assert jar.cookie_header_for(canonical("http://a.example/")) == "sid=v"

        assert jar.rejected_records["expiry"] == 1
        assert jar.last_rejection == "expiry"
    record = next(r for r in caplog.records if r.getMessage() == "cookie_record_refused")
    assert record.__dict__["reason"] == "expiry"
    assert math.inf not in record.__dict__.values(), "the refusal echoed the value"


class _InterleavingCounts(dict[str, int]):
    """The jar's refusal counters, widened so both first readers meet before writing.

    A reader rendezvouses only while the jar lock is free: under the lock the
    sibling cannot arrive, so waiting there would deadlock the fixed code.
    """

    def __init__(self, counts: dict[str, int], lock: threading.Lock) -> None:
        super().__init__(counts)
        self._lock = lock
        self._rendezvous = threading.Barrier(2)
        self._thread = threading.local()
        self._armed = True

    def disarm(self) -> None:
        self._armed = False

    def __getitem__(self, key: str) -> int:
        value = dict.__getitem__(self, key)
        first = not getattr(self._thread, "read", False)
        self._thread.read = True
        if first and self._armed and not self._lock.locked():
            self._rendezvous.wait()
        return value


def test_two_threads_counting_one_refusal_lose_nothing(tmp_path) -> None:
    """Kills the mutant that increments the counters outside the jar lock."""
    with _jar_holding(tmp_path, math.inf) as jar:
        counts = _InterleavingCounts(jar.rejected_records, jar._deleted_lock)
        jar.rejected_records = counts
        url = canonical("http://a.example/")
        threads = [threading.Thread(target=jar.cookie_header_for, args=(url,)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        counts.disarm()
        assert jar.rejected_records["expiry"] == 2


def test_the_refusal_counters_are_per_instance(tmp_path) -> None:
    """Kills the mutant that counts in module state: a sibling jar stays zero."""
    (tmp_path / "clean").mkdir()
    with _jar_holding(tmp_path, math.inf) as corrupt, _jar_holding(tmp_path / "clean", 1234.0) as clean:
        corrupt.cookie_header_for(canonical("http://a.example/"))
        clean.cookie_header_for(canonical("http://a.example/"))

        assert corrupt.rejected_records["expiry"] == 1
        assert clean.rejected_records["expiry"] == 0
        assert clean.last_rejection is None


@pytest.mark.parametrize(
    "expires", [math.inf, math.nan, "not-a-time", 10**400], ids=["inf", "nan", "text", "huge"]
)
def test_a_hostile_expiry_soft_fails_with_a_named_reason(expires) -> None:
    """Kills the mutant that removes the guard: each shape crashed the stdlib int()."""
    refused: list[str] = []
    record = cast(CookieRecord, {**_cookie_record(None), "expires": expires})

    cookie = cookie_from("sid", record, on_refused=refused.append)

    assert cookie.expires is None
    assert cookie.discard is True
    assert refused == ["expiry"]


@pytest.mark.parametrize(("expires", "converted"), [(None, None), (1234.9, 1234)])
def test_a_finite_cookie_expiry_converts_to_the_stdlib_shape(expires, converted) -> None:
    cookie = cookie_from("sid", _cookie_record(expires))
    assert cookie.expires == converted
    assert cookie.discard is (expires is None)
