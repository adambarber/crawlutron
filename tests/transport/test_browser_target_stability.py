"""S4: browser handlers do not DNS-resolve; proxy owns rebinding (#540/#1364)."""

from __future__ import annotations

import socket

from safe_url.host_policy import reset_private_target_memo
from tests._assertions import block_private_targets
from tests._browser_doubles import FakeRequest, FakeRoute, ssrf_route_handler
from tests._browser_doubles import FakeWS as _FakeWS
from tests._policy_factories import UNRESTRICTED_HOST_POLICY


def _forbid_resolution(monkeypatch, reason: str) -> None:
    """Make every resolver path observable: the syscall is the one door all of them reach.

    A module attribute cannot stand in for this -- a caller that binds a resolver name at
    import time is invisible to a ``monkeypatch.setattr`` on the module that defines it.
    """
    block_private_targets(monkeypatch)
    reset_private_target_memo()

    def _no_resolve(*args, **kwargs):
        raise AssertionError(reason)

    monkeypatch.setattr(socket, "getaddrinfo", _no_resolve)


async def test_https_subresource_continues_logical_url_without_browser_dns(monkeypatch) -> None:
    """S4: browser route handler does not DNS-resolve subresources; it admits
    via NormalizedUrl and continues with the logical URL. Proxy owns rebinding.

    Killer mutant: any resolver call on the continue path (direct import included).
    """
    _forbid_resolution(monkeypatch, "browser handler must not resolve DNS in S4")
    route = FakeRoute()
    await ssrf_route_handler()(route, FakeRequest("https://example.com/x", "document"))
    assert route.decision == "continue", route.decision
    assert route.continued_url == "https://example.com/x"


async def test_https_subresource_aborts_on_policy_denial(monkeypatch) -> None:
    """S4: NormalizedUrl admission remains fail-closed complement."""
    from crawlutron.transport.browser_targets import make_ssrf_route_handler
    from safe_url.host_policy import HostPolicy

    route = FakeRoute()
    handler = make_ssrf_route_handler(policy=HostPolicy.from_strings("allowed.test", ""))
    await handler(route, FakeRequest("https://evil.com/x", "document"))
    assert route.decision == "abort"


async def test_wss_target_forwards_without_browser_dns(monkeypatch) -> None:
    """S4: WS handler admits via NormalizedUrl and forwards; proxy owns DNS.

    Killer mutant: any resolver call on the forward path (direct import included).
    """
    from crawlutron.transport.browser_targets import make_ssrf_websocket_handler

    _forbid_resolution(monkeypatch, "browser WS handler must not resolve DNS in S4")
    ws = _FakeWS("wss://example.com/chat")
    handler = make_ssrf_websocket_handler(policy=UNRESTRICTED_HOST_POLICY)
    await handler(ws)
    assert ws.closed_count == 0
    assert ws.connect_calls == 1
