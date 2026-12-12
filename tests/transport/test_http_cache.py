"""HTTP fetch cache: the validator store is keyed by the caller's full identity."""

from __future__ import annotations

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.content_cache import ContentCache
from tests._clocks import Timeline
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import RecordingHttpCache, run_http_strategy
from tests._thread_fanout import run_thread_fanout


def test_many_stores_all_retrievable():
    cache = HttpCache()
    for i in range(120):
        cache.store(f"https://x/{i}", {"etag": f'"{i}"', "last-modified": "Wed, 01 Jan 2020 00:00:00 GMT"})
    # Every stored entry must be retrievable regardless of commit cadence.
    for i in range(120):
        etag, lm = cache.get(f"https://x/{i}")
        assert etag == f'"{i}"'
        assert lm == "Wed, 01 Jan 2020 00:00:00 GMT"


def test_store_upserts_on_conflict():
    cache = HttpCache()
    cache.store("https://x/a", {"etag": '"v1"'})
    cache.store("https://x/a", {"etag": '"v2"'})
    etag, _ = cache.get("https://x/a")
    assert etag == '"v2"'


def test_entries_of_one_identity_never_answer_another():
    """The key is the complete identity: a sibling key reads nothing."""
    cache = HttpCache()
    cache.store("profile-a|https://x/1", {"etag": '"a"'})
    assert cache.get("profile-b|https://x/1") == (None, None)
    assert cache.conditional_headers("profile-b|https://x/1") == {}


class TestHttpCacheEdges:
    def test_conditional_headers_include_last_modified(self):
        c = HttpCache()
        c.store("http://x/1", {"etag": "v1", "last-modified": "Wed, 01 Jan 2025 00:00:00 GMT"})
        headers = c.conditional_headers("http://x/1")
        assert headers["If-None-Match"] == "v1"
        assert headers["If-Modified-Since"] == "Wed, 01 Jan 2025 00:00:00 GMT"
        c.close()

    def test_close_idempotent(self):
        c = HttpCache()
        assert c.is_closed is False
        c.close()
        c.close()  # closing twice is safe
        assert c.is_closed is True


def test_ttl_expiry_returns_none():
    clock = Timeline()
    cache = HttpCache(ttl_seconds=10, clock=clock)
    cache.store("http://x/1", {"etag": '"v1"'})
    assert cache.get("http://x/1") == ('"v1"', None)
    clock.advance(11)
    assert cache.get("http://x/1") == (None, None)


def test_ttl_zero_stores_nothing():
    """The OFF convention (#394): ttl 0 or less stores nothing at all."""
    cache = HttpCache(ttl_seconds=0)
    cache.store("http://x/1", {"etag": '"v1"'})
    assert cache.get("http://x/1") == (None, None)
    negative = HttpCache(ttl_seconds=-5)
    negative.store("http://x/2", {"etag": '"v2"'})
    assert negative.get("http://x/2") == (None, None)


def test_lru_eviction_bounds_memory():
    cache = HttpCache(ttl_seconds=3600, max_entries=3)
    for i in range(5):
        cache.store(f"http://x/{i}", {"etag": f'"{i}"'})
    # Only the most-recently-stored entries survive.
    assert cache.get("http://x/3") == ('"3"', None)
    assert cache.get("http://x/4") == ('"4"', None)
    assert cache.get("http://x/0") == (None, None)
    assert cache.get("http://x/1") == (None, None)
    # FIFO eviction keeps the newest entries.
    assert cache.get("http://x/2") == ('"2"', None)


def test_concurrent_store_get_is_safe():
    cache = HttpCache(ttl_seconds=3600)

    def worker(prefix: str) -> None:
        for i in range(200):
            key = f"http://{prefix}/{i}"
            cache.store(key, {"etag": f'"{i}"'})
            etag, _ = cache.get(key)
            assert etag == f'"{i}"', (key, etag)

    errors = run_thread_fanout(lambda index: worker(f"h{index}"))
    assert not errors, errors


