"""Extraction metadata is carried to shaping so HTML is never parsed a third time."""

from __future__ import annotations

import logging
from contextlib import contextmanager

import pytest

import crawlutron_extract
from crawlutron.admission.policy import read_policy
from crawlutron.extraction.discovery import PostFetchDiscovery
from crawlutron.service import unified_shaping
from crawlutron.service.unified_shaping import build_unified_result, extract_llm_metadata, format_crawl_item
from crawlutron.transport.content_pipeline import ExtractionJob, extract_sync
from crawlutron_extract import Extraction, Quality
from tests._fetch_doubles import make_fetch
from tests._fetcher_factories import invoke_browser_strategy, invoke_http_strategy
from tests._policy_factories import canonical, http_strategy_policy
from tests._result_builders import engine_result


def _response(html: str, *, ctype: str = "text/html", final_url: str | None = None):
    """A scripted fetch answer serving ``html`` at the requested URL."""

    def answer(url):
        server_url = final_url or url.raw
        return make_fetch(url=url.raw, final_url=server_url, body=html.encode("utf-8"), ctype=ctype)

    return answer


def _policy(**extra):
    """The HTTP strategy policy with wire overrides applied through read_policy."""
    raw = http_strategy_policy(extraction="full").model_dump()
    raw.update(extra)
    return read_policy(raw)


def _count_extract(monkeypatch) -> dict[str, int]:
    """Count every package parse, so a second shaping parse is visible."""
    calls = {"extract": 0, "fallback": 0}
    real_extract = crawlutron_extract.extract

    def counting_extract(*args, **kwargs):
        calls["extract"] += 1
        return real_extract(*args, **kwargs)

    monkeypatch.setattr(crawlutron_extract, "extract", counting_extract)
    real_fallback = unified_shaping.extract_llm_metadata

    def counting_fallback(html, url):
        calls["fallback"] += 1
        return real_fallback(html, url)

    monkeypatch.setattr(unified_shaping, "extract_llm_metadata", counting_fallback)
    return calls


#: Each block: (html, final_url, expected metadata).
_METADATA_CORPUS = [
    (
        "<html lang='fr'><head><title>Rich Page</title>"
        '<meta name="description" content="desc here">'
        '<meta property="og:title" content="OG Title">'
        '<meta property="og:description" content="OG Desc">'
        '<meta property="og:image" content="http://example.com/og.png">'
        '<meta property="og:url" content="http://example.com/og">'
        '<meta property="og:type" content="website">'
        '<meta property="og:site_name" content="Example">'
        '<meta name="twitter:card" content="summary">'
        '<meta name="twitter:title" content="TW Title">'
        '<meta name="twitter:description" content="TW Desc">'
        '<meta name="twitter:image" content="http://example.com/tw.png">'
        '<link rel="canonical" href="/canon">'
        '<link rel="icon" href="/favicon.ico">'
        "</head><body><p>Body text here</p></body></html>",
        "http://example.com/rich",
        {
            "source_url": "http://example.com/rich",
            "title": "Rich Page",
            "description": "desc here",
            "language": "fr",
            "og_title": "OG Title",
            "og_description": "OG Desc",
            "og_image": "http://example.com/og.png",
            "og_url": "http://example.com/og",
            "og_type": "website",
            "og_site_name": "Example",
            "twitter_card": "summary",
            "twitter_title": "TW Title",
            "twitter_description": "TW Desc",
            "twitter_image": "http://example.com/tw.png",
            "canonical_url": "http://example.com/canon",
            "favicon": "http://example.com/favicon.ico",
        },
    ),
    (
        '<html><head><title>LD Page</title><script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Article","headline":"H"}</script>'
        "</head><body><p>Body text here</p></body></html>",
        "http://example.com/single-ld",
        {
            "source_url": "http://example.com/single-ld",
            "title": "LD Page",
            "json_ld": {"@context": "https://schema.org", "@type": "Article", "headline": "H"},
        },
    ),
    (
        "<html><head><title>Multi LD</title>"
        '<script type="application/ld+json">{"@type":"Article","n":1}</script>'
        '<script type="application/ld+json">{"@type":"BreadcrumbList","n":2}</script>'
        "</head><body><p>Body text here</p></body></html>",
        "http://example.com/multi-ld",
        {
            "source_url": "http://example.com/multi-ld",
            "title": "Multi LD",
            "json_ld": [{"@type": "Article", "n": 1}, {"@type": "BreadcrumbList", "n": 2}],
        },
    ),
    (
        '<html><head><title>Malformed LD</title><script type="application/ld+json">'
        "{not json}</script></head><body><p>Body text here</p></body></html>",
        "http://example.com/malformed-ld",
        {"source_url": "http://example.com/malformed-ld", "title": "Malformed LD"},
    ),
    (
        '<html><head><title>Nonfinite LD</title><script type="application/ld+json">'
        '{"a": Infinity}</script></head><body><p>Body text here</p></body></html>',
        "http://example.com/nonfinite-ld",
        {"source_url": "http://example.com/nonfinite-ld", "title": "Nonfinite LD"},
    ),
    (
        '<html><head><title>Deep LD</title><script type="application/ld+json">'
        + ('{"a":' * 17)
        + "1"
        + ("}" * 17)
        + "</script></head><body><p>Body text here</p></body></html>",
        "http://example.com/deep-ld",
        {"source_url": "http://example.com/deep-ld", "title": "Deep LD"},
    ),
    (
        "<html><head></head><body></body></html>",
        "http://example.com/empty-head",
        {"source_url": "http://example.com/empty-head"},
    ),
]


