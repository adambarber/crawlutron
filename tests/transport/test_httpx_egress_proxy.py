"""The pooled httpx path egresses through the loopback proxy, never a pinned IP."""

from __future__ import annotations

import httpx

from crawlutron.runtime import process_state
from crawlutron.transport import http_client_pool, pooled_clients
from crawlutron.transport.transport import FetchRequest
from tests._egress_harness import PUBLIC_IP, fetch_through_proxy, reset_pools
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

LOGICAL = "logical.example"
BODY = b"through-proxy"
STANDARD_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 13\r\n\r\n" + BODY


async def test_httpx_fetch_egresses_through_proxy_with_logical_identity(monkeypatch) -> None:
    """The pooled client CONNECTs/forwards via the proxy; the proxy pins and dials."""
    result, seen, origin_capture = await fetch_through_proxy(
        monkeypatch, pooled_module=pooled_clients, response=STANDARD_RESPONSE
    )
    assert result.status_code == 200
    assert result.body == BODY
    assert seen == [(PUBLIC_IP, 80)]
    assert b"Host: " + LOGICAL.encode() in origin_capture[0]
    assert PUBLIC_IP.encode() not in origin_capture[0]


async def test_admitted_http_origin_cannot_spoof_the_refusal_marker(monkeypatch) -> None:
    """An origin's injected refusal header never becomes a facade ConnectError."""
    spoofed = (
        b"HTTP/1.1 200 OK\r\nContent-Length: 13\r\nx-crawlutron-egress-refusal: dial-failed\r\n\r\n" + BODY
    )
    result, _, _ = await fetch_through_proxy(monkeypatch, pooled_module=pooled_clients, response=spoofed)
    assert result.status_code == 200
    assert result.body == BODY


async def test_oversized_spoofed_header_block_is_failed_closed(monkeypatch) -> None:
    """An over-cap origin head carrying the refusal marker is refused, not forwarded."""
    oversized = (
        b"HTTP/1.1 200 OK\r\nx-crawlutron-egress-refusal: dial-failed\r\nX-Big: "
        + b"A" * 200000
        + b"\r\nContent-Length: 13\r\n\r\n"
        + BODY
    )
    result, _, _ = await fetch_through_proxy(monkeypatch, pooled_module=pooled_clients, response=oversized)
    assert result.status_code == 502
    assert "x-crawlutron-egress-refusal" not in result.headers
    assert result.body == b""


async def test_pooled_httpx_stream_hands_the_logical_url_to_httpx(monkeypatch) -> None:
    """The facade dials the logical URL; the IP rewrite stays with cffi/browser."""
    observed: dict[str, object] = {}
    requests: list[httpx.Request] = []

    async def record(request: httpx.Request) -> None:
        requests.append(request)

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    real_client = httpx.AsyncClient

    def factory(**kwargs: object) -> httpx.AsyncClient:
        observed.update(kwargs)
        return real_client(transport=httpx.MockTransport(respond), event_hooks={"request": [record]})

    monkeypatch.setattr(pooled_clients.httpx, "AsyncClient", factory)
    process_state.reset_all_process_state()
    try:
        facade = http_client_pool.get_async_http_client()
        request = FetchRequest(
            headers={"Host": LOGICAL},
            url=canonical(f"https://{LOGICAL}/secret"),
            timeout_seconds=5.0,
        )
        async with facade.stream("GET", request):
            pass
    finally:
        await reset_pools()
    proxy_url = observed["proxy"]
    assert isinstance(proxy_url, str) and proxy_url.startswith("http://127.0.0.1:")
    assert observed["trust_env"] is False
    assert requests[0].url.host == LOGICAL
    assert requests[0].url.host != PUBLIC_IP


def test_real_egress_proxy_url_starts_and_resets() -> None:
    """The sync seam reuses a live listener and drops it on reset."""
    from urllib.parse import urlsplit

    from crawlutron.transport import egress_proxy_runtime as runtime

    process_state.reset_all_process_state()
    try:
        url = runtime.egress_proxy_url(UNRESTRICTED_HOST_POLICY)
        parts = urlsplit(url)
        assert parts.scheme == "http" and parts.hostname == "127.0.0.1"
        assert runtime.has_egress_proxy() is True
        assert runtime.egress_proxy_url(UNRESTRICTED_HOST_POLICY) == url
    finally:
        process_state.reset_all_process_state()
    assert runtime.has_egress_proxy() is False
