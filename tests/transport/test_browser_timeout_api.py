"""A library-raised timeout is still a navigation timeout.

Playwright's ``TimeoutError`` inherits ``Error``, never the builtin, so an
``isinstance`` probe classified every library timeout as ``unknown_error``.
"""

from __future__ import annotations

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from crawlutron.models.render_options import RenderOptions
from safe_url.normalized_url import NormalizedUrl
from tests._browser_doubles import BrowserFakePage, build_pinned_renderer
from tests._policy_factories import UNRESTRICTED_HOST_POLICY

_URL = "http://example.com/"


class _LibraryTimeoutPage(BrowserFakePage):
    """A page whose goto raises the exception the library itself raises."""

    async def goto(self, url, wait_until="load", **kwargs):
        self.goto_calls.append((url, kwargs))
        raise PlaywrightTimeoutError("Timeout 30000ms exceeded.")


async def _render(page, *, timeout_seconds: int, warmup_urls: list[str] | None = None):
    renderer = build_pinned_renderer(page, warmup_urls=warmup_urls or [])
    return await renderer.render(
        NormalizedUrl(_URL, policy=UNRESTRICTED_HOST_POLICY),
        RenderOptions(timeout_seconds=timeout_seconds, max_retries=0),
        policy=UNRESTRICTED_HOST_POLICY,
    )


def test_the_library_timeout_is_not_the_builtin_one() -> None:
    assert not issubclass(PlaywrightTimeoutError, TimeoutError), "the builtin probe would fire"


@pytest.mark.parametrize("timeout_seconds", [1, 60], ids=["under-the-library-default", "over-it"])
async def test_a_library_raised_timeout_is_a_navigation_timeout(timeout_seconds: int) -> None:
    result = await _render(_LibraryTimeoutPage(), timeout_seconds=timeout_seconds)
    assert result.classification == "navigation_timeout", result.classification


async def test_a_warmup_timeout_is_a_navigation_timeout() -> None:
    result = await _render(_LibraryTimeoutPage(), timeout_seconds=1, warmup_urls=[_URL + "warm"])
    assert result.classification == "navigation_timeout", result.classification