async def test_a1_http_carry_avoids_the_shaping_reparse(monkeypatch):
    """A1: carried HTML metadata shapes with zero fallback parses and one extract."""
    calls = _count_extract(monkeypatch)
    html = "<html><head><title>Carried</title></head><body><p>Body text</p></body></html>"
    result = await invoke_http_strategy(
        monkeypatch,
        policy=_policy(browser_profile={"include_markdown": True}),
        resp=_response(html, final_url="http://example.com/carried"),
    )
    assert result.llm_metadata == {"source_url": "http://example.com/carried", "title": "Carried"}
    shaped = build_unified_result(result)
    assert calls["fallback"] == 0, "shaping re-parsed HTML despite carried metadata"
    assert calls["extract"] == 1, "the page was parsed twice (extraction plus shaping)"
    assert shaped.metadata.title == "Carried"
    assert shaped.metadata.source_url == "http://example.com/carried"


async def test_a1_http_carry_without_markdown_requested(monkeypatch):
    """A1: the no-markdown early assembly branch still carries metadata."""
    calls = _count_extract(monkeypatch)
    html = "<html><head><title>No Markdown</title></head><body><p>Body text</p></body></html>"
    result = await invoke_http_strategy(
        monkeypatch,
        policy=_policy(),
        resp=_response(html, final_url="http://example.com/no-md"),
    )
    assert result.markdown is None
    assert result.llm_metadata == {"source_url": "http://example.com/no-md", "title": "No Markdown"}
    built = build_unified_result(result)
    assert calls["fallback"] == 0
    assert calls["extract"] == 1
    assert built.metadata.title == "No Markdown"


@pytest.mark.parametrize(("html", "url", "expected"), _METADATA_CORPUS)
async def test_a2_carried_metadata_matches_the_fallback_corpus(monkeypatch, html, url, expected):
    """A2: carried metadata mirrors the old extract_llm_metadata parser output."""
    result = await invoke_http_strategy(monkeypatch, policy=_policy(), resp=_response(html, final_url=url))
    assert result.llm_metadata == expected
    assert result.llm_metadata == extract_llm_metadata(html, canonical(url))


def test_a2_page_metadata_conversion_splits_and_filters_json_ld():
    """A2: multiple JSON-LD blocks split on newlines and blank blocks drop."""
    from crawlutron.extraction.discovery import page_metadata_from_extraction

    extraction = Extraction(metadata={"json_ld": '{"a": 1}\n\n{"b": 2}\n', "junk": "dropped"})
    metadata = page_metadata_from_extraction(extraction, canonical("http://example.com/split"))
    assert metadata == {
        "source_url": "http://example.com/split",
        "json_ld": [{"a": 1}, {"b": 2}],
    }


def test_a2_page_metadata_conversion_single_block_fallback(monkeypatch):
    """A2: a refused joined parse falls back to the single surviving block."""
    from crawlutron.extraction import discovery
    from crawlutron.safety.json_safe import ParseRefused

    real_parse = discovery.parse_json

    def refuse_joined(text, *, expected, max_depth):
        if "\n" in text:
            raise ParseRefused("joined blocks")
        return real_parse(text, expected=expected, max_depth=max_depth)

    monkeypatch.setattr(discovery, "parse_json", refuse_joined)
    extraction = Extraction(metadata={"json_ld": '{"a": 1}\n'})
    assert discovery.page_metadata_from_extraction(extraction, None) == {
        "source_url": "",
        "json_ld": {"a": 1},
    }


def test_a2_page_metadata_conversion_refuses_bad_json_ld():
    """A2: malformed, non-finite, and depth-17 JSON-LD are skipped, not carried."""
    from crawlutron.extraction.discovery import page_metadata_from_extraction

    deep = '{"a":' * 17 + "1" + "}" * 17
    for raw in ("{bad", '{"a": Infinity}', deep):
        extraction = Extraction(metadata={"json_ld": raw})
        assert page_metadata_from_extraction(extraction, None) == {"source_url": ""}, raw


