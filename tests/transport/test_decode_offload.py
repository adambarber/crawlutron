"""Attacker-controlled body decode never runs on the event loop.

A hostile page declaring utf-8 with one invalid byte sends the charset detector over the whole
body; these probes assert where that work runs and that the scheduler stays free, never timing.
"""

from __future__ import annotations

import asyncio
import threading

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport import body_decode
from crawlutron.transport.fetch_helpers import fetch_decode_discovery
from crawlutron.transport.http_classify import extract_http_phase
from crawlutron.transport.http_response import FetchedResponse, HttpStrategyContext
from tests._assertions import install_to_thread_spy
from tests._fetch_doubles import FetcherDouble, make_fetch
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

#: Past the charset detector's confident-prefix size, so an inline fallback is
#: real CPU work; the assertions only need the scheduler free while it ran.
_HOSTILE_BODY = b"<html><body>" + b"a" * (1024 * 1024) + b"\xff" + b"</body></html>"
_CONTENT_TYPE = "text/html; charset=utf-8"
_URL = canonical("http://hostile.example/page")


def _fetcher() -> FetcherDouble:
    return FetcherDouble(lambda *_: _fetch())


def _fetch() -> HttpFetchResult:
    return make_fetch(body=_HOSTILE_BODY, ctype=_CONTENT_TYPE)


def _ctx() -> HttpStrategyContext:
    return HttpStrategyContext(
        original_url=_URL.raw,
        normalized_url=_URL,
        strategy="HTTP_DECLARED_CRAWLER",
        policy=CrawlPolicy(),
        host_policy=UNRESTRICTED_HOST_POLICY,
        http_fetcher=_fetcher(),
        cache=None,
        content_cache=None,
        caller_validators=None,
        robots_sitemaps=None,
        global_concurrency=None,
        started=0.0,
        ckey=None,
        max_content_length=len(_HOSTILE_BODY),
    )


async def _ticks_while(work) -> tuple[object, list[int]]:
    """Await ``work`` beside a yielding counter; the count is 0 if nothing yielded."""
    ticks = [0]
    finished = [False]

    async def counted() -> None:
        try:
            return await work()
        finally:
            finished[0] = True

    async def ticker() -> None:
        while not finished[0]:
            ticks[0] += 1
            await asyncio.sleep(0)

    result, _ = await asyncio.gather(counted(), ticker())
    return result, ticks


def _workers(monkeypatch) -> list[int]:
    """Record the thread each ``decode_body``/``content_metrics`` call ran on."""
    idents: list[int] = []
    for name in ("decode_body", "content_metrics"):
        real = getattr(body_decode, name)

        def spy(*args, _real=real, **kwargs):
            idents.append(threading.get_ident())
            return _real(*args, **kwargs)

        monkeypatch.setattr(body_decode, name, spy)
    return idents


async def test_discovery_decode_leaves_the_loop_free() -> None:
    _, ticks = await _ticks_while(lambda: fetch_decode_discovery(_fetcher(), _URL, {}, 5))

    assert ticks[0] > 1, "the charset fallback ran inline: the scheduler never advanced during the decode"


async def test_discovery_decode_leaves_the_loop_through_the_decode_door(monkeypatch) -> None:
    idents = _workers(monkeypatch)

    text, _, _ = await fetch_decode_discovery(_fetcher(), _URL, {}, 5)

    assert idents and all(ident != threading.get_ident() for ident in idents), (
        f"decode ran on the event loop thread: {idents}"
    )
    assert text == body_decode.decode_body(_HOSTILE_BODY, _CONTENT_TYPE)


async def test_crawl_decode_extract_and_measure_share_one_offload(monkeypatch) -> None:
    idents = _workers(monkeypatch)
    seen = install_to_thread_spy(monkeypatch)

    out = await extract_http_phase(_ctx(), FetchedResponse.of(_fetch()))

    assert idents and all(ident != threading.get_ident() for ident in idents), (
        f"decode/measure ran on the event loop thread: {idents}"
    )
    assert out.body_text == body_decode.decode_body(_HOSTILE_BODY, _CONTENT_TYPE)
    assert len(seen) == 1, f"decode/extract/measure must share one worker hop, saw {seen}"
    assert "decode" in seen[0], f"the decode ran outside that hop: saw {seen}"


async def test_crawl_metrics_measure_the_decoded_extraction() -> None:
    out = await extract_http_phase(_ctx(), FetchedResponse.of(_fetch()))

    assert out.body_text == body_decode.decode_body(_HOSTILE_BODY, _CONTENT_TYPE)
    assert out.content_metrics == body_decode.content_metrics(out.text, out.html)
