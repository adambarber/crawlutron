"""Sitemap discovery: conditional fetch, lastmod extraction and fanout bounds."""

import asyncio

from crawlutron.transport.fetch_helpers import SITEMAP_CACHE, fetch_sitemap_urls
from crawlutron.vocabulary.limits import (
    SITEMAP_CACHE_TTL_SECONDS,
    SITEMAP_FAILURE_TTL_SECONDS,
    SITEMAP_INDEX_FANOUT,
)
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble, make_fetch
from tests._overlap_probe import OverlapProbe
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical


def _resp(status, body="", etag=None, last_modified=None, ctype="application/xml"):
    headers = {"content-type": ctype}
    if etag:
        headers["etag"] = etag
    if last_modified:
        headers["last-modified"] = last_modified
    return make_fetch(
        url="http://x.test/sitemap.xml",
        final_url="http://x.test/sitemap.xml",
        status=status,
        headers=headers,
        body=body.encode("utf-8"),
    )


def _seed_expired_entry(url: NormalizedUrl, *, etag: str = "v1") -> None:
    """An expired cached sitemap entry, seeded through the chokepoint seam."""
    SITEMAP_CACHE.put(
        (url.raw, UNRESTRICTED_HOST_POLICY),
        ([("http://x.test/p1", None)], etag, None),
        ttl=-1.0,
    )


def _replay_recording_fetcher(*, fresh_etag: str = "v2"):
    """A fetcher that records headers and answers 304 on a replayed validator.

    A replay that never happened gets a fresh body with ``fresh_etag`` instead."""
    sent: list[dict[str, str]] = []

    def respond(u, headers):
        if headers.get("If-None-Match") == "v1":
            return _resp(304, etag="v1")
        return _resp(200, "<x></x>", etag=fresh_etag)

    return FetcherDouble(lambda url, sent_headers, *_: respond(url, sent_headers), record_headers=sent), sent


async def test_expired_entry_replays_its_validator_without_the_caller_asking():
    """The expiry replay: the fetcher alone decides whether to re-send them."""
    url = canonical("http://x.test/sitemap.xml")
    _seed_expired_entry(url)
    fetcher, sent = _replay_recording_fetcher()

    out = await fetch_sitemap_urls(fetcher, url, 10, host_policy=UNRESTRICTED_HOST_POLICY)

    # The prior etag rode on the request, the origin answered 304, and the cached set was reused -- which only
    # happens if the replay fired.
    assert any(h.get("If-None-Match") == "v1" for h in sent), sent
    assert out == {("http://x.test/p1", None)}