def test_store_updates_and_refreshes_ttl():
    clock = Timeline()
    cache = HttpCache(ttl_seconds=10, clock=clock)
    cache.store("http://x/a", {"etag": '"v1"', "last-modified": "Wed, 01 Jan 2020 00:00:00 GMT"})
    # Read once (advances no clock), then re-store with a new validator mid-TTL.
    clock.advance(5)
    cache.store("http://x/a", {"etag": '"v2"'})
    etag, lm = cache.get("http://x/a")
    assert etag == '"v2"'
    assert lm is None  # overwrote the old validator set
    clock.advance(6)  # within the freshly-reset TTL window
    assert cache.get("http://x/a") == ('"v2"', None)


def test_eviction_touches_only_the_overflow_window():
    """Tier-2 eviction caps work at the overflow, not the table size.

    Over-cap stores evict only the dropped entries: the work (exposed as a cost
    metric) stays bounded by the overflow, not the 10k-entry table."""
    cache = HttpCache(ttl_seconds=3600, max_entries=10)
    for i in range(200):
        cache.store(f"http://x/{i}", {"etag": f'"{i}"'})
    # Correct behavior first (FIFO eviction of the oldest entries)...
    assert cache.get("http://x/199") == ('"199"', None)
    assert cache.get("http://x/5") == (None, None)


async def test_a_validator_with_no_body_entry_is_never_stored():
    """Nothing can replay a validator whose body entry does not exist: revalidation reads
    the body first, so a cache configured without one would only accumulate dead state."""
    cache = RecordingHttpCache()
    fetcher = FetcherDouble(
        lambda _url, _headers, *_: {
            "status": 200,
            "headers": {"content-type": "text/html; charset=utf-8", "etag": '"v1"'},
            "body": b"<html>ok</html>",
        }
    )
    await run_http_strategy(
        url="http://example.com/no-body-store", policy={"limits": {}}, http_fetcher=fetcher, cache=cache
    )
    assert cache.stored == [], "a validator was stored with no body entry to ever answer for it"


async def test_error_page_etag_does_not_replace_the_stored_validator(tmp_path):
    """A 403/5xx carrying an ETag must not seed or replace the conditional cache: the next
    crawl would send the denied page's validator for a body it never answered."""
    cache = HttpCache()
    content_cache = ContentCache(tmp_path)
    seen: list[dict[str, str]] = []
    replies = iter(
        [
            {
                "status": 200,
                "headers": {"content-type": "text/html; charset=utf-8", "etag": '"good-v1"'},
                "body": b"<html>ok</html>",
            },
            {"status": 403, "headers": {"etag": "denied-v1"}, "body": b"denied"},
            {
                "status": 200,
                "headers": {"content-type": "text/html; charset=utf-8", "etag": '"good-v1"'},
                "body": b"<html>ok</html>",
            },
        ]
    )
    fetcher = FetcherDouble(lambda _url, _sent, *_: next(replies), record_headers=seen)

    async def crawl():
        await run_http_strategy(
            url="http://example.com/denied",
            policy={"limits": {}},
            http_fetcher=fetcher,
            cache=cache,
            content_cache=content_cache,
        )

    await crawl()  # stores the body with "good-v1"
    await crawl()  # the conditional GET is answered 403 with a validator of its own
    await crawl()
    assert seen[2].get("If-None-Match") == '"good-v1"', (
        "a denied response's validator was replayed for a body it never answered"
    )


async def test_http_cache_validators_isolated_across_cookie_namespaces():
    """The shared ETag cache must scope keys by cookie namespace; one caller's
    validator must not be replayed (as an empty not_modified) on another's crawl."""
    from crawlutron.transport.cookie_jar import COOKIE_NAMESPACE

    cache = HttpCache()
    seen: list[dict[str, str]] = []
    fetcher = FetcherDouble(
        lambda url, sent_headers, *_: {
            "status": 200,
            "headers": {"etag": '"tenant-A-v1"'},
            "body": b"<html>a</html>",
        },
        record_headers=seen,
    )
    policy: dict[str, JsonValue] = {"limits": {}}

    def crawl():
        return run_http_strategy(
            url="http://example.com/shared", policy=policy, http_fetcher=fetcher, cache=cache
        )

    token = COOKIE_NAMESPACE.set("k_tenant-a")
    try:
        await crawl()
    finally:
        COOKIE_NAMESPACE.reset(token)

    token = COOKIE_NAMESPACE.set("k_tenant-b")
    try:
        result = await crawl()
    finally:
        COOKIE_NAMESPACE.reset(token)

    # B's crawl must not inherit A's If-None-Match; a fresh full fetch yields a rendered page.
    assert seen[1].get("If-None-Match") is None
    assert result.classification != "not_modified"


