"""Concurrent open_page calls launch exactly one browser, guarded by one lock."""

import asyncio

from crawlutron.transport.browser_driver import BrowserDriver


class _BrowserDouble:
    """A browser double whose liveness the test flips to simulate an
    external close; ``new_page`` hands out a stub page."""

    def __init__(self):
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected

    async def new_page(self, **_kwargs):
        return _StubPage()


class _StubPage:
    async def close(self):
        return None


class _YieldingContextManager:
    """``__aenter__`` yields once so a concurrent acquire interleaves at the
    check point; without the lock both callers launch before either assigns."""

    def __init__(self, browser):
        self.browser = browser

    async def __aenter__(self):
        await asyncio.sleep(0)
        return self.browser

    async def __aexit__(self, *_):
        return None


def _counting_driver():
    """Launch-counting driver; its factory yields on entry so a concurrent
    acquire deterministically interleaves at the check point."""
    launches: list[None] = []
    latest: list[_BrowserDouble] = []

    def factory(**_kwargs):
        launches.append(None)
        browser = _BrowserDouble()
        latest.append(browser)
        return _YieldingContextManager(browser)

    driver = BrowserDriver(browser_factory=factory, max_browser_renders=100)
    return driver, launches, latest


async def test_concurrent_open_page_launches_exactly_one_browser():
    driver, launches, _latest = _counting_driver()
    await asyncio.gather(driver.open_page({}), driver.open_page({}))
    assert len(launches) == 1, "two concurrent open_page calls must launch one browser"
    assert driver.browser is not None
    await driver.close()


async def test_close_racing_open_page_leaves_driver_usable():
    driver, launches, _latest = _counting_driver()
    await asyncio.gather(driver.open_page({}), driver.close())
    await driver.open_page({})
    assert len(launches) == 2, "close and reopen launch exactly one browser each"
    assert driver.browser is not None
    await driver.close()


async def test_direct_acquire_browser_is_equally_locked():
    # ``bypass`` is never bound to a BrowserDriver(...) call, so the gate sees
    # an untyped local; the call below is still the real second acquisition path.
    bypass, launches, _latest = _counting_driver()
    await asyncio.gather(bypass.open_page({}), bypass._acquire_browser({}))
    assert len(launches) == 1, "the direct acquisition path is locked too"
    await bypass.close()


async def test_open_page_on_live_browser_adds_zero_launches():
    driver, launches, _latest = _counting_driver()
    await driver.open_page({})
    assert len(launches) == 1
    await asyncio.gather(driver.open_page({}), driver.open_page({}))
    assert len(launches) == 1, "a live browser is reused: zero additional launches"
    assert driver.reused is True
    await driver.close()


async def test_closed_browser_relaunches_exactly_once():
    driver, launches, latest = _counting_driver()
    await driver.open_page({})
    assert len(launches) == 1
    latest[-1].connected = False  # the browser died underneath the driver
    await asyncio.gather(driver.open_page({}), driver.open_page({}))
    assert len(launches) == 2, "exactly one relaunch after an external close"
    assert driver.browser is not None
    assert latest[-1].connected is True
    await driver.close()
