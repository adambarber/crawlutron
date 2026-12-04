"""A cancelled browser close must keep its handle reachable for a retry.

The retry is the only path that can still close the stranded process.
"""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from crawlutron.transport.browser_driver import BrowserDriver
from crawlutron.transport.render_page import RenderPage


class _Handle:
    """The launched-browser double; the driver only calls ``new_page`` on it."""

    def __init__(self, *, is_connected: bool = True) -> None:
        self.connected = is_connected
        self.pages = 0

    def is_connected(self) -> bool:
        return self.connected

    async def new_page(self, **kwargs: object) -> RenderPage:
        self.pages += 1
        return cast(RenderPage, object())


class _SignalledCM:
    """``__aexit__`` signals it started, then hangs on its first call: the close window."""

    def __init__(self, browser: _Handle, *, hang_first: bool = True) -> None:
        self.browser = browser
        self.hang_first = hang_first
        self.exiting = asyncio.Event()
        self.exit_calls = 0

    async def __aenter__(self) -> object:
        return self.browser

    async def __aexit__(self, *exc: object) -> None:
        self.exit_calls += 1
        self.exiting.set()
        if self.hang_first and self.exit_calls == 1:
            await asyncio.Event().wait()


async def _launched(cm: _SignalledCM) -> BrowserDriver:
    """A driver that has launched ``cm``'s browser through its public door."""
    driver = BrowserDriver(browser_factory=lambda **kwargs: cm)
    await driver.open_page(None)
    return driver


async def _close_and_cancel(driver: BrowserDriver, cm: _SignalledCM) -> None:
    closing = asyncio.create_task(driver.close())
    await cm.exiting.wait()
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing


async def test_a_cancelled_close_keeps_the_handle_reachable() -> None:
    cm = _SignalledCM(_Handle())
    driver = await _launched(cm)
    await _close_and_cancel(driver, cm)
    assert driver.browser is cm.browser, "a cancelled close dropped the only handle to a live process"


async def test_a_retry_closes_the_browser_a_cancelled_close_left_behind() -> None:
    cm = _SignalledCM(_Handle())
    driver = await _launched(cm)
    await _close_and_cancel(driver, cm)
    await driver.close()
    assert cm.exit_calls == 2, "the retry never re-entered the teardown the cancel abandoned"
    assert driver.browser is None, "a completed close left the handle behind"


async def test_a_second_close_after_a_successful_one_does_not_re_exit() -> None:
    cm = _SignalledCM(_Handle(), hang_first=False)
    driver = await _launched(cm)
    await driver.close()
    await driver.close()
    assert cm.exit_calls == 1, f"a second close re-entered a finished teardown: {cm.exit_calls}"


async def test_an_acquire_after_a_cancelled_close_does_not_launch_again() -> None:
    launches: list[_SignalledCM] = []

    def factory(**kwargs: object) -> _SignalledCM:
        launches.append(_SignalledCM(_Handle()))
        return launches[-1]

    driver = BrowserDriver(browser_factory=factory)
    await driver.open_page(None)
    await _close_and_cancel(driver, launches[0])
    await driver.open_page(None)
    assert len(launches) == 1, f"an acquire after a cancelled close launched again: {len(launches)}"
