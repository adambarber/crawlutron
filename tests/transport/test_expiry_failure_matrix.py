"""The expiry failure matrix: a non-finite timestamp is dropped or loud, never immortal.

One freshness rule serves every consumer, so the matrix is pinned once here:
NaN reads expired, Infinity never expires, and a non-finite TTL refuses the store.
"""

from __future__ import annotations

import json
import math

import pytest

from crawlutron.orchestration.engine import seed_is_fresh
from crawlutron.storage.coordination_cookies import SharedCookieStore
from crawlutron.transport import freshness
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.cookie_jar import CookieJar, CookieRecord, cookie_from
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
        (math.inf, True),  # a never-expiring instant, not corruption to this rule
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
    assert seed_is_fresh(url, "2024-01-01", _SeedCache(cached_at), http_strategy_policy()) is fresh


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
    url = canonical("http://x.example/")
    cache.store(url, {"etag": '"v1"'})
    assert cache.conditional_headers(url) == {}


def _cookie_record(expires: float | None) -> CookieRecord:
    """One persisted record; expires is the field the header path converts."""
    return CookieRecord(
        value="v", domain="a.example", path="/", secure=False, expires=expires, host_only=True
    )


def _jar_holding(tmp_path, expires: float) -> CookieJar:
    """A real store-backed jar whose one persisted record carries ``expires``."""
    store = SharedCookieStore(tmp_path / "coordination.db", encryption_key="test-cookie-key")
    store.merge("", "a.example", {"sid": json.dumps(_cookie_record(expires))})
    return CookieJar(store=store)


@pytest.mark.parametrize(
    ("expires", "error", "named"), [(math.inf, OverflowError, "infinity"), (math.nan, ValueError, "NaN")]
)
def test_a_recorded_cookie_with_a_nonfinite_expiry_is_loud(tmp_path, expires, error, named) -> None:
    """Never a silent serve-forever: the stdlib conversion names the bad value."""
    with pytest.raises(error, match=named):
        _jar_holding(tmp_path, expires).cookie_header_for(canonical("http://a.example/"))


@pytest.mark.parametrize(("expires", "converted"), [(None, None), (1234.9, 1234)])
def test_a_finite_cookie_expiry_converts_to_the_stdlib_shape(expires, converted) -> None:
    cookie = cookie_from("sid", _cookie_record(expires))
    assert cookie.expires == converted
    assert cookie.discard is (expires is None)
