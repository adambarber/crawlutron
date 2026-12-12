"""Sitemap seeding: last-modified freshness per URL, the batch filter, and off-loop placement."""

from __future__ import annotations

from functools import partial

from crawlutron.admission.policy import read_policy
from crawlutron.orchestration.engine import fresh_seeds, parse_lastmod, seed_is_fresh
from crawlutron.transport.content_cache import ContentCache
from crawlutron.transport.content_cache_key import build_content_cache_key
from crawlutron.transport.request_profile import cookie_namespace_for, headers_for_strategy
from tests._assertions import install_to_thread_spy
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import canonical, crawl_policy


def _policy(extra=None, *, extraction=None):
    """The sitemap suite's policy, as a validated model.

    Seeding caches key off model fields, so one validated spelling serves
    both the key builder and the engine."""
    base = {"extraction": extraction} if extraction else {}
    return read_policy(crawl_policy(["HTTP_DECLARED_CRAWLER"], **{**base, **(extra or {})}))


def test_parse_lastmod_variants():
    assert parse_lastmod("2024-01-15") is not None
    assert parse_lastmod("2024-01-15T10:30:00Z") is not None
    assert parse_lastmod("Mon, 15 Jan 2024 10:30:00 GMT") is not None
    assert parse_lastmod("") is None
    assert parse_lastmod(None) is None
    assert parse_lastmod("not-a-date") is None


def _cache_with_fresh(tmp_path, url, lastmod, policy, *, namespace=""):
    """Seed the content cache so ``url`` is fresh as of ``lastmod``.

    The key must match what sitemap seeding looks up, so the caller passes the exact policy the engine
    derives; ``namespace`` keys the entry as the fetch path would.
    """
    cache = ContentCache(str(tmp_path), clock=lambda: 1_700_000_000.0)
    strategy = list(policy.strategies) or ["HTTP_DECLARED_CRAWLER"]
    target = canonical(url)
    key = build_content_cache_key(
        target,
        strategy[0],
        headers_for_strategy(strategy[0], read_policy(policy), target),
        policy.extraction,
        policy.css_selector,
        policy.xpath,
        cookie_namespace=namespace,
    )
    cache.set(key, {"html": "<html>cached</html>"})
    return cache


def test_seed_is_fresh(tmp_path):
    url = canonical("http://example.com/page")
    cache = _cache_with_fresh(tmp_path, url.raw, "2020-01-01T00:00:00Z", _policy())

    # Sitemap older than our cache -> cached copy is fresh -> skip
    assert seed_is_fresh(url, "2020-01-01T00:00:00Z", cache, _policy(), settings=None) is True
    # Sitemap newer than our cache -> stale -> fetch
    assert seed_is_fresh(url, "2025-01-01T00:00:00Z", cache, _policy(), settings=None) is False
    # No lastmod -> fetch
    assert seed_is_fresh(url, None, cache, _policy(), settings=None) is False
    # Not cached at all -> fetch
    not_cached = canonical("http://example.com/other")
    assert seed_is_fresh(not_cached, "2020-01-01T00:00:00Z", cache, _policy(), settings=None) is False


def test_seed_is_fresh_requires_cache():
    assert (
        seed_is_fresh(
            canonical("http://example.com/x"), "2020-01-01T00:00:00Z", None, _policy(), settings=None
        )
        is False
    )


_CRAWL_URL = "http://seed-batch.test/"


# The sitemap seed-batch policy: same chain, default extraction.
_POLICY_SEED_BATCH = partial(_policy, extraction="full")


class _RecordingCache:
    """SeedCache double that records every key the freshness path looks up."""

    def __init__(self):
        self.queries: list[str] = []

    def cached_at_of(self, key: str) -> float | None:
        self.queries.append(key)
        return None


def test_seed_is_fresh_namespaced_policy_hits_freshness(tmp_path):
    """A namespaced policy's stored entry is keyed WITH the namespace (as the
    fetch path does), so the freshness check must find it: a namespaced
    caller with a fresh cached copy skips the re-crawl."""
    policy = _policy({"request_profile": {"cookie_namespace": "tenant-a"}})
    url = canonical("http://example.com/page")
    cache = _cache_with_fresh(
        tmp_path,
        url.raw,
        "2020-01-01T00:00:00Z",
        policy,
        namespace=cookie_namespace_for(policy.request_profile),
    )
    assert seed_is_fresh(url, "2020-01-01T00:00:00Z", cache, policy, settings=None) is True


def test_seed_freshness_key_matches_fetch_path_key():
    """The freshness lookup must query the exact key the fetch path builds
    for the same policy+url+strategy -- the namespace included."""
    policy = _policy({"request_profile": {"cookie_namespace": "tenant-a"}})
    target = canonical("http://example.com/page")
    strategy = list(policy.strategies)[0]
    fetch_key = build_content_cache_key(
        target,
        strategy,
        headers_for_strategy(strategy, policy, target),
        policy.extraction,
        policy.css_selector,
        policy.xpath,
        cookie_namespace=cookie_namespace_for(policy.request_profile),
    )
    cache = _RecordingCache()
    seed_is_fresh(target, "2020-01-01T00:00:00Z", cache, policy, settings=None)
    assert cache.queries == [fetch_key]


