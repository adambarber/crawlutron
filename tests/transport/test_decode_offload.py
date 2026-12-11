"""Attacker-controlled body decode never runs on the event loop.

A hostile page declaring utf-8 with one invalid byte sends the charset detector over the whole
body; these probes assert where that work runs and that the scheduler stays free, never timing.
"""

from __future__ import annotations

import asyncio
import gzip
import threading

import brotli
import pytest

from crawlutron.admission.policy import read_policy
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport import body_decode, decompression
from crawlutron.transport.decompression import DecompressionError
from crawlutron.transport.discovery_fetch import fetch_decode_discovery
from crawlutron.transport.fetch_policy import discovery_diagnostics
from crawlutron.transport.http_classify import extract_http_phase
from crawlutron.transport.http_response import FetchedResponse, HttpStrategyContext
from crawlutron.transport.transport import finish_fetch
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


def _decompress_workers(monkeypatch) -> list[int]:
    """Record the thread each ``decompress_body`` call runs on.

    The seam is the module global the off-loop door resolves at call time, so a
    site still calling its own import-time alias never reaches this spy at all.
    """
    idents: list[int] = []
    real = decompression.decompress_body

    def spy(*args, **kwargs):
        idents.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(decompression, "decompress_body", spy)
    return idents


def _off_the_loop(idents: list[int]) -> bool:
    return bool(idents) and all(ident != threading.get_ident() for ident in idents)


async def test_terminal_fetch_decompresses_off_the_loop(monkeypatch) -> None:
    """Mutant: the finish_fetch site back to a direct decompress_body call."""
    idents = _decompress_workers(monkeypatch)

    result = await finish_fetch(
        url=_URL,
        final_url=_URL,
        headers={"content-encoding": "gzip"},
        started=0.0,
        raw_headers=None,
        raw=gzip.compress(b"payload"),
        status_code=200,
        max_bytes=1024,
    )

    assert result.body == b"payload"
    assert _off_the_loop(idents), f"decompress ran on the event loop thread: {idents}"


async def test_discovery_decompression_leaves_the_loop(monkeypatch) -> None:
    """Mutant: the fetch_decode_discovery site back to a direct decompress_body call."""
    idents = _decompress_workers(monkeypatch)
    compressed = gzip.compress(_HOSTILE_BODY)
    fetcher = FetcherDouble(
        lambda *_: make_fetch(
            body=compressed,
            headers={"content-type": _CONTENT_TYPE, "content-encoding": "gzip"},
        )
    )

    text, status, _ = await fetch_decode_discovery(fetcher, _URL, {}, 5)

    assert status == 200
    assert text == body_decode.decode_body(_HOSTILE_BODY, _CONTENT_TYPE)
    assert _off_the_loop(idents), f"decompress ran on the event loop thread: {idents}"


async def test_crawl_decompression_leaves_the_loop(monkeypatch) -> None:
    """Mutant: the extract_http_phase site back to a direct decompress_body call."""
    idents = _decompress_workers(monkeypatch)
    fetch = make_fetch(
        body=gzip.compress(_HOSTILE_BODY),
        headers={"content-type": _CONTENT_TYPE, "content-encoding": "gzip"},
    )

    out = await extract_http_phase(_ctx(), FetchedResponse.of(fetch))

    assert out.body_text == body_decode.decode_body(_HOSTILE_BODY, _CONTENT_TYPE)
    assert _off_the_loop(idents), f"decompress ran on the event loop thread: {idents}"


async def test_robots_decompression_leaves_the_loop(monkeypatch) -> None:
    """Mutant: the _fetch_robots_text site back to a direct decompress_body call."""
    idents = _decompress_workers(monkeypatch)
    robots = b"User-agent: *\nDisallow: /secret\n"
    fetcher = FetcherDouble(
        lambda *_: make_fetch(
            body=gzip.compress(robots),
            headers={"content-type": "text/plain", "content-encoding": "gzip"},
        )
    )

    diag = await discovery_diagnostics(
        normalized_url=_URL,
        html="<html></html>",
        policy=read_policy({"discovery": {"robots": True}, "limits": {"timeout_seconds": 10}}),
        host_policy=UNRESTRICTED_HOST_POLICY,
        headers={},
        http_fetcher=fetcher,
        engine_robots_sitemaps=None,
        robots_evaluated=True,
    )

    assert diag["robots"]["evaluation"] == "evaluated"
    assert _off_the_loop(idents), f"decompress ran on the event loop thread: {idents}"


async def test_a_ten_mib_brotli_body_decodes_off_the_loop(monkeypatch) -> None:
    """The cap-sized worst case: the full 10 MiB body still leaves the loop."""
    cap = 10 * 1024 * 1024
    idents = _decompress_workers(monkeypatch)

    out = await decompression.decompress_body_off_loop(
        brotli.compress(b"\x00" * cap), "br", max_output_bytes=cap
    )

    assert len(out) == cap
    assert _off_the_loop(idents), f"decompress ran on the event loop thread: {idents}"


