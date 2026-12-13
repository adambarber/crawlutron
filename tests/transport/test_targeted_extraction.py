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
    """Kills: the css branch silently honoured while the xpath vocabulary is dropped.

    The library's refusal flag cannot cross ``ExtractedContent``, so what the wire
    shows is a clean empty success; ``main`` is the subtree an honoured css would emit.
    """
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
    """Kills: ``_assembled`` degrading to the whole decoded body under a selection.

    The wire contract: a no-match is a thin page (``success``, empty ``text``, no error).
    """
    result = await crawled_result(
        "http://example.com/",
        policy={"css_selector": "#no-such-node"},
        http_fetcher=_fetcher(),
    )
    assert (result.text or "") == ""
    assert result.status == "success"
    assert result.error is None
    assert result.quality_score > 0, "a no-match page still scores on its markup, so the wire hides it"
    assert recorded.selections == [("#no-such-node", None)]


async def test_a_sniffed_html_body_is_still_scoped_by_the_selection(recorded):
    """Kills: the job keeping an undeclared type, so a sniffed HTML page is not scopable.

    A page served without ``text/html`` is still markup; the selection must narrow it
    rather than silently returning the whole document.
    """
    sniffed = FetcherDouble(
        lambda url, *_: (404, "", "text/plain") if "/robots.txt" in url.raw else (200, _PAGE, "text/plain")
    )
    result = await crawled_result(
        "http://example.com/",
        policy={"css_selector": "main"},
        http_fetcher=sniffed,
    )
    assert result.status == "success"
    assert "Selected body" in (result.text or "")
    assert "Unselected block" not in (result.text or ""), "an undeclared type lost the selection"


async def test_a_sniffed_markup_body_without_a_selector_keeps_the_declared_wire_text(recorded):
    """Kills: reverting ``_markup_content_type`` at the job, so a sniffed body's
    ``text`` stays raw decoded markup where a declared one is prose.

    Ground truth: ``_PAGE`` run twice, declared and undeclared, both real pipeline runs.
    """
    sniffed = FetcherDouble(
        lambda url, *_: (404, "", "text/plain") if "/robots.txt" in url.raw else (200, _PAGE, "text/plain")
    )
    declared = await crawled_result(
        "http://example.com/",
        policy={"browser_profile": {"include_markdown": True}},
        http_fetcher=_fetcher(),
    )
    undeclared = await crawled_result(
        "http://example.com/",
        policy={"browser_profile": {"include_markdown": True}},
        http_fetcher=sniffed,
    )
    assert "<" not in (declared.text or ""), "the declared control is already raw markup"
    assert undeclared.text == declared.text, "an undeclared type changed the no-selector wire text"
    assert undeclared.markdown == declared.markdown, "an undeclared type changed the wire markdown"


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


async def test_a_no_selector_render_delivers_extracted_text_not_the_dom(base_url):
    """Kills: ``browser_result`` passing ``markup=False``, so ``text`` is the raw DOM.

    Intended: ``text``/``markdown`` are extracted prose and ``html`` alone carries the DOM.
    """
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
        },
        http_fetcher=failing,
        browser_worker=_fake_browser(html=_PAGE),
    )
    assert result.status == "success"
    text = result.text or ""
    assert "Selected body" in text, "the render's prose was not extracted"
    assert "<" not in text, "the raw DOM reached ``text`` instead of the extracted prose"
    assert "Navigation" not in text, "the render kept chrome the HTTP path strips"
    assert "Unselected block" in text, "an unselected render lost part of the page"
    assert "<p>" not in (result.markdown or ""), "the render's markdown re-rendered raw HTML"
    assert result.html, "the DOM itself must stay on ``html``"


async def test_a_selection_over_a_non_markup_body_returns_the_document_whole(recorded):
    """Kills: a csv body narrowed as if it carried markup, or emptied by the selector.

    The library reports ``selector_ignored`` and returns the dispatched extraction whole;
    the wire shows that as the full document, never a page the selector cannot scope.
    """
    csv_body = "name,value\nalpha,1\nbravo,2\n"
    fetcher = FetcherDouble(
        lambda url, *_: (404, "", "text/plain") if "/robots.txt" in url.raw else (200, csv_body, "text/csv")
    )
    result = await crawled_result(
        "http://example.com/",
        policy={"css_selector": "name"},
        http_fetcher=fetcher,
    )
    assert result.status == "success"
    assert recorded.selections == [("name", None)]
    assert "bravo" in (result.text or ""), "an unscopable body was not returned whole"
