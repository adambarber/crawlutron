"""A queued document extraction pins no body, and an oversized one never parses.

Admission (the body bound) is taken before the fetch, so a saturated pool parks the
next submission with no bytes read; the declared-length cap refuses before the stream.
"""

from __future__ import annotations

import asyncio
import socket
from unittest.mock import patch

from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.transport import document as doc_mod
from tests._fetcher_factories import (
    MockResponse,
    dispatching_transport_client,
    scripted_transport_client,
)
from tests._policy_factories import canonical

_URL = "http://example.com/sample.pdf"
#: Bounded scheduling turns: enough for a submission to reach its first real await.
_SPIN = 100


def _refuse_app_dns(monkeypatch) -> None:
    """The egress proxy owns DNS; a document fetch that resolved would be a defect."""
    monkeypatch.setenv("CRAWLUTRON_ALLOW_PRIVATE_TARGETS", "0")

    def refuse(*_args, **_kwargs):
        raise AssertionError("the document fetch must not resolve its target")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _gated_client(entered: list[int], release: asyncio.Event):
    """A transport whose answer parks until the test releases it."""

    async def handler(_request):
        entered.append(len(entered))
        await release.wait()
        return MockResponse(200, {"content-type": "application/pdf"}, b"")

    return dispatching_transport_client(handler)


def _package_extractor_spy(calls: list[bytes]):
    """A package-extractor stand-in that records a breach instead of parsing."""

    def spy(body: bytes, content_type: str, *, url: str | None = None) -> object:
        calls.append(body)
        raise AssertionError("the package extractor must not see an oversized document")

    return spy


async def _spend_turns(until) -> None:
    """Give the event loop bounded turns for a submission to become observable."""
    for _ in range(_SPIN):
        if until():
            return
        await asyncio.sleep(0)


async def test_a_saturated_pool_parks_the_next_submission_before_any_fetch(monkeypatch):
    """Every slot held: the next submission fetches nothing, so no body is pinned."""
    _refuse_app_dns(monkeypatch)
    capacity = document_extraction_concurrency()
    release = asyncio.Event()
    entered: list[int] = []
    with patch(
        "crawlutron.transport.http_client_pool.get_async_http_client",
        return_value=_gated_client(entered, release),
    ):
        # gather schedules every submission at once and stays an awaitable, so the
        # 9th submission can be inspected while the 8 admitted ones are parked.
        admitted = asyncio.gather(*[doc_mod.extract_document_text(canonical(_URL)) for _ in range(capacity)])
        await _spend_turns(lambda: len(entered) == capacity)
        assert len(entered) == capacity, "the admitted extractions never fetched"
        parked = asyncio.gather(doc_mod.extract_document_text(canonical(_URL)))
        await _spend_turns(parked.done)
        assert len(entered) == capacity, (
            "the queued submission fetched while every admission slot was held: "
            "its body bytes are pinned outside admission"
        )
        assert not parked.done(), "the queued submission finished while every slot was held"
        release.set()
        results = list(await admitted) + list(await parked)
    assert entered == list(range(capacity + 1)), "the queued submission fetched before a held one released"
    assert results == [""] * (capacity + 1)


async def test_an_oversized_document_is_refused_before_the_package_extractor(monkeypatch):
    """A declared length over the cap refuses at the fetch edge, before any parse."""
    _refuse_app_dns(monkeypatch)
    calls: list[bytes] = []
    oversized = MockResponse(
        200,
        {"content-type": "application/pdf", "content-length": str(1 << 40)},
    )
    with (
        patch(
            "crawlutron.transport.http_client_pool.get_async_http_client",
            return_value=scripted_transport_client([oversized]),
        ),
        patch("crawlutron.transport.document._package_extract", _package_extractor_spy(calls)),
    ):
        text = await doc_mod.extract_document_text(canonical(_URL))
    assert text == "", "an oversized document degrades to empty text"
    assert calls == [], "the package extractor ran on a body that breached the byte cap"