def test_seed_freshness_key_holds_the_crawl_settings_user_agent(monkeypatch):
    """The freshness lookup keys with the crawl's OWN user agent, exactly as the fetch
    path builds it: an entry stored under the held agent is found, the cached-agent
    key is not."""
    from crawlutron.config.settings import CrawlerSettings

    monkeypatch.setenv("CRAWLUTRON_USER_AGENT", "cached-agent")
    policy = _policy({})
    target = canonical("http://example.com/held-agent")
    strategy = list(policy.strategies)[0]
    held = CrawlerSettings.from_mapping({"CRAWLUTRON_USER_AGENT": "held-agent"})
    held_key = build_content_cache_key(
        target,
        strategy,
        headers_for_strategy(strategy, policy, target, settings=held),
        policy.extraction,
        policy.css_selector,
        policy.xpath,
        cookie_namespace=cookie_namespace_for(policy.request_profile),
    )

    class _HeldKeyCache:
        """A cache holding one entry, stored under the held user agent's key."""

        def cached_at_of(self, key: str) -> float | None:
            return 2_000_000_000.0 if key == held_key else None

    assert seed_is_fresh(target, "2020-01-01T00:00:00Z", _HeldKeyCache(), policy, settings=held) is True
    assert seed_is_fresh(target, "2020-01-01T00:00:00Z", _HeldKeyCache(), policy, settings=None) is False


class TestFreshSeedBatch:
    def test_batch_matches_per_url_verdicts(self, tmp_path):
        """The batch helper returns exactly the URLs whose cached copy is
        fresh (the same verdicts the per-URL helper produced before )."""
        fresh = "http://seed-batch.test/fresh"
        stale = "http://seed-batch.test/stale"
        cache = _cache_with_fresh(tmp_path, fresh, "2020-01-01T00:00:00Z", _POLICY_SEED_BATCH())
        policy = _POLICY_SEED_BATCH()

        fresh_set = fresh_seeds(
            [(canonical(fresh), "2020-01-01T00:00:00Z"), (canonical(stale), "2025-01-01T00:00:00Z")],
            cache,
            read_policy(policy),
            settings=None,
        )
        assert {u.raw for u in fresh_set} == {fresh}

    def test_unreadable_or_missing_entries_fail_open(self, tmp_path, caplog):
        """An unreadable, missing, or expired entry is NOT fresh, so the seed is still crawled.

        Killer mutant: let ``cached_at_of`` raise through -- the batch aborts and the
        whole sitemap phase fails instead of re-crawling its seeds.
        """
        cache = _cache_with_fresh(tmp_path, "http://seed-batch.test/ok", "2020-01-01", _POLICY_SEED_BATCH())
        policy = _POLICY_SEED_BATCH()

        # An unadmittable loc ("" here) never reaches this helper any more: the resolve chokepoint drops it at
        # extraction, reported as skipped. Fail-open is still proven by the never-cached candidate below.
        fresh_set = fresh_seeds(
            [(canonical("http://seed-batch.test/never-cached"), "2020-01-01")],
            cache,
            read_policy(policy),
            settings=None,
        )
        assert fresh_set == set()

        # An expired entry: cached BEFORE the page's last modification, so it must be re-crawled.
        expired = fresh_seeds(
            [(canonical("http://seed-batch.test/ok"), "2030-01-01")],
            cache,
            read_policy(policy),
            settings=None,
        )
        assert expired == set(), "a stale cached copy was reported as fresh"

        class _UnreadableCache:
            """A cache whose read fails outright; freshness must re-crawl, not abort."""

            def cached_at_of(self, key: str) -> float | None:
                raise OSError("the cache file vanished")

        with caplog.at_level("WARNING", logger="crawlutron.orchestration.engine"):
            unreadable = fresh_seeds(
                [(canonical("http://seed-batch.test/ok"), "2020-01-01")],
                _UnreadableCache(),
                read_policy(policy),
                settings=None,
            )
        assert unreadable == set(), "a cache read error dropped the seed instead of re-crawling it"
        assert "seed_freshness_read_failed" in caplog.text, "the fail-open path was silent"


class TestSeedingIsOffLoop:
    async def test_freshness_filter_runs_in_a_worker_thread(self, monkeypatch, tmp_path):
        """The engine's sitemap seeding must offload the freshness batch via
        ``asyncio.to_thread`` rather than parsing envelopes on the loop."""
        from crawlutron.orchestration.engine import crawl_request

        seen = install_to_thread_spy(monkeypatch)
        fresh_url = "http://seed-batch.test/fresh"
        payload = {
            "url": _CRAWL_URL,
            "policy": crawl_policy(discovery={"sitemaps": True}, limits={"max_depth": 1}),
        }

        from crawlutron.admission.payload_helpers import payload_policy
        from crawlutron.admission.policy import PolicyTier
        from crawlutron.models.crawl_request import CrawlRequest

        derived = payload_policy(CrawlRequest.model_validate(payload), PolicyTier.model_defaults())
        cache = _cache_with_fresh(tmp_path, fresh_url, "2020-01-01T00:00:00Z", derived)
        fetched: list[str] = []

        # The fresh-seed sitemap body is named, not inlined in a three-branch fetcher: what this test is about
        # is which URLs get fetched at all.
        fresh_sitemap = (
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            f"<url><loc>{fresh_url}</loc><lastmod>2020-01-01T00:00:00Z</lastmod></url>"
            "</urlset>"
        )
        _allow_all = (200, "User-agent: *\nAllow: /\n", "text/plain")
        _seeds = (200, fresh_sitemap, "application/xml")
        _page = (200, b"<html><body>page</body></html>", "text/html")
        fetcher = FetcherDouble(
            lambda url, _sent_headers, *_: (
                _allow_all if url.raw.endswith("/robots.txt") else _seeds if "sitemap" in url.raw else _page
            ),
            fetched,
        )

        await crawl_request(payload, http_fetcher=fetcher, content_cache=cache)

        assert "fresh_seeds" in seen, "freshness filtering was not offloaded off the loop"
        # The fresh seed was skipped: only robots.txt, the sitemap and the crawled origin were fetched --
        # never the cached page itself.
        assert fresh_url not in fetched
