"""Real tests for the browser strategy's logic (no browser; inject failing factories)."""

import threading
import time

import pytest

from crawlutron.models.browser_launch_failed import BrowserLaunchFailed
from crawlutron.models.render_options import RenderOptions
from crawlutron.transport.browser import BrowserRenderer
from crawlutron.transport.browser_driver import BrowserDriver
from crawlutron.transport.driver_config import async_sleep, browser_kwargs
from crawlutron.vocabulary.taxonomy import is_transient_classification
from safe_url.normalized_url import NormalizedUrl
from tests._browser_doubles import BrowserFakeContextManager, BrowserFakePage
from tests._policy_factories import UNRESTRICTED_HOST_POLICY


def _raise_timeout(**kwargs: object):
    raise TimeoutError("navigation timeout")


def _raise_renderer_death(**kwargs: object):
    """The shape the renderer itself raises when a browser goes away under a page."""
    raise RuntimeError("Target page, context or browser has been closed")


def _raise_generic(**kwargs: object):
    raise RuntimeError("boom")


async def _retry_exhausted(browser_factory, *, max_retries: int = 1):
    """Render through a browser factory that always raises, retries off the clock.

    Asserts the budget was actually spent -- ``attempts == max_retries + 1`` --
    so "exhausted" cannot pass because the first attempt already failed.
    """
    renderer = BrowserRenderer(
        driver=BrowserDriver(browser_factory=browser_factory),
        sleep=lambda _s: None,
    )
    result = await renderer.render(
        NormalizedUrl("http://example.com/", policy=UNRESTRICTED_HOST_POLICY),
        RenderOptions(max_retries=max_retries),
        policy=UNRESTRICTED_HOST_POLICY,
    )
    assert result.status == "retry_exhausted", result.status
    assert result.attempts == max_retries + 1, result.attempts
    return result


class TestBrowserRenderRetry:
    async def test_a_dead_renderer_is_worth_another_pass(self):
        """A renderer death is transient and must stay tellable from a page fault.

        Killer mutant: deleting the renderer-death arm from ``_render_classification`` --
        the verdict falls to ``unknown_error`` and this row reds.
        """
        renderer = BrowserRenderer(
            driver=BrowserDriver(browser_factory=_raise_renderer_death),
            sleep=lambda _s: None,
        )
        result = await renderer.render(
            NormalizedUrl("http://example.com/", policy=UNRESTRICTED_HOST_POLICY),
            RenderOptions(max_retries=1),
            policy=UNRESTRICTED_HOST_POLICY,
        )
        assert result.status == "failed", result.status
        assert result.attempts == 2, result.attempts
        assert result.classification == "browser_crash", result.classification
        assert is_transient_classification(result.classification), result.classification

    async def test_render_exhausts_on_a_page_fault(self):
        """The quiet side: an untriaged page fault keeps ``retry_exhausted``."""
        result = await _retry_exhausted(_raise_generic)
        assert result.classification == "unknown_error", result.classification

    async def test_render_exhausts_retries_on_timeout_error(self):
        result = await _retry_exhausted(_raise_timeout)
        assert result.classification == "navigation_timeout"

    async def test_render_exhausts_retries_on_generic_error(self):
        result = await _retry_exhausted(_raise_generic)
        assert result.classification == "unknown_error"


class TestServiceWorkersBlocked:
    def test_service_workers_blocked_at_page_open(self):
        """A hostile service worker's fetch() never crosses page.route, so SWs
        must be blocked at context creation -- new_page() owns that option.
        """
        driver = BrowserDriver()
        kwargs = driver.page_kwargs({})
        assert kwargs.get("service_workers") == "block", kwargs

    def test_service_workers_block_survives_profile_kwargs(self):
        driver = BrowserDriver()
        kwargs = driver.page_kwargs({"viewport": "mobile"})
        assert kwargs.get("service_workers") == "block", kwargs

    async def test_new_page_receives_service_workers_block(self):
        """The option must ride new_page's context options, not just sit in the
        kwargs dict -- the browser double records what actually arrived."""

        class _RecordingBrowser:
            def __init__(self):
                self.page_kwargs_seen: list[dict[str, object]] = []

            async def new_page(self, **kwargs):
                self.page_kwargs_seen.append(kwargs)
                return BrowserFakePage()

            def is_connected(self) -> bool:
                return True

        browser = _RecordingBrowser()
        driver = BrowserDriver(browser_factory=lambda **_kw: BrowserFakeContextManager(browser))
        await driver.open_page({})
        assert browser.page_kwargs_seen, "open_page never reached new_page"
        assert browser.page_kwargs_seen[0].get("service_workers") == "block"


class TestALaunchFailureIsNamedAtItsSource:
    """The driver owns the one place a browser is brought up, so an install that
    cannot launch must raise a fault the classifier can call terminal."""

    async def test_a_launch_exception_becomes_a_launch_failure(self):
        driver = BrowserDriver(browser_factory=lambda **_kw: _RefusedLaunch())

        with pytest.raises(BrowserLaunchFailed) as raised:
            await driver.open_page({})

        assert isinstance(raised.value.__cause__, ConnectionError), raised.value.__cause__
        assert driver.browser is None, "a failed launch left a handle behind"

    async def test_the_render_verdict_for_a_launch_failure_is_terminal(self):
        renderer = BrowserRenderer(driver=BrowserDriver(browser_factory=lambda **_kw: _RefusedLaunch()))

        result = await renderer.render(
            NormalizedUrl("http://example.com/", policy=UNRESTRICTED_HOST_POLICY),
            RenderOptions(max_retries=3),
            policy=UNRESTRICTED_HOST_POLICY,
        )

        assert result.status == "failed", result.status
        assert result.classification == "value_error", result.classification
        assert not is_transient_classification(result.classification), result.classification