def test_a2_carried_metadata_owner_and_reexport():
    """A2: discovery owns conversion; unified_shaping re-exports the same object."""
    from crawlutron.extraction.discovery import extract_carried_metadata
    from crawlutron.service.unified_shaping import extract_carried_metadata as reexported

    assert reexported is extract_carried_metadata
    assert extract_carried_metadata(["not", "a", "dict"]) == {}


async def test_a3_refusal_warning_logs_exactly_once_on_discovery(monkeypatch, caplog):
    """A3: a refused parse warns once from the new owner, never from shaping."""
    monkeypatch.setattr(
        crawlutron_extract,
        "extract",
        lambda *_a, **_k: Extraction(
            quality=Quality.FAILED, flags=["input_refused"], metadata={"refusal": "input_refused"}
        ),
    )
    html = "<html><head><title>Refused</title></head><body><p>Body</p></body></html>"
    with caplog.at_level(logging.WARNING, logger="crawlutron.extraction.discovery"):
        result = await invoke_http_strategy(
            monkeypatch, policy=_policy(), resp=_response(html, final_url="http://example.com/refused")
        )
        build_unified_result(result)
    assert result.llm_metadata == {"source_url": "http://example.com/refused"}
    discovery_logs = [r for r in caplog.records if r.name == "crawlutron.extraction.discovery"]
    assert len(discovery_logs) == 1, f"expected one refusal warning, got {len(discovery_logs)}"
    assert "input_refused" in discovery_logs[0].getMessage()
    assert not [r for r in caplog.records if r.name == "crawlutron.service.unified_shaping"]


async def test_a4_browser_path_carries_metadata(monkeypatch):
    """A4: the browser discovery envelope carries extraction metadata end to end."""
    calls = _count_extract(monkeypatch)
    html = (
        '<html><head><title>Rendered</title><script type="application/ld+json">'
        '{"@type":"Article","headline":"R"}</script></head>'
        "<body><p>Body text here</p></body></html>"
    )
    result = await invoke_browser_strategy(monkeypatch, policy=_policy(), html=html, text="Body text here")
    assert result.llm_metadata == {
        "source_url": "http://example.com/",
        "title": "Rendered",
        "json_ld": {"@type": "Article", "headline": "R"},
    }
    built = build_unified_result(result)
    assert calls["fallback"] == 0
    assert built.metadata.title == "Rendered"


def test_a5_legacy_result_falls_back_quietly_once(monkeypatch, caplog):
    """A5: an old spill record with no carried metadata still parses once."""
    calls = _count_extract(monkeypatch)
    html = "<html><head><title>Legacy</title></head><body><p>Body text</p></body></html>"
    item = engine_result(
        "http://example.com/legacy",
        "rendered",
        html=html,
        markdown=None,
        final_url="http://example.com/legacy",
    )
    with caplog.at_level(logging.WARNING, logger="crawlutron.extraction.discovery"):
        markdown, metadata = format_crawl_item(item)
    assert markdown is None
    assert metadata == {"source_url": "http://example.com/legacy", "title": "Legacy"}
    assert calls["fallback"] == 1
    assert calls["extract"] == 1
    assert not [r for r in caplog.records if r.name == "crawlutron.extraction.discovery"]


def test_a5_legacy_no_final_url_falls_back_to_normalized_url(monkeypatch):
    """A5: a legacy HTML record with no final_url uses normalized_url in fallback."""
    calls = _count_extract(monkeypatch)
    html = "<html><head><title>No Final</title></head><body><p>Body text</p></body></html>"
    item = engine_result(
        "http://example.com/no-final",
        "rendered",
        html=html,
        markdown=None,
        final_url=None,
    )
    markdown, metadata = format_crawl_item(item)
    assert markdown is None
    assert metadata == {"source_url": "http://example.com/no-final", "title": "No Final"}
    assert calls["fallback"] == 1
    assert calls["extract"] == 1


def test_a6_no_final_url_does_not_carry_metadata():
    """A6: extraction without a final_url leaves llm_metadata None for fallback."""
    html = "<html><head><title>No Final</title></head><body>Body text</body></html>"
    job = ExtractionJob(
        content=html.encode("utf-8"),
        content_type="text/html",
        decoded=html,
        final_url=None,
        default_method="http_html",
        markdown=False,
    )
    assert extract_sync(job).llm_metadata is None


async def test_a6_non_html_body_has_no_metadata(monkeypatch):
    """A6 QUIET: a non-HTML body (csv or document) carries no page metadata."""
    calls = _count_extract(monkeypatch)
    result = await invoke_http_strategy(
        monkeypatch,
        policy=_policy(),
        resp=_response("name,value\nalpha,1\n", ctype="text/csv", final_url="http://example.com/data.csv"),
    )
    assert result.llm_metadata is None
    _, metadata = format_crawl_item(result)
    assert metadata == {}
    assert calls["fallback"] == 0

    from crawlutron.transport.content_pipeline import run_extraction

    document = await run_extraction(
        content=b"%PDF-1.4\n",
        decoded="",
        content_type="application/pdf",
        final_url=canonical("http://example.com/doc.pdf"),
        default_method="pdf",
        markdown=False,
    )
    assert document.llm_metadata is None


