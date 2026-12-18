"""Malformed 200 bodies raise the typed SDK error, not a raw ValidationError (#2404)."""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from crawlutron_sdk import CrawlutronClient, CrawlutronClientSync, MapRequest
from crawlutron_sdk.errors import (
    CrawlutronAcceptedError,
    CrawlutronError,
    CrawlutronNotFoundError,
)

_CRAWL_BODY = {
    "request_id": "abc",
    "submitted_count": 1,
    "policy_schema_version": "1",
    "success": True,
    "results": [],
}
_NOT_FOUND_BODY = {"code": "not_found", "message": "gone", "details": {}}
_PENDING_BODY = {"status": "accepted", "request_id": "abc", "status_url": "/v1/crawl/abc"}


def _sync_client(handler) -> CrawlutronClientSync:
    return CrawlutronClientSync(transport=httpx.MockTransport(handler), base_url="http://test")


def _async_client(handler) -> CrawlutronClient:
    return CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test")


def _assert_invalid_response(error: CrawlutronError, model_name: str) -> None:
    assert not isinstance(error, ValidationError)
    assert type(error) is CrawlutronError
    assert error.code == "invalid_response"
    assert error.status_code == 200
    assert model_name in str(error)
    assert "secret-body" not in str(error)


async def _assert_both_doors_invalid(handler, model_name: str) -> None:
    with _sync_client(handler) as sync_client:
        with pytest.raises(CrawlutronError) as sync_caught:
            sync_client.get_crawl_result("abc")
    async with _async_client(handler) as async_client:
        with pytest.raises(CrawlutronError) as async_caught:
            await async_client.get_crawl_result("abc")
    _assert_invalid_response(sync_caught.value, model_name)
    _assert_invalid_response(async_caught.value, model_name)


@pytest.mark.parametrize(
    "response_kwargs",
    [{"json": {}}, {"content": b"<html>secret-body</html>"}],
    ids=["empty-object", "non-json"],
)
async def test_malformed_200_raises_typed_invalid_response(response_kwargs):
    """Mutant: removing the ValidationError catch lets pydantic escape the SDK hierarchy."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, **response_kwargs)

    await _assert_both_doors_invalid(handler, "CrawlResponse")


async def test_malformed_capabilities_200_raises_typed_invalid_response():
    """Mutant: catching only CrawlResponse validation misses the shared _finish path."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    for client in (_sync_client(handler), _async_client(handler)):
        if isinstance(client, CrawlutronClientSync):
            with client, pytest.raises(CrawlutronError) as caught:
                client.capabilities()
        else:
            async with client:
                with pytest.raises(CrawlutronError) as caught:
                    await client.capabilities()
        assert caught.value.code == "invalid_response"
        assert "CapabilitiesResponse" in str(caught.value)


def _not_found(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json=_NOT_FOUND_BODY)


async def test_404_envelope_still_raises_typed_not_found_sync_and_async():
    """Mutant: validating before the status check turns a 404 into invalid_response."""
    with _sync_client(_not_found) as sync_client, pytest.raises(CrawlutronNotFoundError) as sync_caught:
        sync_client.get_crawl_result("abc")
    async with _async_client(_not_found) as async_client:
        with pytest.raises(CrawlutronNotFoundError) as async_caught:
            await async_client.get_crawl_result("abc")
    for error in (sync_caught.value, async_caught.value):
        assert error.code == "not_found"
        assert error.status_code == 404


def _accepted(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(202, json=_PENDING_BODY)


async def test_202_still_raises_accepted_before_validation():
    """Quiet: an accepted 202 keeps its accepted taxonomy instead of invalid_response."""
    async with _async_client(_accepted) as client:
        with pytest.raises(CrawlutronAcceptedError):
            await client.get_crawl_result("abc")


async def test_valid_200_still_validates_normally():
    """Quiet: a well-formed success body still returns the validated model."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_CRAWL_BODY)

    async with _async_client(handler) as client:
        response = await client.get_crawl_result("abc")
    assert response.request_id == "abc"


_DEFAULTABLE_ENDPOINTS = (
    (
        "map_snapshot",
        "SiteMapResponse",
        lambda client: client.map_snapshot(MapRequest(url="https://example.test/")),
    ),
    ("list_jobs", "JobListResponse", lambda client: client.list_jobs()),
    ("list_watches", "WatchListResponse", lambda client: client.list_watches()),
    ("health", "HealthResponse", lambda client: client.health()),
)

_MALFORMED_SUCCESS_BODIES = (
    pytest.param({"content": b"<html>secret-body</html>"}, id="non-json"),
    pytest.param({"json": ["not", "an", "object"]}, id="non-object-json"),
    pytest.param({"json": "text-body"}, id="json-string"),
)


def _malformed_handler(response_kwargs):
    return lambda _request: httpx.Response(200, **response_kwargs)


@pytest.mark.parametrize("door", ["sync", "async"])
@pytest.mark.parametrize("response_kwargs", _MALFORMED_SUCCESS_BODIES)
@pytest.mark.parametrize(("endpoint", "model_name", "call"), _DEFAULTABLE_ENDPOINTS)
async def test_defaultable_endpoint_malformed_200_raises_typed(
    door, response_kwargs, endpoint, model_name, call
):
    """Mutant: empty-object fallback or skipped strict decode succeeds for defaultable models."""
    del endpoint
    handler = _malformed_handler(response_kwargs)
    if door == "sync":
        with _sync_client(handler) as client, pytest.raises(CrawlutronError) as caught:
            call(client)
    else:
        async with _async_client(handler) as client:
            with pytest.raises(CrawlutronError) as caught:
                await call(client)
    _assert_invalid_response(caught.value, model_name)
