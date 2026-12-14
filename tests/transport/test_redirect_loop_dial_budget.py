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
from crawlutron.transport.redirect_walker import RedirectWalker
from crawlutron.transport.transport import FetchRequest
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble, make_fetch
from tests._fetcher_factories import _void_store_cookies
from tests._policy_factories import canonical

_LOOP_HOME = "http://loop.example/"
# MAX_REDIRECT_HOPS (5) plus the final hop, pinned as a literal so a cap change cannot
# move both sides; one copy, so the two rows below cannot drift apart.
_DIAL_BUDGET = 6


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
    # MAX_REDIRECT_HOPS is 5, pinned as a literal in `_DIAL_BUDGET`: reading the
    # guarded constant would let a cap change move both sides together.
    assert transport.dials == _DIAL_BUDGET


async def test_the_cffi_arm_never_hands_a_loop_to_the_fallback(monkeypatch):
    """Killer mutant: letting the generic handler in ``cffi_fetch`` catch the loop.

    Returning None there hands the identical chain to the httpx fallback, so the
    fallback's dial count -- zero when the verdict propagates -- is the oracle.
    """
    cffi = _LoopTransport()
    fallback = _LoopTransport()
    monkeypatch.setattr(fetchers_module, "CffiTransport", lambda *, release_stream_noblock=None: cffi)
    monkeypatch.setattr(fetchers_module, "HttpxTransport", lambda *, clock=None: fallback)

    with pytest.raises(httpx.TooManyRedirects):
        await fetchers_module.default_http_fetcher(canonical(_LOOP_HOME), {}, 10.0, 4096, impersonate=True)

    assert cffi.dials == _DIAL_BUDGET, "the cffi arm dialed a different budget"
    assert fallback.dials == 0, "the loop was handed to the httpx fallback for a second walk"
