"""Browser render edges: recycle teardown, challenge-wait polls, and liveness probes."""

import inspect
from collections.abc import Callable

from crawlutron.transport.browser_driver import BrowserDriver
from tests._browser_doubles import BrowserFakeContextManager
from tests._policy_factories import canonical


class _ExplodingContextManager:
    def __init__(self):
        self.exits = 0
        self.enters = 0

    async def __aenter__(self):
        self.enters += 1
        return _BrowserDouble()

    async def __aexit__(self, *args):
        self.exits += 1
        raise RuntimeError("teardown failed")


class _BrowserDouble:
    """The minimum a driver needs from a browser: one page, per open."""

    def __init__(self):
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected

    async def new_page(self, **_kwargs):
        return _page()


def _driver_with_exploding_cm(*, max_browser_renders: int = 1):
    """A driver whose browser context manager raises on exit; the contract is exactly one exit."""
    context_manager = _ExplodingContextManager()
    driver = BrowserDriver(
        browser_factory=lambda **_kwargs: context_manager,
        max_browser_renders=max_browser_renders,
    )
    return driver, context_manager


def _bare_renderer(**overrides):
    """A real ``BrowserRenderer`` with no browser factory; only the page is a double."""
    from crawlutron.transport.browser import BrowserRenderer

    return BrowserRenderer(**overrides)


def _bare_driver(**overrides):
    """The driver's counterpart to :func:`_bare_renderer`, for the page-facing steps."""
    return BrowserDriver(**overrides)


def _page(**stubs):
    """A page double whose only attributes are ``stubs``.

    Plain values return, exceptions raise, callables and awaitables answer; an
    unstaged method's absence means reaching one raises.
    """

    def _method(name: str, answer):
        async def _call(self, *args, **kwargs):
            if isinstance(answer, BaseException):
                raise answer
            given = answer(*args, **kwargs) if callable(answer) else answer
            if inspect.isawaitable(given):
                return await given
            return given

        _call.__name__ = name
        return _call

    return type("_StubPage", (), {name: _method(name, answer) for name, answer in stubs.items()})()


class _ChallengePage:
    """Page double answering ``evaluate`` by the JS asked; settles after N readyState polls."""

    def __init__(self, *, settle_on_poll: int = 1) -> None:
        self._ready_polls = 0
        self.settle_on_poll = settle_on_poll
        self._normal = False

    async def content(self) -> str:
        return (
            "<html><body>Normal page content</body></html>"
            if self._normal
            else "<html><body>Just a moment... checking your browser</body></html>"
        )

    async def evaluate(self, js: str, *args, **kwargs) -> str:
        if "readyState" in js:
            self._ready_polls += 1
            self._normal = self._ready_polls >= self.settle_on_poll
            return "complete" if self._normal else "loading"
        if "document.title" in js:
            return "Normal" if self._normal else "Just a moment..."
        return "Normal page content" if self._normal else "Just a moment... checking your browser"


def _sleeps() -> tuple[list[float], Callable[[float], None]]:
    """An injected clock that records every sleep the renderer performs."""
    captured: list[float] = []

    def record(seconds: float) -> None:
        captured.append(seconds)

    return captured, record


async def _challenge_wait_outcome(renderer, page):
    """Drive ``extract_with_challenge_wait`` asking for html and text."""
    options = type("obj", (), {"include_html": True, "include_text": True})()
    return await renderer.extract_with_challenge_wait(page, options)


