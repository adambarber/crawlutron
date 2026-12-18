"""Egress proxy: refuse absolute-form https and strip Proxy-* hop headers (#2404)."""

from __future__ import annotations

from crawlutron.safety.header_authority import refusal_reason
from tests._egress_harness import (
    dial_to,
    origin_server,
    pin_public_resolution,
    proxy_exchange,
    running_proxy,
)

_NO_CONTENT = b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n"


async def test_absolute_form_https_is_refused_before_dialing(monkeypatch) -> None:
    """Mutant: admitting https in _forward dials the origin and writes plaintext."""
    pin_public_resolution(monkeypatch)
    attempts: list[tuple[str, int]] = []
    async with running_proxy(dial_to(1, attempts)) as proxy:
        reply = await proxy_exchange(
            proxy.port, b"GET https://example.com/secret HTTP/1.1\r\nHost: example.com\r\n\r\n"
        )
    assert reply.startswith(b"HTTP/1.1 400"), reply
    assert attempts == []


async def test_proxy_hop_headers_are_not_forwarded_to_the_origin(monkeypatch) -> None:
    """Mutant: dropping the proxy-header filter forwards credentials to the origin."""
    pin_public_resolution(monkeypatch)
    seen: list[bytes] = []
    raw = (
        b"GET http://example.com/check HTTP/1.1\r\nHost: example.com\r\n"
        b"Proxy-Authorization: Basic c2VjcmV0\r\n"
        b"Proxy-Connection: keep-alive\r\n"
        b"X-Kept: yes\r\n\r\n"
    )
    async with origin_server(seen, response=_NO_CONTENT) as origin_port:
        async with running_proxy(dial_to(origin_port, [])) as proxy:
            reply = await proxy_exchange(proxy.port, raw)
    assert reply.startswith(b"HTTP/1.1 204"), reply
    forwarded = seen[0].lower()
    assert b"x-kept: yes" in forwarded
    assert b"proxy-authorization" not in forwarded
    assert b"c2VjcmV0" not in forwarded
    assert b"proxy-connection" not in forwarded


def test_header_authority_refuses_both_proxy_hop_names() -> None:
    """Mutant: removing a proxy hop header from the refusal table admits it as policy input."""
    assert refusal_reason("proxy-authorization") is not None
    assert refusal_reason("proxy-connection") is not None


def test_authority_proxy_strip_list_names_both_headers() -> None:
    """Mutant: weakening the shared strip source lets one proxy header drift back in."""
    from crawlutron.safety.header_authority import PROXY_FORWARD_STRIP_HEADERS

    assert PROXY_FORWARD_STRIP_HEADERS == frozenset({"proxy-authorization", "proxy-connection"})


def test_egress_strip_prefixes_are_derived_from_header_authority() -> None:
    """Mutant: hardcoding the strip list in egress_proxy lets the two sources disagree."""
    from crawlutron.safety.header_authority import PROXY_FORWARD_STRIP_HEADERS
    from crawlutron.transport import egress_proxy

    expected = tuple(f"{name}:".encode("ascii") for name in sorted(PROXY_FORWARD_STRIP_HEADERS))
    assert egress_proxy.PROXY_FORWARD_STRIP_PREFIXES == expected
