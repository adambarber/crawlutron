"""The SDK re-sends a rate-limited answer only for idempotent methods.

A 429/503 is indistinguishable from "the request landed and the answer was
lost", so a POST is answered once and the caller decides whether to repeat it.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync
from crawlutron_sdk.errors import CrawlutronServiceUnavailableError, CrawlutronTooManyRequestsError
from crawlutron_sdk.models import JobCreateRequest

_READY_BODY = {
    "status": "ready",
    "active_requests": 0,
    "max_active_requests": 8,
    "saturated": False,
}
_ERROR_BODY = {"code": "busy", "message": "busy", "details": {}}


def _scripted_handler(
    statuses: list[int], seen: list[httpx.Request], ok: dict[str, object]
) -> Callable[[httpx.Request], httpx.Response]:
    """Answer each call with the next status, then ``ok`` once the script runs out."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status = statuses[len(seen) - 1] if len(seen) <= len(statuses) else 200
        if status == 200:
            return httpx.Response(200, json=ok)
        return httpx.Response(status, json=_ERROR_BODY, headers={"Retry-After": "0"})

    return handler


def _job() -> JobCreateRequest:
    return JobCreateRequest(root_url="https://example.com/")


async def _post_once(statuses: list[int], error) -> list[httpx.Request]:
    """Send one create_job expected to fail; assert it was a single POST."""
    seen: list[httpx.Request] = []
    async with _async_client(statuses, seen) as client:
        with pytest.raises(error):
            await client.create_job(_job())
    assert [request.method for request in seen] == ["POST"]
    return seen


@asynccontextmanager
async def _async_client(
    statuses: list[int], seen: list[httpx.Request]
) -> AsyncGenerator[CrawlutronClient, None]:
    """A live async client over the scripted transport that closes on exit."""
    client = CrawlutronClient(
        transport=httpx.MockTransport(_scripted_handler(statuses, seen, {})),
        base_url="http://test",
    )
    try:
        yield client
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_a_post_answered_429_is_sent_once():
    """A rate-limited job creation is never re-sent: it may already have landed."""
    seen = await _post_once([429], CrawlutronTooManyRequestsError)
    assert seen[0].url.path == "/v1/jobs"


@pytest.mark.asyncio
async def test_a_post_answered_503_is_sent_once():
    """An unavailable service answers a write once even across several attempts' worth."""
    await _post_once([503, 503, 503, 503], CrawlutronServiceUnavailableError)


@pytest.mark.asyncio
async def test_a_delete_is_retried_like_a_read():
    """A DELETE is repeatable, so a rate-limited answer is re-sent."""
    seen: list[httpx.Request] = []
    async with _async_client([429], seen) as client:
        await client.delete_watch("w1")
    assert [request.method for request in seen] == ["DELETE", "DELETE"]


def test_sync_post_answered_429_is_sent_once():
    """The sync client shares the write discipline."""
    seen: list[httpx.Request] = []
    client = CrawlutronClientSync(
        transport=httpx.MockTransport(_scripted_handler([429, 429], seen, {})), base_url="http://test"
    )
    try:
        with pytest.raises(CrawlutronTooManyRequestsError):
            client.create_job(_job())
    finally:
        client.close()
    assert [request.method for request in seen] == ["POST"]


def test_sync_get_retries_a_503_answer():
    """The sync client still re-sends a read answered 503."""
    seen: list[httpx.Request] = []
    client = CrawlutronClientSync(
        transport=httpx.MockTransport(_scripted_handler([503], seen, _READY_BODY)),
        base_url="http://test",
    )
    try:
        ready = client.ready()
    finally:
        client.close()
    assert ready.status == "ready"
    assert [request.method for request in seen] == ["GET", "GET"]


def test_sync_get_retry_is_bounded_at_max_retries():
    """Mutant: an unbounded sync retry loop sends more than the fixed retry budget."""
    seen: list[httpx.Request] = []
    client = CrawlutronClientSync(
        transport=httpx.MockTransport(_scripted_handler([429] * 10, seen, _READY_BODY)),
        base_url="http://test",
    )
    try:
        with pytest.raises(CrawlutronTooManyRequestsError):
            client.ready()
    finally:
        client.close()
    assert len(seen) == 4
