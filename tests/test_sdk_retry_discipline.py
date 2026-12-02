"""The SDK re-sends a rate-limited answer only for idempotent methods.

A 429/503 is indistinguishable from "the request landed and the answer was
lost", so a POST is answered once and the caller decides whether to repeat it.
"""

from __future__ import annotations

from collections.abc import Callable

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


@pytest.mark.asyncio
async def test_a_post_answered_429_is_sent_once():
    """A rate-limited job creation is never re-sent: it may already have landed."""
    seen: list[httpx.Request] = []
    client = CrawlutronClient(
        transport=httpx.MockTransport(_scripted_handler([429], seen, {})), base_url="http://test"
    )
    try:
        with pytest.raises(CrawlutronTooManyRequestsError):
            await client.create_job(_job())
    finally:
        await client.aclose()
    assert [request.method for request in seen] == ["POST"]
    assert seen[0].url.path == "/v1/jobs"


@pytest.mark.asyncio
async def test_a_post_answered_503_is_sent_once():
    """An unavailable service answers a write once even across several attempts' worth."""
    seen: list[httpx.Request] = []
    client = CrawlutronClient(
        transport=httpx.MockTransport(_scripted_handler([503, 503, 503, 503], seen, {})),
        base_url="http://test",
    )
    try:
        with pytest.raises(CrawlutronServiceUnavailableError):
            await client.create_job(_job())
    finally:
        await client.aclose()
    assert [request.method for request in seen] == ["POST"]


@pytest.mark.asyncio
async def test_a_delete_is_retried_like_a_read():
    """A DELETE is repeatable, so a rate-limited answer is re-sent."""
    seen: list[httpx.Request] = []
    client = CrawlutronClient(
        transport=httpx.MockTransport(_scripted_handler([429], seen, {})), base_url="http://test"
    )
    try:
        await client.delete_watch("w1")
    finally:
        await client.aclose()
    assert [request.method for request in seen] == ["DELETE", "DELETE"]


@pytest.mark.asyncio
async def test_an_idempotent_get_retries_a_429_answer():
    """A read answered 429 is re-sent within the Retry-After window."""
    seen: list[httpx.Request] = []
    client = CrawlutronClient(
        transport=httpx.MockTransport(_scripted_handler([429], seen, _READY_BODY)),
        base_url="http://test",
    )
    try:
        ready = await client.ready()
    finally:
        await client.aclose()
    assert ready.status == "ready"
    assert [request.method for request in seen] == ["GET", "GET"]


@pytest.mark.asyncio
async def test_a_get_retry_is_bounded():
    """An unrecovered read gives up after a finite number of re-sends."""
    seen: list[httpx.Request] = []
    client = CrawlutronClient(
        transport=httpx.MockTransport(_scripted_handler([429] * 10, seen, _READY_BODY)),
        base_url="http://test",
    )
    try:
        with pytest.raises(CrawlutronTooManyRequestsError):
            await client.ready()
    finally:
        await client.aclose()
    assert 2 <= len(seen) < 10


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