class TestWorkerExtractorErrorDegrades:
    """The error branches of the browser strategy, across renderer and driver.

    Sorted by owner rather than by file: half moved onto the driver, and the
    class name is the pre-split module's.
    """

    async def test_recycle_releases_the_browser_it_replaces(self):
        """The per-render recycle path must drop the browser it is replacing.

        A distinct entry point from shutdown: the driver releases the old context
        manager en route to a replacement, and a raise there breaks every recycle.
        """
        driver, cm = _driver_with_exploding_cm(max_browser_renders=1)
        await driver.open_page({})
        driver.note_render()
        await driver.open_page({})
        assert cm.exits == 1, "the recycle path did not release the browser it replaced"

    async def test_close_keeps_the_handle_when_teardown_raises(self):
        """A raise is not a completed close, so the handle stays reachable (#1778)."""
        driver, cm = _driver_with_exploding_cm()
        await driver.open_page({})
        await driver.close()
        assert cm.exits == 1, "the close never attempted the teardown"
        assert driver.browser is not None, "a raising teardown forgot the handle it never released"

    async def test_browser_renderer_pdf_text_extractor_error(self):
        text = await _bare_renderer().pdf_text_extractor(
            canonical("http://127.0.0.1:1/nonexistent.pdf"), None
        )
        assert text == ""

    async def test_driver_capture_element_screenshots_error(self):
        calls = []

        def _record_then_fail(*_args, **_kwargs):
            calls.append("query_selector")
            raise Exception("capture failed")

        result = await _bare_driver().capture_element_screenshots(
            _page(query_selector=_record_then_fail), ["h1"]
        )
        assert result == [], "a best-effort per-element capture must swallow the failure"
        # The empty result is true of any implementation unless the loop is known to have run.
        assert calls == ["query_selector"], "the selector was never attempted"

    async def test_driver_flatten_shadow_dom_error(self):
        calls = []

        def _record_then_fail(*_args, **_kwargs):
            calls.append("evaluate")
            raise Exception("flatten failed")

        await _bare_driver().flatten_shadow_dom(_page(evaluate=_record_then_fail))
        assert calls == ["evaluate"]

    async def test_browser_renderer_extract_with_challenge_wait_timeout(self, monkeypatch):
        """Challenge never clears: the injected clock drives the poll loop, never escapes."""
        import types

        # The deadline reads the real clock, so a fake timeline must drive it too:
        # an instant fake sleep would otherwise let the loop poll past the budget.
        ticks = iter(range(10_000))
        monkeypatch.setattr(
            "crawlutron.transport.browser.time",
            types.SimpleNamespace(monotonic=lambda: next(ticks) * 0.001),
        )
        sleeps, record_sleep = _sleeps()
        renderer = _bare_renderer(sleep=record_sleep, challenge_wait_seconds=0.01)
        page = _ChallengePage(settle_on_poll=999)
        _html, _text, classification, escaped = await _challenge_wait_outcome(renderer, page)
        assert classification == "bot_challenge_detected"
        assert not escaped
        assert sleeps, "injected clock drove the poll loop (no real asyncio.sleep)"

    async def test_browser_renderer_extract_with_challenge_wait_escaped(self):
        """Challenge clears after the page settles; one final extract confirms escape."""
        sleeps, record_sleep = _sleeps()
        renderer = _bare_renderer(sleep=record_sleep, challenge_wait_seconds=5.0)
        page = _ChallengePage(settle_on_poll=1)
        _html, _text, classification, escaped = await _challenge_wait_outcome(renderer, page)
        assert classification != "bot_challenge_detected"
        assert escaped
        assert sleeps, "injected clock drove the poll loop (no real asyncio.sleep)"

    async def test_browser_renderer_extract_html_error(self):
        result = await _bare_renderer().extract_html(_page(content=Exception("content failed")))
        assert result == ""

    async def test_browser_renderer_extract_text_error(self):
        result = await _bare_renderer().extract_text(_page(evaluate=Exception("evaluate failed")))
        assert result == ""

    async def test_driver_auto_accept_cookie_consent(self):
        # Opt-in required: disabled by default, no click without consent.
        result = await _bare_driver().auto_accept_cookie_consent(_page(query_selector=None), False)
        assert not (result)

    async def test_driver_click_consent_button(self):
        async def _visible(*_args, **_kwargs):
            return True

        async def _click(*_args, **_kwargs):
            return None

        def _consent_query(*_args, **_kwargs):
            return _page(is_visible=_visible, click=_click)

        result = await _bare_driver().auto_accept_cookie_consent(_page(query_selector=_consent_query), True)
        assert result


class _MethodConnectedBrowserDouble:
    """Playwright-shaped: ``is_connected`` is a METHOD returning a bool;
    ``force_disconnected`` lets a test flip the answer the method returns."""

    def __init__(self):
        self.is_connected_calls = 0
        self.force_disconnected = False

    def is_connected(self) -> bool:
        self.is_connected_calls += 1
        return not self.force_disconnected

    async def new_page(self, **_kwargs):
        return _page()


class _ReusingContextManager(BrowserFakeContextManager):
    """The shared browser context-manager double; ``__aexit__`` returns None."""


class _ClosedBrowserScenario:
    """Driver + browser double whose liveness the test can flip."""

    def __init__(self, *, max_browser_renders: int = 5):
        self.browser = _MethodConnectedBrowserDouble()
        self.cm = _ReusingContextManager(self.browser)
        self.driver = BrowserDriver(
            browser_factory=lambda **_kwargs: self.cm, max_browser_renders=max_browser_renders
        )


async def test_a_method_shaped_is_connected_probe_does_not_relaunch_every_render():
    """#516: the probe is CALLED, so a bound method's truthiness never forces a relaunch."""
    scenario = _ClosedBrowserScenario()

    await scenario.driver.open_page({})
    scenario.driver.note_render()
    await scenario.driver.open_page({})

    assert scenario.cm.enters == 1, "the second render relaunched the browser"
    assert scenario.browser.is_connected_calls == 1, "the liveness probe was not consulted"


async def test_a_disconnected_browser_is_replaced_not_reused():
    """#516: a browser that reports itself disconnected is released and replaced."""
    scenario = _ClosedBrowserScenario()

    await scenario.driver.open_page({})
    scenario.driver.note_render()
    scenario.browser.force_disconnected = True  # the browser died underneath us
    await scenario.driver.open_page({})

    assert scenario.cm.enters == 2, "a closed browser was reused"
    assert scenario.cm.exits == 1, "the closed browser was not released through the chokepoint"