class _RefusedLaunch:
    """The context manager a factory hands back when the download is refused."""

    async def __aenter__(self):
        raise ConnectionError("fpgen model download refused")

    async def __aexit__(self, *_):
        return None


class TestTheLaunchProxySpeaksCamoufoxLoopback:
    """Camoufox's proxy-without-geoip advisory exempts only the literal ``localhost``.

    A loopback proxy has no remote exit IP to mismatch, so the advisory is
    inapplicable; the launch spelling is the fix, and a remote proxy keeps its name.
    """

    def test_a_loopback_proxy_is_spelled_localhost(self):
        assert browser_kwargs(None, None, "http://127.0.0.1:53573")["proxy"] == {
            "server": "http://localhost:53573"
        }

    def test_every_loopback_spelling_lands_on_localhost(self):
        for spelling in ("http://[::1]:8080", "http://localhost:8080"):
            assert browser_kwargs(None, None, spelling)["proxy"] == {"server": "http://localhost:8080"}

    def test_a_remote_proxy_keeps_its_name(self):
        assert browser_kwargs(None, None, "http://proxy.example:8080")["proxy"] == {
            "server": "http://proxy.example:8080"
        }

    def test_a_remote_proxy_keeps_credentials_and_port_verbatim(self):
        """Kills a rebuild-every-proxy mutant: a remote endpoint arrives byte-identical,
        so userinfo, host case and port cannot be rewritten.
        """
        assert browser_kwargs(None, None, "https://u:pw@proxy.example:3128")["proxy"] == {
            "server": "https://u:pw@proxy.example:3128"
        }
        assert browser_kwargs(None, None, "http://user:secret@Proxy.Example:8080")["proxy"] == {
            "server": "http://user:secret@Proxy.Example:8080"
        }

    def test_credentials_and_scheme_survive(self):
        assert browser_kwargs(None, None, "socks5://user:pw@127.0.0.1:1080")["proxy"] == {
            "server": "socks5://user:pw@localhost:1080"
        }

    def test_a_malformed_port_passes_through(self):
        assert browser_kwargs(None, None, "http://127.0.0.1:not-a-port")["proxy"] == {
            "server": "http://127.0.0.1:not-a-port"
        }

    def test_a_portless_loopback_keeps_no_port(self):
        assert browser_kwargs(None, None, "http://localhost")["proxy"] == {"server": "http://localhost"}

    def test_a_hostless_string_cannot_be_judged_local(self):
        assert browser_kwargs(None, None, "localhost:8080")["proxy"] == {"server": "localhost:8080"}


class TestBrowserKwargs:
    """These drivers only build kwargs; they never launch, so direct egress is opt-in."""

    def test_default_viewport_is_desktop(self):
        driver = BrowserDriver(allow_direct_egress=True)
        launch_kwargs = driver.browser_kwargs({})
        assert "viewport" not in launch_kwargs
        assert driver.page_kwargs({})["viewport"] == {"width": 1365, "height": 768}

    def test_mobile_viewport_is_applied(self):
        driver = BrowserDriver()
        assert driver.page_kwargs({"viewport": "mobile"})["viewport"] == {
            "width": 390,
            "height": 844,
        }

    def test_reduced_resource_mode_disables_images(self):
        driver = BrowserDriver(allow_direct_egress=True)
        assert driver.browser_kwargs({"resource_mode": "reduced"})["args"] == [
            "--blink-settings=imagesEnabled=false"
        ]

    def test_hardening_declared_intentional_always(self):
        """The per-launch LeakWarning suppression flag always rides the base
        kwargs, surviving profile-driven additions."""
        driver = BrowserDriver(allow_direct_egress=True)
        kwargs = driver.browser_kwargs({"resource_mode": "reduced"})
        assert kwargs["i_know_what_im_doing"] is True
        assert "args" in kwargs, "profile additions must merge alongside the flag"


async def test_async_sleep_waits_without_a_worker(monkeypatch) -> None:
    """Mutant: back to ``to_thread(sleep, seconds)`` -- a wait is not work."""
    from tests._assertions import install_to_thread_spy

    seen = install_to_thread_spy(monkeypatch)
    await async_sleep(time.sleep, 0.001)
    assert seen == [], f"the real wait occupied a worker thread: {seen}"


async def test_async_sleep_runs_an_injected_clock_inline() -> None:
    """A test clock is a recorder, not a wait: it runs on the calling thread."""
    idents: list[int] = []

    def clock(seconds: float) -> None:
        idents.append(threading.get_ident())
        assert seconds == 0.5

    await async_sleep(clock, 0.5)
    assert idents == [threading.get_ident()], "an injected clock must not be shipped to a worker"


async def test_async_sleep_skips_a_non_positive_wait() -> None:
    calls: list[float] = []
    await async_sleep(calls.append, 0)
    assert calls == []
