"""A crawl request's css/xpath selection reaches the extractor, not only the cache key.

Ground truth: the page below is hand-written, so "the selector ran" means the
``Unselected block`` beside ``main`` left the text, read against the unselected crawl.
"""

from __future__ import annotations

import urllib.error

import pytest

import crawlutron_extract
from crawlutron.vocabulary.strategies import BROWSER_HEADLESS, HTTP_DECLARED_CRAWLER
from crawlutron_extract import DEFAULT_LIMITS, Extraction, ExtractLimits, Selectors
from tests._browser_doubles import _fake_browser
from tests._crawl_runners import crawled_result
from tests._fetch_doubles import FetcherDouble

_PAGE = (
    "<html><body><nav>Navigation</nav><main><h1>Heading</h1><p>Selected body</p></main>"
    "<div id='other'><p>Unselected block</p></div>"
    "<footer>Footer</footer></body></html>"
)


def _fetcher() -> FetcherDouble:
    return FetcherDouble(
        lambda url, *_: (
            (404, "", "text/plain") if "/robots.txt" in url.raw else (200, _PAGE, "text/html; charset=utf-8")
        )
    )


class _RecordingExtract:
    """Calls the real library door, recording the selection it was handed."""

    def __init__(self) -> None:
        self._real = crawlutron_extract.extract
        self.selections: list[tuple[str | None, str | None]] = []

    def __call__(
        self,
        payload: bytes,
        content_type: str,
        *,
        url: str | None = None,
        limits: ExtractLimits = DEFAULT_LIMITS,
        selectors: Selectors | None = None,
    ) -> Extraction:
        self.selections.append((selectors.css_selector, selectors.xpath) if selectors else (None, None))
        return self._real(payload, content_type, url=url, limits=limits, selectors=selectors)


@pytest.fixture()
def recorded(monkeypatch: pytest.MonkeyPatch) -> _RecordingExtract:
    recorder = _RecordingExtract()
    monkeypatch.setattr(crawlutron_extract, "extract", recorder)
    return recorder


async def test_a_css_selector_request_reaches_the_extractor(recorded):
    """Kills: ``_extraction_job`` dropping ``policy.css_selector`` (recorded None)."""
    control = await crawled_result("http://example.com/", http_fetcher=_fetcher())
    assert "Unselected block" in (control.text or ""), "the fixture lost its unselected block"
    result = await crawled_result(
        "http://example.com/",
        policy={
            "css_selector": "main",
            "browser_profile": {"include_markdown": True},
        },
        http_fetcher=_fetcher(),
    )
    assert result.status == "success"
    assert recorded.selections == [(None, None), ("main", None)]
    assert "Selected body" in (result.text or "")
    assert "Selected body" in (result.markdown or ""), "the narrowed markdown is empty"
    assert "Unselected block" not in (result.text or "")
    assert "Unselected block" not in (result.markdown or "")


async def test_both_vocabularies_on_the_wire_are_a_named_conflict(recorded):
    """Kills: a wire request carrying both selectors reported as a clean match."""
    result = await crawled_result(
        "http://example.com/",
        policy={"css_selector": "main", "xpath": "//main"},
        http_fetcher=_fetcher(),
    )
    assert result.status == "success"
    assert recorded.selections == [("main", "//main")]
    # A conflict is a refusal, so the page it claimed to narrow cannot come back whole.
    assert (result.text or "") == ""
    assert result.error is None


async def test_an_xpath_request_reaches_the_extractor(recorded):
    """Kills: threading the css selector where the xpath belongs (recorded swapped)."""
    result = await crawled_result(
        "http://example.com/",
        policy={"xpath": "//main"},
        http_fetcher=_fetcher(),
    )
    assert result.status == "success"
    assert recorded.selections == [(None, "//main")]
    assert "Selected body" in (result.text or "")
    assert "Unselected block" not in (result.text or "")


async def test_a_selection_that_matches_nothing_does_not_widen_into_the_page(recorded):
    """Kills: ``_assembled`` degrading to the whole decoded body under a selection."""
    result = await crawled_result(
        "http://example.com/",
        policy={"css_selector": "#no-such-node"},
        http_fetcher=_fetcher(),
    )
    assert (result.text or "") == ""
    assert recorded.selections == [("#no-such-node", None)]


async def test_the_browser_path_threads_the_selection_too(recorded, base_url):
    """Kills: wiring only the http job (the browser job keeps a whole-page extraction)."""
    robots = (200, "User-agent: *\nAllow: /\n", "text/plain")
    failing = FetcherDouble(
        lambda url, _headers, *_: (
            robots if "/robots.txt" in url.raw else urllib.error.URLError("connection refused")
        )
    )
    result = await crawled_result(
        f"{base_url}/",
        policy={
            "strategies": [HTTP_DECLARED_CRAWLER, BROWSER_HEADLESS],
            "limits": {"timeout_seconds": 20, "max_discovered_links": 50},
            "browser_profile": {"include_markdown": True},
            "css_selector": "main",
        },
        http_fetcher=failing,
        browser_worker=_fake_browser(html=_PAGE),
    )
    assert result.status == "success"
    assert recorded.selections == [("main", None)]
    assert "Selected body" in (result.text or "")
    assert "Unselected block" not in (result.text or "")
