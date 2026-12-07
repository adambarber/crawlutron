"""The DNS-rebinding Origin guard: hostile Origins refused, loopback forms pass.

The guard is owned by the REST transport and applied to every surface; curl,
bots and agents send no Origin, so absent stays allowed (#224).
"""

from __future__ import annotations

import pytest


async def test_rest_get_with_hostile_origin_is_rejected(async_client):
    """A cross-origin browser Origin on a REST GET must be refused, not served."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403


async def test_rest_get_hostile_origin_returns_the_envelope(async_client):
    """The REST surface keeps the envelope body; only /mcp answers with JSON-RPC (#326)."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://evil.example"})
    assert resp.status_code == 403
    body = resp.json()
    assert set(body) == {"code", "message", "details"}
    assert body["code"] == "origin_not_allowed"
    assert "jsonrpc" not in body


async def test_rest_get_without_origin_allowed(async_client):
    """Tooling that sends no Origin (curl, bots, agents) keeps working."""
    resp = await async_client.get("/v1/capabilities")
    assert resp.status_code == 200


async def test_rest_get_with_loopback_origin_allowed(async_client):
    """A same-origin (loopback) browser request is permitted."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://127.0.0.1:8080"})
    assert resp.status_code == 200


async def test_rest_get_with_another_loopback_address_allowed(async_client):
    """127.0.0.0/8 is all loopback: an operator bound to 127.0.0.2 must not 403 every browser."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://127.0.0.2:8765"})
    assert resp.status_code == 200


async def test_rest_get_with_loopback_lookalike_origin_is_rejected(async_client):
    """A hostname that merely starts with a loopback name is not loopback."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://127.0.0.1.evil.example"})
    assert resp.status_code == 403


async def test_rest_get_with_private_non_loopback_origin_is_rejected(async_client):
    """Private-range is LAN-reachable, not local: 10/8 must stay refused."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://10.1.2.3:8765"})
    assert resp.status_code == 403


async def test_rest_get_with_non_http_scheme_origin_is_rejected(async_client):
    """Only browser http(s) origins are judged; any other scheme is refused."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "ftp://127.0.0.1"})
    assert resp.status_code == 403


async def test_rest_get_with_ipv6_loopback_origin_allowed(async_client):
    """[::1] is loopback: the IPv6 spelling must not be refused after the move."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://[::1]:8765"})
    assert resp.status_code == 200


async def test_rest_get_with_a_trailing_dot_loopback_origin_allowed(async_client):
    """A FQDN trailing dot names the same host: ``localhost.`` resolves to loopback."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://localhost.:8765"})
    assert resp.status_code == 200


async def test_rest_get_with_ipv4_mapped_origin_allowed(async_client):
    """[::ffff:127.0.0.1] reaches loopback: the verdict comes from classify's unwrap."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://[::ffff:127.0.0.1]:8765"})
    assert resp.status_code == 200


async def test_rest_get_with_userinfo_smuggled_host_is_rejected(async_client):
    """The host after @ is what a browser dials: 127.0.0.1@evil.example is evil."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://127.0.0.1@evil.example"})
    assert resp.status_code == 403


async def test_rest_get_with_unparsable_origin_is_rejected(async_client):
    """A malformed Origin (unclosed IPv6 bracket) is refused, never a 500."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://[::1"})
    assert resp.status_code == 403


async def test_rest_get_with_an_invalid_octal_origin_is_rejected(async_client):
    """``08`` is no octal number: the classifier's parse failure is a refusal, not a 500."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://08.0.0.1"})
    assert resp.status_code == 403


@pytest.mark.parametrize("origin", ["http://2130706433", "http://0177.0.0.1"])
async def test_rest_get_with_a_resolver_numeric_loopback_origin_allowed(async_client, origin):
    """Resolvers dial these spellings to 127.0.0.1; the exact-string set refused them."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": origin})
    assert resp.status_code == 200


async def test_rest_get_with_non_loopback_ipv6_origin_is_rejected(async_client):
    """IPv6 is not blanket-loopback: [::2] is a real, non-local address."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://[::2]"})
    assert resp.status_code == 403


async def test_rest_get_with_a_nat64_origin_is_rejected(async_client):
    """NAT64 is deliberately never local: its embedded IPv4 is reached only via a translator."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://[64:ff9b::7f00:1]"})
    assert resp.status_code == 403


async def test_hostile_origin_403_does_not_echo_the_origin_header(async_client):
    """#655: the details bag must not launder attacker-controlled header text
    back out -- the response names the code, never the caller's Origin value."""
    resp = await async_client.get("/v1/capabilities", headers={"Origin": "http://evil.example/<script>"})
    assert resp.status_code == 403
    body = resp.json()
    assert "http://evil.example/<script>" not in str(body)
    assert body["details"] == {}
