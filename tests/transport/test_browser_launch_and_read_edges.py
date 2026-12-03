"""A cancelled launch and a wedged text read must not vanish silently.

An ``__aenter__`` that never returns still launched a browser; a text read that
times out is a deadline, not an empty page.
"""

from __future__ import annotations

import asyncio

import pytest

from crawlutron.transport import timeouts as transport_timeouts
from crawlutron.transport.browser import BrowserRenderer
from crawlutron.transport.browser_driver import BrowserDriver
from tests._browser_doubles import BrowserFakePage


class _HangingContextManager:
    """A factory wrapper whose enter never returns, counting both halves."""

    def __init__(self) -> None:
        self.enters = 0
        self.exits = 0
        self.entered = asyncio.Event()

    async def __aenter__(self) -> object:
        self.enters += 1
        self.entered.set()
        await asyncio.Event().wait()
        return None

    async def __aexit__(self, *exc: object) -> object:
        self.exits += 1
        return False


async def test_a_cancelled_enter_still_exits_the_context_manager() -> None:
    cm = _HangingContextManager()
    driver = BrowserDriver(browser_factory=lambda **_kw: cm)

    try:
        await asyncio.wait_for(driver.open_page({}), 0.05)
    except TimeoutError:
        pass  # the enter was cancelled; the leaked exit is the assertion below

    assert cm.enters == 1
    assert cm.exits == 1, "a cancelled enter never got its exit: the launch leaked"


class _WedgedTextPage(BrowserFakePage):
    """A page whose innerText read never returns."""

    async def evaluate(self, expression, *a, **k):
        await asyncio.Event().wait()
        return ""


@pytest.fixture(autouse=True)
def _injected_ceiling(monkeypatch):
    monkeypatch.setattr(transport_timeouts, "EVALUATE_CEILING_SECONDS_OVERRIDE", 0.1)


async def test_a_wedged_text_read_is_a_deadline_not_an_empty_page() -> None:
    with pytest.raises(Exception) as refusal:
        await BrowserRenderer.extract_text(_WedgedTextPage())

    assert type(refusal.value).__name__ == "TimeoutError", type(refusal.value).__name__
