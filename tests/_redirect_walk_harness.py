"""Shared single-hop scripted redirect walk for transport tests."""

from __future__ import annotations

from crawlutron.transport.redirect_walker import RedirectWalker
from tests._fetch_doubles import make_fetch
from tests._fetcher_factories import ScriptedTransport, _void_store_cookies
from tests._policy_factories import canonical


def ok_redirect_transport() -> ScriptedTransport:
    """A scripted transport whose single hop is a 200 for http://example.com/."""
    return ScriptedTransport(
        [make_fetch(status=200, body=b"ok", url="http://example.com/", final_url="http://example.com/")]
    )


async def walk_once(transport: ScriptedTransport, headers: dict[str, str]) -> None:
    """Walk one redirect exchange for http://example.com/ with ``headers``."""
    await RedirectWalker(transport, _void_store_cookies).walk(canonical("http://example.com/"), headers, 10)


__all__ = ["ok_redirect_transport", "walk_once"]
