"""A replay honours the caller's body cap, never the stored body's.

Split from ``test_content_cache.py`` (the 500-line ceiling): the cache's replay
discipline for oversized bodies is its own seam, so it gets its own module.
"""

from __future__ import annotations

from crawlutron.transport.content_cache import ContentCache
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from tests._fetch_doubles import FetcherDouble
from tests._fetcher_factories import run_http_strategy


async def test_a_narrower_body_cap_never_replays_a_bigger_cached_body(tmp_path):
    """A caller capped below the stored body re-fetches it, never replays it.

    Killer mutant: replaying without consulting ``ctx.max_content_length`` -- the
    narrow crawl then receives the wide caller's oversized page.
    """
    fetches = {"n": 0}
    wide_body = b"<html>" + b"x" * 4096 + b"</html>"

    def respond(cap: int):
        fetches["n"] += 1
        if len(wide_body) > cap:
            return {"status": 413, "headers": {"content-type": "text/html"}, "body": b""}
        return {
            "status": 200,
            "headers": {"content-type": "text/html", "cache-control": "max-age=600"},
            "body": wide_body,
        }

    def policy(cap: int):
        return {
            "strategies": [HTTP_DECLARED_CRAWLER],
            "extraction": "full",
            "headers": {},
            "limits": {"max_content_length_bytes": cap},
        }

    cache = ContentCache(tmp_path)
    results = []
    for cap in (65536, 512):
        results.append(
            await run_http_strategy(
                "http://example.com/wide-body",
                policy(cap),
                FetcherDouble(lambda url, sent, _timeout, cap_arg: respond(cap_arg)),
                content_cache=cache,
            )
        )

    assert fetches["n"] == 2, "the narrow-cap crawl replays the wide body from cache"
    assert results[1].classification == "payload_too_large", (
        f"the narrow-cap crawl received a page: {results[1].classification}"
    )
