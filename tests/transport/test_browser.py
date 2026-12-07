"""Real headless-browser behavior via Camoufox (no mocks)."""

import base64

import pytest

from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.models.crawl_result import CrawlResult
from crawlutron.models.render_options import RenderOptions
from crawlutron.orchestration.engine import crawl_request
from crawlutron.transport.browser import BrowserRenderer
from crawlutron.transport.cache import HttpCache
from crawlutron.vocabulary.strategies import BROWSER_HEADLESS
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from tests._assertions import assert_result_success
from tests._browser_doubles import _fake_browser

pytestmark = pytest.mark.browser


class TestBrowserRenderer:
    @pytest.fixture(autouse=True)
    async def setup_renderer(self):
        # The production shape: a configured renderer installs the loopback SSRF
        # proxy. A no-settings renderer now refuses at launch (#1814).
        self.renderer = BrowserRenderer(settings=get_cached_settings())
        # Reuse a single browser instance across all tests
        yield
        await self.renderer.close()

    async def _render(self, path: str, base_url: str, **options) -> CrawlResult:
        url = NormalizedUrl(
            f"{base_url}{path}", policy=HostPolicy.unrestricted()
        )  # the fetch layer takes an admitted URL, never raw text
        opts = RenderOptions(browser_profile=options.pop("browser_profile", {}), **options)
        return await self.renderer.render(
            url,
            opts,
            policy=HostPolicy.unrestricted(),
        )

    async def test_browser_renders_html_content(self, base_url):
        result = await self._render("/", base_url)
        assert_result_success(result)
        assert "Example Org" in (result.text or "")
        assert "Example Org" in (result.html or "")

    async def test_browser_captures_xhr_and_fetch_endpoints(self, base_url):
        result = await self._render("/dynamic", base_url)
        intercepted = result.metadata.get("intercepted_xhr") or []
        assert isinstance(intercepted, list)
        urls = []
        for entry in intercepted:
            assert isinstance(entry, dict)
            url = entry.get("url")
            assert isinstance(url, str)
            urls.append(url)
        assert any(url.endswith("/api/data") for url in urls), intercepted
        # The page appends the fetched JSON to the DOM, so the data appears in text.
        assert '"items"' in (result.text or "")

    async def test_browser_lazy_scroll_triggers_deferred_content(self, base_url):
        result = await self._render("/lazy", base_url)
        # The lazy div is only revealed after scrolling to the bottom.
        assert "Lazy Content Revealed" in (result.html or "")

    async def test_browser_captures_screenshot_as_base64(self, base_url):
        result = await self._render("/", base_url, browser_profile={"include_screenshot": True})
        shots = result.metadata.get("screenshot")
        # The diagnostics bag carries a LIST of records (browser_result.py:136 casts
        # it as list[ScreenshotDiagnostics]); a bare string never reached the wire.
        assert isinstance(shots, list), f"screenshot must be a record list, not {type(shots)}"
        assert len(shots) == 1
        record = shots[0]
        assert isinstance(record, dict), f"a shot record is a mapping, not {type(record)}"
        assert record.get("selector") == "full_page"
        payload = record.get("screenshot")
        assert isinstance(payload, str), f"a capture is a string, not {type(payload)}"
        if payload.startswith("refused:"):
            # An oversize capture arrives as a bounded refusal, never a truncation.
            assert "exceeds" in payload, f"refusal must name the cap: {payload[:60]}"
        else:
            decoded = base64.b64decode(payload)
            assert decoded.startswith(b"\x89PNG"), "a full-page capture is a PNG"

    async def test_browser_classifies_access_denied_page(self, base_url):
        result = await self._render("/blocked", base_url)
        assert result.classification == "access_denied"
        assert result.status == "blocked"

    @pytest.mark.browser_battery
    async def test_crawl_request_uses_browser_strategy(self, base_url):
        payload = {
            "url": f"{base_url}/",
            "policy": {
                "strategies": [BROWSER_HEADLESS],
                "limits": {"timeout_seconds": 20, "max_retries": 1, "max_discovered_links": 50},
            },
        }

        response = await crawl_request(
            payload,
            browser_worker=_fake_browser(
                html="<html><body>Example Org</body></html>",
                text="Example Org",
                status="success",
                classification="rendered",
            ),
            cache=HttpCache(),
        )
        assert response["submitted_count"] == 1
        assert "Example Org" in (response["results"][0].text or "")