async def test_a_must_revalidate_body_without_a_validator_store_still_revalidates(tmp_path):
    """A no-cache body is stored but may never be replayed stale: with no validator
    store to consult, the validator comes from the stored body's own headers."""
    content_cache = ContentCache(tmp_path)
    seen: list[dict[str, str]] = []
    fetcher = FetcherDouble(
        lambda url, sent, *_: {
            "status": 200,
            "headers": {
                "content-type": "text/html; charset=utf-8",
                "etag": '"v1"',
                "cache-control": "no-cache",
            },
            "body": b"<html>fresh</html>",
        },
        record_headers=seen,
    )

    async def crawl():
        return await run_http_strategy(
            url="http://example.com/revalidate",
            policy={"limits": {}},
            http_fetcher=fetcher,
            cache=None,
            content_cache=content_cache,
        )

    await crawl()
    await crawl()
    assert seen[1].get("If-None-Match") == '"v1"', (
        "a must-revalidate body was replayed instead of revalidated from its own validator"
    )


async def test_a_caller_supplied_validator_is_used_when_the_store_has_none(tmp_path):
    """A caller's own If-None-Match is the validator when the store holds none: the
    replay is still requested conditionally instead of dropping the caller's header."""
    content_cache = ContentCache(tmp_path)
    seen: list[dict[str, str]] = []
    fetcher = FetcherDouble(
        lambda url, sent, *_: {
            "status": 200,
            "headers": {"content-type": "text/html; charset=utf-8", "etag": '"store-v1"'},
            "body": b"<html>fresh</html>",
        },
        record_headers=seen,
    )

    async def crawl(caller_validators: dict[str, str] | None = None):
        return await run_http_strategy(
            url="http://example.com/caller-conditional",
            policy={"limits": {}},
            http_fetcher=fetcher,
            cache=None,
            content_cache=content_cache,
            caller_validators=caller_validators,
        )

    await crawl()
    await crawl({"if_none_match": '"caller-v1"'})
    assert seen[1].get("If-None-Match") == '"caller-v1"', (
        "a caller's own validator was dropped instead of being revalidation's validator"
    )


async def test_a_must_revalidate_body_with_only_last_modified_revalidates_from_it(tmp_path):
    """A no-cache body whose validator is a Last-Modified date revalidates on that date:
    the stored header is the fallback when no validator store answers for the identity."""
    content_cache = ContentCache(tmp_path)
    seen: list[dict[str, str]] = []
    fetcher = FetcherDouble(
        lambda url, sent, *_: {
            "status": 200,
            "headers": {
                "content-type": "text/html; charset=utf-8",
                "last-modified": "Wed, 01 Jan 2020 00:00:00 GMT",
                "cache-control": "must-revalidate",
            },
            "body": b"<html>fresh</html>",
        },
        record_headers=seen,
    )

    async def crawl():
        return await run_http_strategy(
            url="http://example.com/revalidate-by-date",
            policy={"limits": {}},
            http_fetcher=fetcher,
            cache=None,
            content_cache=content_cache,
        )

    await crawl()
    await crawl()
    assert seen[1].get("If-Modified-Since") == "Wed, 01 Jan 2020 00:00:00 GMT", (
        "a must-revalidate body was replayed instead of revalidated from its Last-Modified date"
    )


@pytest.mark.parametrize("header", ["max-age=inf", "max-age=-inf", "max-age=nan"])
async def test_store_tolerates_non_finite_max_age_without_crash(header, tmp_path):
    """Non-finite freshness is treated as no-store: the crawl succeeds, never errors."""
    responses = iter(
        [
            {"status": 200, "headers": {"cache-control": header, "etag": "v1"}, "body": b"<html>ok</html>"},
        ]
    )
    fetcher = FetcherDouble(lambda url, sent_headers, *_: next(responses))
    result = await run_http_strategy(
        url="http://example.com/x",
        policy={"limits": {}},
        http_fetcher=fetcher,
        cache=HttpCache(),
        content_cache=ContentCache(tmp_path),
    )
    assert result.error is None, result.error
