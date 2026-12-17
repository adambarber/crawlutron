"""Shared doubles and walk runners for the RedirectWalker test modules."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport.redirect_walker import RedirectWalker
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import make_fetch
from tests._fetcher_factories import ScriptedTransport
from tests._policy_factories import canonical

ORIGINAL = canonical("http://a.com/x")
TARGET = canonical("http://a.com/y")


class _CookieStore:
    """The injected ``store_cookies`` seam; records each (url, headers) planting."""

    def __init__(self) -> None:
        self.calls: list[tuple[NormalizedUrl, dict[str, str]]] = []

    async def __call__(self, url: NormalizedUrl, headers: Mapping[str, str]) -> None:
        self.calls.append((url, dict(headers)))


def _result(
    status: int = 200,
    *,
    url: NormalizedUrl = ORIGINAL,
    final_url: NormalizedUrl | None = None,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    location: str | None = None,
) -> HttpFetchResult:
    """One hop result; headers are what the walker captures cookies from."""
    merged = dict(headers or {})
    if location is not None:
        merged["location"] = location
    return make_fetch(
        status=status,
        body=body,
        url=url,
        final_url=final_url if final_url is not None else url,
        headers=merged,
    )


def _redirect(location: str = "/y", url: NormalizedUrl = ORIGINAL) -> HttpFetchResult:
    return _result(302, url=url, final_url=url, headers={"set-cookie": "hop=1"}, location=location)


def _terminal(
    body: bytes = b"ok",
    url: NormalizedUrl = TARGET,
    headers: dict[str, str] | None = None,
) -> HttpFetchResult:
    return _result(200, url=url, final_url=url, body=body, headers=headers)


async def _run_walk(
    script: Sequence[HttpFetchResult | BaseException],
    *,
    max_bytes: int = 1024,
    url: NormalizedUrl = ORIGINAL,
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 10.0,
    store: _CookieStore | None = None,
) -> tuple[HttpFetchResult | None, ScriptedTransport, _CookieStore]:
    """Build the walker's doubles, run one walk, return result plus doubles."""
    transport = ScriptedTransport(list(script))
    store = _CookieStore() if store is None else store
    walker = RedirectWalker(transport, store_cookies=store)
    result = await walker.walk(
        url,
        headers if headers is not None else {},
        timeout_seconds,
        max_bytes=max_bytes,
    )
    return result, transport, store
