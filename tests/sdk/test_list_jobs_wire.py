"""The SDK's job listing: ``limit``/``offset`` reach the wire, and a boolean never does.

Split out of ``test_sdk_client.py`` because that module sits at the 500-line ceiling;
the seam is the one endpoint whose query string is built by hand.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from crawlutron_sdk import CrawlutronClient

_HANDLER = Callable[[httpx.Request], httpx.Response]


def _capturing(payload: dict[str, object]) -> tuple[list[httpx.Request], _HANDLER]:
    captured: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=payload)

    return captured, capture


@pytest.mark.asyncio
async def test_list_jobs_passes_limit_offset_and_omits_default():
    """A set knob becomes a query param; an unset limit is absent rather than empty."""
    captured, handler = _capturing({"jobs": [], "total": 0})
    async with CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test") as client:
        await client.list_jobs(limit=10, offset=5)
        await client.list_jobs(limit=20)
    assert dict(captured[0].url.params) == {"limit": "10", "offset": "5"}
    assert dict(captured[1].url.params) == {"limit": "20"}


@pytest.mark.asyncio
async def test_a_boolean_list_jobs_knob_never_reaches_the_wire():
    """Kills a query builder that forwards ``?limit=True`` for the service to answer 422.

    ``bool`` is an ``int`` subclass, so only the query door stops it; the refusal
    happens before any HTTP attempt, which is why the handler sees nothing.
    """
    captured, handler = _capturing({"jobs": [], "total": 0})
    async with CrawlutronClient(transport=httpx.MockTransport(handler), base_url="http://test") as client:
        with pytest.raises(ValueError, match="boolean"):
            await client.list_jobs(limit=True)
        with pytest.raises(ValueError, match="boolean"):
            await client.list_jobs(offset=True)
    assert captured == []
