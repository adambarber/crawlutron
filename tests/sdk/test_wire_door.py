"""The one wire-client door: base-URL normalisation, the auth map, and the client itself.

The SDK's clients and the relay apps dial the same service; these tests pin that they
share one construction shape instead of each re-typing it.
"""

from __future__ import annotations

import httpx

from crawlutron_sdk import wire
from crawlutron_sdk.wire import DEFAULT_BASE_URL, Endpoint


def test_a_base_url_loses_its_trailing_slash() -> None:
    """``/v1/crawl`` joins without doubling the separator, for one and many slashes."""
    assert wire.normalized_base_url("http://service:8765/") == "http://service:8765"
    assert wire.normalized_base_url("http://service:8765//") == "http://service:8765"
    assert wire.normalized_base_url("http://service:8765") == "http://service:8765"


def test_an_endpoint_normalises_its_address_at_construction() -> None:
    """The stored address is already normalised, so no caller re-derives it."""
    endpoint = Endpoint("http://service:8765/")
    assert endpoint.base_url == "http://service:8765"
    assert Endpoint().base_url == DEFAULT_BASE_URL


def test_an_anonymous_client_sends_no_auth_header() -> None:
    """``None`` is anonymous: the header is absent, not an empty value."""
    assert wire.api_key_headers(None) == {}
    assert wire.api_key_headers("k3y") == {"X-API-Key": "k3y"}


def test_an_empty_string_key_is_sent_verbatim() -> None:
    """An empty key is the caller's opaque value, never silently dropped."""
    assert wire.api_key_headers("") == {"X-API-Key": ""}


async def test_the_endpoint_client_carries_the_url_the_auth_and_the_transport() -> None:
    """One endpoint yields a client whose every knob came from its arguments."""
    endpoint = Endpoint(
        "http://service:8765/",
        "k3y",
        timeout=12.0,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    client = endpoint.async_client()
    try:
        assert str(client.base_url) == "http://service:8765"
        assert client.headers["X-API-Key"] == "k3y"
        assert client.timeout == httpx.Timeout(12.0)
    finally:
        await client.aclose()


async def test_an_unkeyed_endpoint_still_dials_the_normalised_base_url() -> None:
    """The anonymous path is the same door with no header."""
    client = Endpoint("http://service:8765/").async_client()
    try:
        assert str(client.base_url) == "http://service:8765"
        assert "X-API-Key" not in client.headers
    finally:
        await client.aclose()


def test_the_sync_client_is_the_same_door_as_the_async_one() -> None:
    """The blocking twin normalises, sends the same auth map, and dials the given transport."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    client = wire.sync_client(
        "http://service:8765/",
        "k3y",
        timeout=12.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        assert str(client.base_url) == "http://service:8765"
        assert client.headers["X-API-Key"] == "k3y"
        assert client.timeout == httpx.Timeout(12.0)
        client.get("/health")
        assert [str(request.url) for request in seen] == ["http://service:8765/health"]
    finally:
        client.close()


def test_the_sync_client_is_anonymous_without_a_key() -> None:
    """No key is the same absent header on the blocking door."""
    client = wire.sync_client("http://service:8765/")
    try:
        assert str(client.base_url) == "http://service:8765"
        assert "X-API-Key" not in client.headers
    finally:
        client.close()
