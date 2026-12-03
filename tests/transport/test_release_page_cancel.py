"""A cancelled release must still close its page and count the render.

A client disconnect cancels the crawl mid-harvest, so a page handle dropped
before the close await completes leaks inside a still-live pooled browser (#1778).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import cast

import pytest

from crawlutron.transport.browser_render_phases import ReleasePlan, release_page
from crawlutron.transport.render_page import RenderPage
from tests._policy_factories import canonical

_URL = canonical("http://cancel-harvest.test/page")


class _SignalledContext:
    """``cookies()`` signals it started, then never answers: the harvest window."""

    def __init__(self) -> None:
        self.harvesting = asyncio.Event()

    async def cookies(self, url: str) -> list[dict[str, object]]:
        self.harvesting.set()
        await asyncio.Event().wait()
        return []


class _EmptyContext:
    """``cookies()`` answers at once, so the close is the only remaining phase."""

    async def cookies(self, url: str) -> list[dict[str, object]]:
        return []


@dataclass
class _Page:
    """A render page double carrying only the harvest context."""

    context: object


async def _release(
    page: RenderPage,
    *,
    closed: list[object],
    renders: list[int],
    close_page=None,
) -> None:
    async def record_close(p: RenderPage) -> None:
        closed.append(p)

    await release_page(
        ReleasePlan(page=page, url=_URL, profile={}),
        harvest_timeout=30,
        close_page=record_close if close_page is None else close_page,
        note_render=lambda: renders.append(1),
    )


async def test_a_cancel_landing_in_the_harvest_still_closes_the_page() -> None:
    context = _SignalledContext()
    closed: list[object] = []
    renders: list[int] = []
    release = asyncio.create_task(_release(cast(RenderPage, _Page(context)), closed=closed, renders=renders))
    await context.harvesting.wait()
    release.cancel()
    with pytest.raises(asyncio.CancelledError):
        await release
    assert closed, "a cancelled harvest dropped the close; the page lives on in the pooled browser"
    assert renders == [1], "a cancelled render skipped the recycle ratchet"


async def test_a_raising_close_still_advances_the_ratchet() -> None:
    renders: list[int] = []

    async def raising_close(p: RenderPage) -> None:
        raise RuntimeError("page already gone")

    with pytest.raises(RuntimeError):
        await _release(
            cast(RenderPage, _Page(_EmptyContext())),
            closed=[],
            renders=renders,
            close_page=raising_close,
        )
    assert renders == [1], "a raising page close skipped the recycle ratchet"
