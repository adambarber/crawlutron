"""A redirect loop is the origin's page verdict: one walk, dialed hops+1 times.

The retry policy re-walked the whole chain because the taxonomy called the loop
transient, and the cffi arm called it a transport failure and re-walked again.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport import fetchers as fetchers_module
from crawlutron.transport.fetch_policy import fetch_with_retries
from crawlutron.transport.pinned_transport import MAX_REDIRECT_HOPS
from crawlutron.transport.redirect_walker import RedirectWalker
from crawlutron.transport.transport import FetchRequest
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble, make_fetch
from tests._fetcher_factories import _void_store_cookies
from tests._policy_factories import canonical

_LOOP_HOME = "http://loop.example/"


class _LoopTransport:
    """Every hop answers the same 302; ``dials`` is the only observation."""

    def __init__(self) -> None:
        self.dials = 0

    async def fetch(self, request: FetchRequest, *, max_bytes: int) -> HttpFetchResult:
        self.dials += 1
        return make_fetch(
            status=302,
            headers={"location": _LOOP_HOME},
            url=request.url.raw,
            final_url=request.url.raw,
        )


async def test_the_retry_policy_never_re_walks_a_redirect_loop():
    """Killer mutant: restoring too_many_redirects to TRANSIENT_CLASSIFICATIONS.

    Every extra pass is a full re-walk of the chain, so the dial count moves.
    """
    transport = _LoopTransport()
    walker = RedirectWalker(transport, _void_store_cookies)

    async def answer(
        url: NormalizedUrl, headers: dict[str, str], timeout_seconds: float, max_content_length: int
    ) -> HttpFetchResult:
        result = await walker.walk(url, headers, timeout_seconds, max_bytes=max_content_length)
        assert result is not None
        return result

    with pytest.raises(httpx.TooManyRedirects):
        await fetch_with_retries(
            FetcherDouble(answer, answer_is_response=True), canonical(_LOOP_HOME), {}, 10.0, max_retries=2
        )
    assert transport.dials == MAX_REDIRECT_HOPS + 1


async def test_the_cffi_arm_reports_a_loop_as_the_page_verdict(monkeypatch):
    """Killer mutant: letting the generic handler in ``cffi_fetch`` catch it.

    Returning None there hands the same chain to the httpx fallback to re-walk.
    """
    transport = _LoopTransport()
    monkeypatch.setattr(fetchers_module, "CffiTransport", lambda **kwargs: transport)
    with pytest.raises(httpx.TooManyRedirects):
        await fetchers_module.cffi_fetch(canonical(_LOOP_HOME), {}, 10.0, 4096)
    assert transport.dials == MAX_REDIRECT_HOPS + 1