async def test_304_reuses_cached_urls_without_reparsing():
    url = canonical("http://x.test/sitemap.xml")
    _seed_expired_entry(url)
    fetcher, sent = _replay_recording_fetcher(fresh_etag="v1")

    out = await fetch_sitemap_urls(
        fetcher,
        url,
        10,
        conditional={"If-None-Match": "v1"},
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert out == {("http://x.test/p1", None)}
    # Conditional header was sent.
    assert any(h.get("If-None-Match") == "v1" for h in sent)
    # Cache TTL was refreshed (entry still present, not re-parsed).
    assert (
        SITEMAP_CACHE.peek((url.raw, UNRESTRICTED_HOST_POLICY)) is not None
    )  # TTL refreshed, entry fresh again


async def test_etag_captured_and_stored_on_200():
    url = canonical("http://x.test/sitemap.xml")
    SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))
    xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>http://x.test/p1</loc><lastmod>2024-01-01</lastmod></url>
    </urlset>"""

    fetcher = FetcherDouble(
        lambda url, *_: {
            "status": 200,
            "headers": {
                "content-type": "application/xml",
                "etag": "v2",
                "last-modified": "Wed, 01 Jan 2024 00:00:00 GMT",
            },
            "body": xml.encode("utf-8"),
        }
    )

    out = await fetch_sitemap_urls(fetcher, url, 10, host_policy=UNRESTRICTED_HOST_POLICY)
    assert (canonical("http://x.test/p1"), "2024-01-01") in out
    # The new etag/last-modified are stored so the next crawl can send a 304 check.
    cached = SITEMAP_CACHE.peek((url.raw, UNRESTRICTED_HOST_POLICY))
    assert cached is not None, "the fetch must have stored its conditional-request headers"
    assert cached[1] == "v2"
    assert cached[2] == "Wed, 01 Jan 2024 00:00:00 GMT"


def _resp_test_sitemap_fanout(body: str):
    return make_fetch(
        url="http://fanout.test/sitemap.xml",
        final_url="http://fanout.test/sitemap.xml",
        status=200,
        ctype="application/xml",
        body=body.encode("utf-8"),
    )


def _index_xml(n: int) -> str:
    children = "".join(f"<sitemap><loc>http://fanout.test/child{i}.xml</loc></sitemap>" for i in range(n))
    return (
        '<?xml version="1.0"?>'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{children}</sitemapindex>"
    )


def _child_xml(i: int) -> str:
    return (
        '<?xml version="1.0"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>http://fanout.test/p{i}</loc></url></urlset>"
    )


class TestSitemapFanoutBound:
    async def test_child_scheduling_capped_by_remaining_need(self, monkeypatch):
        url = canonical("http://fanout.test/sitemap.xml")
        SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))
        index_body = _index_xml(200)
        child_fetches = 0
        tasks_created = 0
        real_create_task = asyncio.create_task

        def counting_create_task(coro, **kwargs):
            # Only child walks count: the #498 single-flight wrapper is one
            # bookkeeping task per flight, not part of the fan-out cap.
            nonlocal tasks_created
            if getattr(coro, "__qualname__", "").startswith("_recurse_sitemap"):
                tasks_created += 1
            return real_create_task(coro, **kwargs)

        monkeypatch.setattr(asyncio, "create_task", counting_create_task)

        child_fetches = 0

        async def respond(fetched, headers, *_args):
            nonlocal child_fetches
            if fetched.raw == url.raw:
                return _resp_test_sitemap_fanout(index_body)
            child_fetches += 1
            # One scheduling yield: without it every child fetch completes inside its
            # first step and the widest overlap is indistinguishable from serial.
            await asyncio.sleep(0)
            return _resp_test_sitemap_fanout(_child_xml(int(fetched.raw.split("child")[1].split(".")[0])))

        # The probe records the largest set of children in flight at once by
        # arrival accounting; the cap is read off it rather than restated.
        probe = OverlapProbe()
        fetcher = FetcherDouble(probe.wrap(respond))
        fetcher.peak = probe.peak

        try:
            out = await fetch_sitemap_urls(
                fetcher,
                url,
                10,
                max_urls=20,
                host_policy=UNRESTRICTED_HOST_POLICY,
            )
        finally:
            SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))
        assert len(out) == 20
        # Enqueue-time cap, both directions: exactly one scheduled walk and one fetch
        # per admitted child -- 20 is the max_urls this test asks for, never fewer.
        assert child_fetches == 20
        assert tasks_created == 20
        # Bounded concurrency: chunks, not one task per child -- the first chunk is
        # SITEMAP_INDEX_FANOUT wide, so the widest overlap equals the chunk bound.
        assert fetcher.peak() == SITEMAP_INDEX_FANOUT


def _sitemap_fetcher(xml: str):
    return FetcherDouble(
        lambda url, *_: {"status": 200, "ctype": "application/xml", "body": xml.encode("utf-8")}
    )


async def test_extracts_lastmod_per_loc():
    xml = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>http://x.test/a</loc><lastmod>2024-01-15</lastmod></url>
      <url><loc>http://x.test/b</loc></url>
      <url><loc>http://x.test/c</loc><lastmod>2023-06-01T00:00:00Z</lastmod></url>
    </urlset>"""
    urls = await fetch_sitemap_urls(
        _sitemap_fetcher(xml),
        canonical("http://x.test/sitemap.xml"),
        10,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    # Returns (loc, lastmod) tuples with admitted loc values
    by_loc = {loc: lastmod for loc, lastmod in urls}
    assert by_loc[canonical("http://x.test/a")] == "2024-01-15"
    assert by_loc[canonical("http://x.test/b")] is None
    assert by_loc[canonical("http://x.test/c")] == "2023-06-01T00:00:00Z"


async def test_index_children_recurse_without_lastmod():
    index = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>http://x.test/sub.xml</loc></sitemap>
    </sitemapindex>"""
    sub = """<?xml version="1.0"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>http://x.test/p</loc><lastmod>2024-03-03</lastmod></url>
    </urlset>"""

    _routes = {"/sitemap.xml": (200, index, "application/xml"), "sub.xml": (200, sub, "application/xml")}

    def _index_sub_answer(url, _sent_headers, *_):
        for fragment, spec in _routes.items():
            if fragment in url.raw:
                return spec
        raise AssertionError(f"unscripted fetch: {url} (routes: {sorted(_routes)}) ")

    fetcher = FetcherDouble(_index_sub_answer)

    urls = await fetch_sitemap_urls(
        fetcher,
        canonical("http://x.test/sitemap.xml"),
        10,
        host_policy=UNRESTRICTED_HOST_POLICY,
    )
    assert (canonical("http://x.test/p"), "2024-03-03") in urls


async def test_failed_sitemap_fetch_is_cached_on_the_short_clock():
    """A transient failure must not poison discovery for the full hour:
    the failure entry lapses on the short clock like robots' does."""
    url = canonical("http://x.test/sitemap.xml")
    SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))
    try:
        fetcher = FetcherDouble(lambda url, *_: {"status": 500, "ctype": "application/xml", "body": b""})
        out = await fetch_sitemap_urls(fetcher, url, 10, host_policy=UNRESTRICTED_HOST_POLICY)
        assert out == set()
        delta = SITEMAP_CACHE.time_until_expiry((url.raw, UNRESTRICTED_HOST_POLICY))
        # A band, not a ceiling: a near-zero TTL is an entry that was never really
        # cached, and "short" means the short clock, not a tenth of it.
        assert delta is not None and SITEMAP_FAILURE_TTL_SECONDS / 2 < delta <= SITEMAP_FAILURE_TTL_SECONDS
    finally:
        SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))


async def test_successful_sitemap_fetch_keeps_the_long_ttl():
    """A resolved sitemap is a real result -- the full TTL, not the failure clock."""
    url = canonical("http://x.test/sitemap.xml")
    SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))
    try:
        out = await fetch_sitemap_urls(
            _sitemap_fetcher(
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<url><loc>http://x.test/p</loc></url></urlset>"
            ),
            url,
            10,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )
        assert out
        delta = SITEMAP_CACHE.time_until_expiry((url.raw, UNRESTRICTED_HOST_POLICY))
        assert delta is not None and delta > SITEMAP_FAILURE_TTL_SECONDS
        assert delta <= SITEMAP_CACHE_TTL_SECONDS
    finally:
        SITEMAP_CACHE.discard((url.raw, UNRESTRICTED_HOST_POLICY))
