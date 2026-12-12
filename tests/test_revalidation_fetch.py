"""The revalidation path must fetch exactly once: a cached entry revalidates with a
conditional GET, and a 200 answer must be used and stored -- the code once fell
through to a second unconditional fetch (double load for one crawl).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport.cache import HttpCache
from crawlutron.transport.content_cache import ContentCache
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble, make_fetch
from tests._fetcher_factories import run_http_strategy

if TYPE_CHECKING:
    from crawlutron.models.crawl_result import EngineCrawlResult


class _CountingFetcher:
    """A fetcher that counts calls and always returns a fresh 200, standing in for the
    network only -- the strategy runs for real. The 200 is its own method so a scripted
    subclass overrides WHICH response, not the shared bookkeeping that can drift.
    """

    etag = "v1"
    body = b"<html><body>content</body></html>"

    def __init__(self) -> None:
        self.calls = 0
        self.header_sets: list[dict[str, str]] = []

    async def __call__(
        self, url: NormalizedUrl, headers: dict[str, str], timeout_seconds: float, max_content_length: int = 0
    ) -> HttpFetchResult:
        self.calls += 1
        self.header_sets.append(dict(headers))
        return self._response(url)

    def _response(self, url):
        return make_fetch(
            status=200,
            url=url,
            final_url=url,
            headers={"content-type": "text/html; charset=utf-8", "etag": self.etag},
            body=self.body,
        )


class TestRevalidationFetchesOnce:
    def _policy(self):
        return {
            "request_profile": {},
            "headers": {},
            "limits": {"timeout_seconds": 10, "max_retries": 0, "max_discovered_links": 50},
        }

    async def _run_crawl(self, url, fetcher, cache, content_cache):
        """Run one strategy pass and pin the success verdict: every test re-crawls
        the same way, and a non-200 is a fixture bug no individual test should forgive."""
        result = await run_http_strategy(
            url=url, policy=self._policy(), http_fetcher=fetcher, cache=cache, content_cache=content_cache
        )
        assert result.status == "success"
        return result

    async def test_validator_hit_with_200_origin_does_not_refetch(self, tmp_path):
        fetcher = _CountingFetcher()
        url = "http://example.com/etagged"
        cache = HttpCache()
        content_cache = ContentCache(cache_dir=str(tmp_path / "cc"), default_ttl=3600)

        # First crawl: no cache entry yet, one fetch, stores it with its etag.
        await self._run_crawl(url, fetcher, cache, content_cache)
        assert fetcher.calls == 1, fetcher.calls

        # Second crawl: cache hit with a validator.
        await self._run_crawl(url, fetcher, cache, content_cache)
        assert fetcher.calls == 2, f"expected one fetch for the revalidation, got {fetcher.calls - 1}"
        # The second fetch must be the conditional one, not an unconditional repeat.
        assert fetcher.header_sets[1].get("If-None-Match") == "v1"

    async def test_origin_fresh_200_is_stored_and_later_304s_serve_it(self, tmp_path):
        """The revalidated 200 must LAND IN THE CACHE, not just be used: the double-fetch
        fix briefly misread ``content_hit`` as "response in hand", skipping the store, so
        later 304s served stale forever -- only which body a 304 serves discriminates.
        """

        class _ScriptedFetcher(_CountingFetcher):
            """A fresh 200 until the third call, then a permanent 304. ``body`` is an instance
            attribute the test rewrites between crawls -- that rewrite is how stale-versus-
            stored is set up, so the response shape is inherited.
            """

            def __init__(self) -> None:
                super().__init__()
                self.body = b"<html><body>FRESH-BODY</body></html>"

            def _response(self, url):
                if self.calls >= 3:  # origin reports unchanged from crawl 3 on
                    return make_fetch(
                        status=304, url=url, final_url=url, headers={"etag": self.etag}, body=b""
                    )
                return super()._response(url)

        fetcher = _ScriptedFetcher()
        url = "http://example.com/etagged-then-stored"
        cache = HttpCache()
        content_cache = ContentCache(cache_dir=str(tmp_path / "cc"), default_ttl=3600)

        fetcher.body = b"<html><body>ORIGINAL-BODY</body></html>"
        await self._run_crawl(url, fetcher, cache, content_cache)  # crawl 1: stores ORIGINAL
        fetcher.calls = 0
        fetcher.body = b"<html><body>FRESH-BODY</body></html>"
        second = await self._run_crawl(url, fetcher, cache, content_cache)  # crawl 2: conditional 200
        assert "FRESH-BODY" in second.text or "FRESH-BODY" in second.markdown
        assert fetcher.calls == 1

        third = await self._run_crawl(url, fetcher, cache, content_cache)  # crawl 3: serves the fresh body
        body = third.text or third.markdown or ""
        assert "FRESH-BODY" in body, (
            "a later 200 served the stale pre-revalidation body: the revalidated 200 was never stored"
        )
        assert fetcher.calls == 2  # one conditional GET per crawl, as designed


async def test_a_refresh_that_cannot_be_stored_does_not_advance_the_validator(tmp_path):
    """A validator must describe the body it answers a 304 for. A fresh 200 the content
    cache refuses to keep must not replace the stored validator: the next 304 would then
    replay the OLD body under the NEW validator (the replay family of #1779).
    """
    url = "http://example.com/unstorable-refresh"
    cache = HttpCache()
    content_cache = ContentCache(cache_dir=str(tmp_path / "cc"), default_ttl=3600)
    seen: list[dict[str, str]] = []
    origin: dict[str, str | bytes] = {
        "etag": '"v1"',
        "body": b"<html><body>FIRST</body></html>",
        "cache_control": "max-age=3600",
    }

    def answer(_request_url, headers, *_args):
        if headers.get("If-None-Match") == origin["etag"]:
            return {"status": 304, "headers": {"etag": origin["etag"]}, "body": b""}
        return {
            "status": 200,
            "headers": {
                "content-type": "text/html; charset=utf-8",
                "etag": origin["etag"],
                "cache-control": origin["cache_control"],
            },
            "body": origin["body"],
        }

    fetcher = FetcherDouble(answer, record_headers=seen)

    async def crawl():
        return await run_http_strategy(
            url,
            {"limits": {"timeout_seconds": 10, "max_retries": 0}},
            fetcher,
            cache=cache,
            content_cache=content_cache,
        )

    await crawl()  # stores FIRST under "v1"
    origin.update(etag='"v2"', body=b"<html><body>SECOND</body></html>", cache_control="max-age=0")
    second = await crawl()  # a fresh 200 at max-age=0: the content cache refuses to keep it
    assert "SECOND" in (second.text or second.markdown or ""), second.classification

    third = await crawl()
    assert seen[2].get("If-None-Match") == '"v1"', (
        "the validator advanced past the body it still answers for: the next 304 replays stale"
    )
    assert "SECOND" in (third.text or third.markdown or ""), (
        "the stored body was replayed under a validator that no longer describes it"
    )


async def _cached_content_crawler(
    tmp_path, url, body_text
) -> tuple[ContentCache, Callable[[], Awaitable[EngineCrawlResult]]]:
    """A content-cache harness: the first crawl stores body_text against a validator,
    later crawls revalidate and earn an empty 304. Returns the cache and a crawl."""
    from tests._fetch_doubles import FetcherDouble

    etag = '"v1"'

    def respond(_url, headers):
        if headers.get("If-None-Match") == etag:
            return {"status": 304, "headers": {"etag": etag}, "body": b""}
        return {"status": 200, "headers": {"etag": etag}, "body": f"<html>{body_text}</html>".encode()}

    fetcher = FetcherDouble(lambda request_url, sent_headers, *_: respond(request_url, sent_headers))
    cache = HttpCache()
    content_cache = ContentCache(cache_dir=str(tmp_path / "cc"), default_ttl=3600)

    async def crawl() -> EngineCrawlResult:
        return await run_http_strategy(
            url=url,
            policy={},
            http_fetcher=fetcher,
            cache=cache,
            content_cache=content_cache,
        )

    return content_cache, crawl


async def test_content_cache_revalidation_304_reports_not_modified(tmp_path):
    """A content-cache revalidation that earns a 304 must classify not_modified, not a fresh render.
    WatchSweeper keys on not_modified to suppress a change webhook; a 304 served as 'rendered'
    fires modified forever (the #236 regression)."""
    _, crawl = await _cached_content_crawler(tmp_path, "http://example.com/reval", "STOC")

    first = await crawl()  # stores body + validator
    assert first.status == "success"

    second = await crawl()  # content-cache revalidation -> origin 304
    assert second.status == "success"
    assert second.classification == "not_modified", second.classification
    assert second.http_status == 304
    # The stored body rides along so a watcher can diff, but the verdict is not_modified.
    assert "STOC" in (second.text or second.markdown or "")


async def test_an_entry_evicted_before_the_envelope_read_is_never_replayed(tmp_path, monkeypatch):
    """An entry gone before the single read is never replayed: no stale body, no
    crash, and the crawl proceeds to a fresh answer, not a 304-with-body."""
    content_cache, crawl = await _cached_content_crawler(tmp_path, "http://example.com/evicted-reval", "SEED")

    first = await crawl()  # seeds the content cache
    assert first.status == "success"

    async def evicting_aget(key: str):
        return None  # the entry is already gone at the single envelope read

    monkeypatch.setattr(content_cache, "aget", evicting_aget)

    second = await crawl()
    assert second.status == "success"  # not a TypeError crash misread as a network error
    body = second.text or second.markdown or second.html or ""
    assert "SEED" in body  # the entry is gone, so the page is fetched, never a bodyless 304
    assert second.http_status == 200
    assert second.classification == "rendered"


async def test_a_foreign_identitys_validator_never_replays_another_body(tmp_path):
    """A validator must be read under the SAME identity as the body it answers for.

    Two profiles crawl one URL; pre-fix, A's stored validator is sent for B, the
    origin's 304 confirms A, and B's stale body is replayed as confirmed.
    """
    url = "http://example.com/two-profiles"
    content_cache = ContentCache(cache_dir=str(tmp_path / "cc"), default_ttl=3600)
    cache = HttpCache()
    origin_body = {"value": b"<html><body>B-OLD</body></html>"}
    sent: list[dict[str, str]] = []

    def fetcher(request_url, headers, *_):
        sent.append(dict(headers))
        # Each profile's 200 carries its OWN validator; the origin is the defect's
        # other half -- it confirms any validator it knows, not only the requested variant's.
        etag = '"a1"' if headers.get("X-Profile") == "a" else '"b1"'
        if headers.get("If-None-Match") == '"a1"':
            return make_fetch(status=304, url=url, final_url=url, headers={"etag": etag}, body=b"")
        return make_fetch(
            status=200,
            url=url,
            final_url=url,
            headers={
                "content-type": "text/html; charset=utf-8",
                "etag": etag,
                "cache-control": "no-cache",
            },
            body=origin_body["value"] if etag == '"b1"' else b"<html><body>A</body></html>",
        )

    async def crawl(policy):
        return await run_http_strategy(
            url=url,
            policy=policy,
            http_fetcher=FetcherDouble(fetcher),
            cache=cache,
            content_cache=content_cache,
        )

    b_policy = {"limits": {"timeout_seconds": 10, "max_retries": 0}}
    a_policy = {**b_policy, "headers": {"X-Profile": "a"}}
    await crawl(b_policy)  # caches B's body and B's validator
    await crawl(a_policy)  # caches A's validator under A's identity
    assert "If-None-Match" not in sent[1], "A must be a distinct identity, not a revalidation of B"
    origin_body["value"] = b"<html><body>B-NEW</body></html>"
    third = await crawl(b_policy)

    body = third.text or third.markdown or ""
    assert "B-NEW" in body, "a foreign profile's validator replayed B's stale body"
    assert sent[2].get("If-None-Match") != '"a1"', sent[2]
