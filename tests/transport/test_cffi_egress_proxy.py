"""The pooled curl_cffi path egresses through the loopback proxy, never a pinned IP."""

from __future__ import annotations

import pytest

from crawlutron.runtime import process_state
from crawlutron.transport import pooled_cffi
from crawlutron.vocabulary.strategies import CFFI_IMPERSONATE_TARGET
from tests._egress_harness import (
    LOGICAL,
    PUBLIC_IP,
    fetch_through_proxy,
    proxy_refusing_dials,
    reset_pools,
)
from tests._policy_factories import canonical

BODY = b"through-proxy-cffi"
STANDARD_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(BODY)).encode() + b"\r\n\r\n" + BODY


async def test_cffi_fetch_egresses_through_proxy_with_logical_identity(monkeypatch) -> None:
    """The cffi session forwards via the proxy; the proxy pins and dials the IP."""
    result, seen, origin_capture = await fetch_through_proxy(
        monkeypatch,
        pooled_module=pooled_cffi,
        response=STANDARD_RESPONSE,
        impersonate=True,
        max_content_length=1024,
    )
    assert result.status_code == 200
    assert result.body == BODY
    assert seen == [(PUBLIC_IP, 80)]
    assert b"Host: " + LOGICAL.encode() in origin_capture[0]
    assert PUBLIC_IP.encode() not in origin_capture[0]


class _ConstructionProbe:
    """A pooled-client stand-in that records session-construction kwargs."""

    def __init__(self) -> None:
        self._bound_loop: object = None

    async def close(self) -> None:
        return None

    async def aclose(self) -> None:
        return None


async def test_pooled_cffi_session_carries_proxy_and_refuses_ambient_env(monkeypatch) -> None:
    """The shared session is born with the loopback proxy and trust_env disabled."""
    observed: dict[str, object] = {}

    def factory(**kwargs: object) -> _ConstructionProbe:
        observed.update(kwargs)
        return _ConstructionProbe()

    monkeypatch.setattr(pooled_cffi.cffi_requests, "AsyncSession", factory)
    process_state.reset_all_process_state()
    try:
        assert pooled_cffi.get_cffi_session() is not None
    finally:
        await reset_pools()

    proxy_url = observed["proxy"]
    assert isinstance(proxy_url, str) and proxy_url.startswith("http://127.0.0.1:")
    assert observed["trust_env"] is False
    assert observed["impersonate"] == CFFI_IMPERSONATE_TARGET
    assert observed["discard_cookies"] is True
    assert "curl_options" not in observed


async def test_cffi_proxy_dial_failed_marker_raises_transport_exception(monkeypatch) -> None:
    """A proxy dial-failed refusal is a transport failure, not a 502 page."""
    from curl_cffi.requests.exceptions import RequestException

    from crawlutron.transport.cffi_transport import CffiTransport
    from crawlutron.transport.transport import FetchRequest

    async with proxy_refusing_dials(monkeypatch, pooled_cffi):
        request = FetchRequest(
            headers={"Host": LOGICAL},
            url=canonical(f"http://{LOGICAL}/page"),
            timeout_seconds=10.0,
        )
        with pytest.raises(RequestException, match="egress proxy could not reach the pinned target"):
            await CffiTransport().fetch(request, max_bytes=1024)