async def test_a6_include_html_false_still_carries_metadata(monkeypatch):
    """A6: metadata is carried even when the caller asked to drop raw HTML."""
    calls = _count_extract(monkeypatch)
    html = "<html><head><title>No HTML</title></head><body><p>Body text</p></body></html>"
    result = await invoke_http_strategy(
        monkeypatch,
        policy=_policy(browser_profile={"include_html": False}),
        resp=_response(html, final_url="http://example.com/no-html"),
    )
    assert result.html is None
    assert result.llm_metadata == {"source_url": "http://example.com/no-html", "title": "No HTML"}
    built = build_unified_result(result)
    assert calls["fallback"] == 0
    assert built.metadata.title == "No HTML"


def test_post_fetch_envelope_keeps_its_seven_keys_with_carried_metadata():
    """A6: the pinned seven-key envelope still holds a passed llm_metadata value."""
    from typing import get_type_hints

    assert set(get_type_hints(PostFetchDiscovery)) == {
        "diagnostics",
        "discovered_links",
        "discovered_link_count",
        "discovered_links_truncated",
        "js_endpoints",
        "next_page_url",
        "llm_metadata",
    }


def _assert_fallback_parity(result, html: str, url: str):
    """The shaped wire metadata equals the old extract_llm_metadata fallback."""
    expected = extract_llm_metadata(html, canonical(url))
    built = build_unified_result(result)
    assert built.metadata.model_dump(exclude_none=True) == expected
    return built


def _discovery_warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "crawlutron.extraction.discovery"]


@contextmanager
def _discovery_log(caplog):
    with caplog.at_level(logging.WARNING, logger="crawlutron.extraction.discovery"):
        yield


async def _http_fallback_case(monkeypatch, caplog, *, policy, ctype: str = "text/html"):
    """Run one HTTP fallback case and assert full metadata parity and zero warnings."""
    html, url, _expected = _METADATA_CORPUS[0]
    calls = _count_extract(monkeypatch)
    with _discovery_log(caplog):
        result = await invoke_http_strategy(
            monkeypatch, policy=policy, resp=_response(html, ctype=ctype, final_url=url)
        )
    assert result.llm_metadata is None
    built = _assert_fallback_parity(result, html, url)
    assert calls["fallback"] == 1
    assert not _discovery_warnings(caplog)
    return built


async def test_a1_http_css_selector_falls_back_to_full_metadata(monkeypatch, caplog):
    """A1: a CSS-scoped extraction is not carried, so shaping keeps full parity."""
    await _http_fallback_case(monkeypatch, caplog, policy=_policy(css_selector="body"))


async def test_a1_http_selector_refusal_falls_back_without_spurious_warning(monkeypatch, caplog):
    """A1: selector_no_match falls back to full metadata with zero discovery warnings."""
    built = await _http_fallback_case(monkeypatch, caplog, policy=_policy(css_selector="#no-such-node"))
    assert built.metadata.title == "Rich Page"


async def test_a4_browser_css_selector_falls_back_to_full_metadata(monkeypatch, caplog):
    """A4: a browser CSS selection falls back to full metadata, never carrying a stub."""
    html, _url, _expected = _METADATA_CORPUS[0]
    calls = _count_extract(monkeypatch)
    with _discovery_log(caplog):
        result = await invoke_browser_strategy(
            monkeypatch, policy=_policy(css_selector="body"), html=html, text="Body text here"
        )
    assert result.llm_metadata is None
    _assert_fallback_parity(result, html, "http://example.com/")
    assert calls["fallback"] == 1
    assert not _discovery_warnings(caplog)


@pytest.mark.parametrize("ctype", ["text/html ; charset=utf-8", "text/htmlx"])
async def test_a1_malformed_html_content_type_falls_back_to_parity(monkeypatch, caplog, ctype):
    """A1: malformed HTML types are not markup HTML, so fallback keeps parity."""
    await _http_fallback_case(monkeypatch, caplog, policy=_policy(), ctype=ctype)


def test_a1_is_html_content_type_matches_extractor_exact_predicate():
    """A1: the shared predicate is the extractor's exact HTML type rule."""
    from crawlutron_extract import is_html_content_type

    assert is_html_content_type("text/html")
    assert is_html_content_type("TEXT/HTML; charset=utf-8")
    assert not is_html_content_type("text/html ; charset=utf-8")
    assert not is_html_content_type("text/htmlx")
    assert not is_html_content_type(None)
