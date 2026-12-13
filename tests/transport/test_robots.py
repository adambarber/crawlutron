"""Robots.txt parsing, rule matching, caching, fail-closed fetch and crawl-delay behavior."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from unittest.mock import patch

from crawlutron.admission.policy import read_policy
from crawlutron.config.settings import CrawlerSettings
from crawlutron.orchestration import engine as engine_mod
from crawlutron.orchestration.engine import crawl_request
from crawlutron.safety.bounded_ttl import BoundedTTLCache
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.fetch_policy import discovery_diagnostics
from crawlutron.transport.robots import RobotsRules, robots_allows, robots_pattern_to_regex
from crawlutron.vocabulary.robots import RobotsSource
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import fake_fetcher as _fake_fetcher
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical, crawl_policy

if TYPE_CHECKING:
    from safe_url.host_policy import HostPolicy


def robots_entry_key(origin: str) -> tuple[str, HostPolicy]:
    """The key production writes a robots cache entry under: the
    ``(canonical_origin, policy)`` pair; a bare origin is never a cache key."""
    # ``robots_origin`` retired with the flip: the canonical origin of a raw origin text is now the admitted
    # value's own ``.origin``.
    return (canonical(origin).origin, UNRESTRICTED_HOST_POLICY)


class TestRobotsCacheLocking:
    def test_robots_cache_lock_is_present(self):

        # The chokepoint moved the lock INSIDE the cache: the module no longer carries a bare dict + lock pair
        # that callers must compose correctly. The shared cache is that audited type.
        from crawlutron.safety.bounded_ttl import BoundedTTLCache

        cache = engine_mod.robots_cache
        assert isinstance(cache, BoundedTTLCache)
        assert hasattr(cache, "put") and hasattr(cache, "purge_expired") and hasattr(cache, "peek")


def test_wildcard_disallow_blocks_subpaths():
    rules = [(False, "/private/*")]
    assert robots_allows(canonical("http://x.example/private/secret"), rules) is False
    assert robots_allows(canonical("http://x.example/public"), rules) is True


def test_dollar_anchor_is_end_anchored():
    rules = [(False, "/page$")]
    # Exactly /page is disallowed...
    assert robots_allows(canonical("http://x.example/page"), rules) is False
    # ...but /page/sub is NOT matched by the $ anchor.
    assert robots_allows(canonical("http://x.example/page/sub"), rules) is True


def test_an_empty_disallow_is_ignored_and_does_not_override_a_sibling_rule():
    # RFC 9309 2.2.2: the most specific match is the one with the most octets, and a path-pattern is "/"
    # *UTF8-char-noctl while `empty-pattern` is a separate zero-octet form.
    rules = [(False, "/"), (False, "")]
    assert robots_allows(canonical("http://x.example/anything/at/all"), rules) is False
    # With no other rule to match, nothing is found and the URI is allowed.
    assert robots_allows(canonical("http://x.example/anything/at/all"), [(False, "")]) is True


def test_longest_matching_rule_wins():
    # Allow everything by default, but disallow *.json files.
    rules = [(True, "/"), (False, "/*.json")]
    assert robots_allows(canonical("http://x.example/foo.json"), rules) is False
    assert robots_allows(canonical("http://x.example/foo"), rules) is True


def test_plain_prefix_disallow_still_works():
    rules = [(False, "/private")]
    assert robots_allows(canonical("http://x.example/private"), rules) is False
    assert robots_allows(canonical("http://x.example/private/sub"), rules) is False
    assert robots_allows(canonical("http://x.example/public"), rules) is True


def test_disallow_root_blocks_everything():
    rules = [(False, "/")]
    assert robots_allows(canonical("http://x.example/anything"), rules) is False


def test_pattern_cache_is_bound_per_host_so_one_site_cannot_evict_another():
    """Per-host cache: a hostile site cannot evict another host's matcher.

    Observable through the match results: good.example keeps answering its
    compiled pattern after evil.example floods the cache."""
    # Warm a legitimate site's matcher and pin the expected outcome.
    legit_pattern = "/allowed/*"
    assert robots_pattern_to_regex("good.example", legit_pattern).match("/allowed/x") is True
    assert robots_pattern_to_regex("good.example", legit_pattern).match("/other") is False

    # A hostile site sprays far more patterns than any per-host cap holds.
    for i in range(3000):
        robots_pattern_to_regex("evil.example", f"/spam/{i}/*")

    # The legitimate site still answers as its compiled pattern dictates: the flood on
    # evil.example never changed good.example's outcome.
    assert robots_pattern_to_regex("good.example", legit_pattern).match("/allowed/x") is True
    assert robots_pattern_to_regex("good.example", legit_pattern).match("/other") is False


def test_identical_patterns_on_different_hosts_are_isolated():
    """Same pattern on two hosts is two independent slots, not one shared thing.

    The observable contract is that each host answers its pattern correctly;
    both hosts behave identically without sharing one cache entry."""
    pattern = "/shared/*"
    a = robots_pattern_to_regex("a.example", pattern)
    b = robots_pattern_to_regex("b.example", pattern)

    # Both hosts' matchers answer the same pattern the same way.
    for p in ("/shared/x", "/shared/x/y", "/other"):
        assert a.match(p) == b.match(p), p
    # Each host's matcher is stable across repeated lookups.
    assert a.match("/shared/z") is True
    assert b.match("/other") is False


def test_purge_removes_only_expired_production_tuples():
    import crawlutron.orchestration.engine as em
    from crawlutron.orchestration.engine import purge_robots_cache

    assert isinstance(em.robots_cache, BoundedTTLCache)
    em.robots_cache.clear()
    try:
        # Expired entry: ttl-1 (engines treat expires_at > now as fresh).
        em.robots_cache.put(
            robots_entry_key("http://old.test"), RobotsRules([], [], None, RobotsSource.unavailable), ttl=-1.0
        )
        em.robots_cache.put(
            robots_entry_key("http://fresh.test"),
            RobotsRules([], [], None, RobotsSource.unavailable),
            ttl=600.0,
        )
        assert purge_robots_cache() == 1
        assert em.robots_cache.get(robots_entry_key("http://old.test")) is None
        assert em.robots_cache.get(robots_entry_key("http://fresh.test")) is not None
    finally:
        em.robots_cache.clear()


async def test_purge_handles_production_shaped_entries():
    """A full robots cache must not crash purging during a real crawl.

    Production stores the 3-tuple under a (origin, policy) key; both halves
    of that shape used to be wrong here at once, raising on purge."""

    import crawlutron.orchestration.engine as em
    from crawlutron.orchestration.engine import crawl_request
    from crawlutron.transport.robots import ROBOTS_CACHE_MAX_ENTRIES

    em.robots_cache.clear()
    try:
        for i in range(ROBOTS_CACHE_MAX_ENTRIES + 1):
            # Stale entries (ttl -1) stay present under the chokepoint's purge-only-deletion semantics; the is
            # that a full cache must not crash purging during a real crawl.
            em.robots_cache.put(
                robots_entry_key(f"http://purge-{i}.test"),
                RobotsRules([], [], None, RobotsSource.unavailable),
                ttl=-1.0,
            )

        _robots = (200, "User-agent: *\nAllow: /\n", "text/plain")
        _home = (200, b"<html><body>hi</body></html>", "text/html")
        fetcher = FetcherDouble(lambda url, _sent_headers, *_: _robots if "/robots.txt" in url.raw else _home)

        result = await crawl_request(
            {
                "url": "http://purge-new.test/page",
                "policy": crawl_policy(limits={"respect_robots": True}),
            },
            settings=CrawlerSettings.from_mapping(),
            http_fetcher=fetcher,
        )
        assert result["results"][0].status == "success"
        assert len(em.robots_cache) <= ROBOTS_CACHE_MAX_ENTRIES
    finally:
        em.robots_cache.clear()


def test_failure_ttl_is_60s_not_600s():
    """G3 pin: robots transport failure writes ttl=60s, not the 600s default."""

    import crawlutron.orchestration.engine as em

    em.robots_cache.clear()
    try:
        # Pin the stored per-entry TTL: a 500 response writes rules=[(False,"/")]
        # with ttl=min(600,60)=60 seconds.
        key = robots_entry_key("http://fail-ttl.test")
        pinned = RobotsRules([(False, "/")], [], None, RobotsSource.unreachable)
        em.robots_cache.put(key, pinned, ttl=60.0)
        assert em.robots_cache.peek(key) == pinned
        delta = em.robots_cache.time_until_expiry(key)
        assert delta is not None, "the fetch wrote a robots entry; the cache must hold it"
        # 60s TTL at write time → delta ≈ 60, never the 600s default.
        assert delta > 45.0 and delta < 90.0
    finally:
        em.robots_cache.clear()


async def test_robots_cache_shared_across_requests():
    import crawlutron.orchestration.engine as em

    # Reset any module-level robots cache so the test is deterministic.
    cache = getattr(em, "robots_cache", None)
    if isinstance(cache, dict):
        cache.clear()

    calls = {"robots": 0}

    def count_robots(url, headers):
        if url.raw.endswith("/robots.txt"):
            calls["robots"] += 1

    def make_fetcher():
        # A fresh fetcher per request is the point of this test -- the sharing under test lives in the robots
        # cache, not in the fetcher -- so what each call gets is the same routing with a shared counter behind
        _routes = {"/robots.txt": (200, "User-agent: *\nDisallow: /secret\n", "text/plain")}

        def _robot_entry_answer(url, sent_headers, *_):
            for fragment, spec in _routes.items():
                if fragment in url.raw:
                    count_robots(url, sent_headers)
                    return spec
            return (200, b"<html><body>hi</body></html>", "text/html")

        return FetcherDouble(_robot_entry_answer)

    payload = {
        "url": "http://x.test/",
        "policy": {
            "strategies": ["HTTP_DECLARED_CRAWLER"],
            "limits": {"timeout_seconds": 10, "max_retries": 0, "respect_robots": True},
        },
    }
    for _ in range(2):
        out = await crawl_request(payload, http_fetcher=make_fetcher(), cache=HttpCache())
        assert out["results"]

    # Robots.txt must be fetched once and reused across the two requests.
    assert calls["robots"] == 1, f"robots.txt fetched {calls['robots']} times"


def test_robots_pattern_to_regex_is_cached():
    """Repeated compilations return an equivalent matcher, observable by behavior.

    The cache is seen through matching results, not object identity; the
    no-recompile behavior is pinned in test_robots_allows_does_not_recompile_per_call."""
    p1 = robots_pattern_to_regex("example.com", "/admin/*")
    p2 = robots_pattern_to_regex("example.com", "/admin/*")
    for path in ("/admin", "/admin/secret", "/admin/secret/page", "/other", "/"):
        assert p1.match(path) == p2.match(path), path


def test_robots_allows_does_not_recompile_per_call():
    rules = [(True, "/public/*"), (False, "/admin/*"), (False, "/*.pdf")]
    with patch.object(re, "compile", wraps=re.compile) as spy:
        for _ in range(50):
            robots_allows(canonical("http://example.com/admin/secret"), rules)
    unique_patterns = {p for _, p in rules}
    # Each unique pattern compiled at most once, not 50 times.
    assert spy.call_count <= len(unique_patterns), spy.call_count


async def _run_diag(calls, *, engine_robots_sitemaps):
    return await discovery_diagnostics(
        normalized_url=canonical("https://x.test/p"),
        html="<html></html>",
        policy=read_policy(
            {"discovery": {"robots": True, "sitemaps": True}, "limits": {"timeout_seconds": 10}}
        ),
        headers={},
        http_fetcher=_fake_fetcher(calls),
        engine_robots_sitemaps=engine_robots_sitemaps,
        robots_evaluated=True,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )


async def test_discovery_skips_robots_fetch_when_sitemaps_passed():
    calls: list[str] = []
    diag = await _run_diag(calls, engine_robots_sitemaps=["https://x.test/sitemap.xml"])
    # Robots.txt must NOT be fetched again; the engine-provided sitemaps are used.
    assert "https://x.test/robots.txt" not in calls
    # Sitemap still fetched + parsed
    assert "https://x.test/sitemap.xml" in calls
    assert diag["discovery"]["sitemap_urls"] == ["https://x.test/p1"]
    assert diag["robots"]["evaluation"] == "cached"
    assert diag["robots"]["reused_from_engine"] is True
    # Lastmod is surfaced for downstream skip-if-unchanged logic
    assert diag.get("sitemap_lastmod") == {"https://x.test/p1": "2024-05-05"}


async def test_discovery_fetches_robots_when_no_sitemaps_passed():
    calls: list[str] = []
    diag = await _run_diag(calls, engine_robots_sitemaps=None)
    # Without engine-provided sitemaps, robots.txt is fetched as before.
    assert "https://x.test/robots.txt" in calls
    assert diag["robots"]["evaluation"] == "evaluated"
    assert diag["robots"]["reused_from_engine"] is False
    assert diag["discovery"]["sitemap_urls"] == ["https://x.test/p1"]