@pytest.mark.parametrize(
    ("raw", "headers"),
    [(b"", {}), (b"plain text", {"content-encoding": "identity"})],
    ids=["zero-byte", "not-compressed"],
)
async def test_a_body_with_nothing_to_decode_takes_no_hop(monkeypatch, raw, headers) -> None:
    """Mutant: an unconditional to_thread in the door, wrapping work that is not there."""
    seen = install_to_thread_spy(monkeypatch)

    result = await finish_fetch(
        url=_URL,
        final_url=_URL,
        headers=headers,
        started=0.0,
        raw_headers=None,
        raw=raw,
        status_code=200,
        max_bytes=1024,
    )

    assert result.body == raw
    assert "decompress_body" not in seen, f"a no-op body took a worker hop: {seen}"


@pytest.mark.parametrize("coding", ["zstd", "gzip, zstd", ""], ids=["undecodable", "stacked", "none"])
async def test_the_off_loop_door_passes_through_exactly_like_the_sync_door(coding) -> None:
    """Mutant: the no-work branch diverging from the sync door it twins."""
    body = b"\x28\xb5\x2f\xfdopaque zstd bytes"
    assert await decompression.decompress_body_off_loop(
        body, coding, max_output_bytes=1024
    ) == decompression.decompress_body(body, coding, max_output_bytes=1024)


async def test_discovery_refuses_an_undecodable_encoding() -> None:
    """#1024 mutant: decoding an undecodable body as text at the discovery site."""
    raw = b"\x28\xb5\x2f\xfdopaque zstd bytes"
    fetcher = FetcherDouble(
        lambda *_: make_fetch(body=raw, headers={"content-type": "text/html", "content-encoding": "zstd"})
    )

    text, status, headers = await fetch_decode_discovery(fetcher, _URL, {}, 5)

    assert text is None, "compressed bytes were handed to the text decoder"
    assert status == 200
    assert headers is not None and headers.get("content-encoding") == "zstd", (
        "the header was dropped although nothing was decoded"
    )


async def test_robots_refuses_an_undecodable_encoding() -> None:
    """#1024 mutant: an undecodable robots body parsed as if it were directives."""
    fetcher = FetcherDouble(
        lambda *_: make_fetch(
            body=b"\x28\xb5\x2f\xfdopaque zstd bytes",
            headers={"content-type": "text/plain", "content-encoding": "zstd"},
        )
    )

    diag = await discovery_diagnostics(
        normalized_url=_URL,
        html="<html></html>",
        policy=read_policy({"discovery": {"robots": True}, "limits": {"timeout_seconds": 10}}),
        host_policy=UNRESTRICTED_HOST_POLICY,
        headers={},
        http_fetcher=fetcher,
        engine_robots_sitemaps=None,
        robots_evaluated=True,
    )

    assert diag["robots"]["error"] == "http_error", diag["robots"]
    assert diag["robots"]["allowed"] is True


async def test_terminal_fetch_keeps_an_undecodable_encoding_header() -> None:
    """#1024 mutant: the unconditional content-encoding pop."""
    raw = b"\x28\xb5\x2f\xfdopaque zstd bytes"

    result = await finish_fetch(
        url=_URL,
        final_url=_URL,
        headers={"content-encoding": "zstd"},
        started=0.0,
        raw_headers=None,
        raw=raw,
        status_code=200,
        max_bytes=1024,
    )

    assert result.body == raw
    assert result.headers.get("content-encoding") == "zstd", (
        "the header was popped although nothing was decoded, so the compressed bytes read as text"
    )


async def test_terminal_fetch_drops_a_decoded_encoding_header() -> None:
    """The other half of #1024: a decoded body's header is consumed and gone."""
    result = await finish_fetch(
        url=_URL,
        final_url=_URL,
        headers={"content-encoding": "gzip"},
        started=0.0,
        raw_headers=None,
        raw=gzip.compress(b"payload"),
        status_code=200,
        max_bytes=1024,
    )

    assert result.body == b"payload"
    assert "content-encoding" not in result.headers


async def test_crawl_phase_refuses_an_undecodable_encoding() -> None:
    """#1024: a zstd-coded text/html body is a named failure, never garbage-as-text."""
    fetch = make_fetch(
        body=b"\x28\xb5\x2f\xfdopaque zstd bytes",
        headers={"content-type": "text/html", "content-encoding": "zstd"},
    )

    with pytest.raises(DecompressionError):
        await extract_http_phase(_ctx(), FetchedResponse.of(fetch))
