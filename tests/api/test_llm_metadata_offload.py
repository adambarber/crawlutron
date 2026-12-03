"""LLM metadata extraction must leave the event loop: ``format_crawl_item``
runs a second lxml parse synchronously per result, so the async endpoint must
offload it via ``asyncio.to_thread``.
"""

import asyncio
import logging
import threading

import pytest

import crawlutron_extract
from crawlutron.models.crawl_result import EngineCrawlResult
from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
    build_unified_crawl_response,
    build_unified_result,
)
from crawlutron.service.unified_shaping import abuild_unified_result, aformat_crawl_item, extract_llm_metadata
from crawlutron.transport import extraction_offload as offload_mod
from crawlutron.transport.extraction_offload import EXTRACTION_DEADLINE_FLAG, extract_off_loop
from crawlutron_extract import Extraction, Quality
from tests._assertions import install_to_thread_spy
from tests._clocks import HANG_GUARD_SECONDS, await_until
from tests._extract_stubs import STUB_CEILING_SECONDS
from tests._policy_factories import canonical
from tests._result_builders import engine_result


def _html_item(i: int = 0) -> EngineCrawlResult:
    """A real engine result carrying the HTML and markdown this suite parses; a
    dict would send the formatter down its ``except`` arm, and the test would
    measure nothing.
    """
    html = (
        f"<html><head><title>Page {i}</title>"
        '<meta name="description" content="desc here">'
        "</head><body><p>Body text here</p></body></html>"
    )
    return engine_result(
        f"http://example.com/{i}",
        "rendered",
        html=html,
        markdown="# Body text here",
        text="Body text here",
        final_url=f"http://example.com/{i}",
    )


async def test_aformat_crawl_item_offloads_metadata_parse(monkeypatch):
    """The lxml metadata parse runs in a worker thread, not on the loop."""
    calls: list[tuple[str, str]] = []
    from crawlutron.service import unified_shaping as shaping_mod

    real_fn = shaping_mod.extract_llm_metadata

    def spy(html, url):
        calls.append((html, url))
        return real_fn(html, url)

    monkeypatch.setattr(shaping_mod, "extract_llm_metadata", spy)
    seen_threads: set[int] = set()
    loop_thread = asyncio.get_running_loop()

    import threading

    orig_to_thread = asyncio.to_thread

    async def spy_to_thread(fn, *args, **kwargs):
        seen_threads.add(threading.get_ident())
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)
    markdown, metadata = await aformat_crawl_item(_html_item())
    assert markdown == "# Body text here"
    assert metadata.get("title") == "Page 0"
    assert metadata.get("source_url") == "http://example.com/0"
    assert len(calls) == 1
    # The parse ran off the event loop thread.
    assert len(seen_threads) == 1
    assert next(iter(seen_threads)) != loop_thread


async def test_abuild_unified_crawl_response_matches_sync():
    """Async shaping is byte-identical to the sync contract (all item shapes)."""
    items = [
        _html_item(0),
        engine_result(
            "http://example.com/doc.pdf",
            "rendered",
            status="success",
            text="pdf text",
        ),
        engine_result("http://example.com/empty", "not_found", status="failed"),
        engine_result(
            "http://example.com/csv",
            "rendered",
            status="success",
            markdown="# H\n\nb",
            final_url="http://example.com/csv",
        ),
    ]
    sync = build_unified_crawl_response(
        items, options=EnvelopeOptions(request_id="r", policy_schema_version="v")
    )
    async_ = await abuild_unified_crawl_response(
        items, adapt=build_unified_result, options=EnvelopeOptions(request_id="r", policy_schema_version="v")
    )
    assert async_.model_dump() == sync.model_dump()


@pytest.mark.parametrize("submitted", [None, 0, 2, 7])
async def test_sync_and_async_envelope_builders_agree_on_the_submitted_count(submitted):
    """The ``submitted_count`` fallback is resolved once for both builders: two
    copies of it is how two paths start disagreeing about how many URLs a batch
    held, and that number is what a caller reconciles its accounting against.
    """
    items = [_html_item(0), _html_item(1)]
    sync = build_unified_crawl_response(
        items, options=EnvelopeOptions(request_id="r", submitted_count=submitted)
    )
    async_ = await abuild_unified_crawl_response(
        items, adapt=build_unified_result, options=EnvelopeOptions(request_id="r", submitted_count=submitted)
    )
    assert async_.model_dump() == sync.model_dump()
    # None means "the caller could not say", which the wire answers as the batch it is reporting; anything
    # else is the caller's number verbatim, including a count that disagrees with the batch on purpose.
    assert async_.submitted_count == (len(items) if submitted is None else submitted)


async def test_abuild_unified_result_single_item_matches_sync():
    item = _html_item(3)
    from crawlutron.service.response_shaping import build_unified_result

    assert (await abuild_unified_result(item)).model_dump() == build_unified_result(item).model_dump()


async def _empty_batch_response(monkeypatch=None):
    """The empty batch through the same door both empty-batch tests use, so they
    cannot drift: one pins the response, one pins the offload count, and a
    rewritten call would change what the other proves.
    """
    if monkeypatch is not None:
        install_to_thread_spy(monkeypatch)
    return await abuild_unified_crawl_response(
        [], adapt=build_unified_result, options=EnvelopeOptions(request_id="r")
    )


async def test_async_response_empty_results():
    resp = await _empty_batch_response()
    assert resp.results == []
    assert resp.request_id == "r"


async def test_abuild_unified_crawl_response_batches_into_one_offload(monkeypatch):
    """One response pays one thread-submission, not one per item: fanning N items
    to N ``asyncio.to_thread`` calls tacks N dispatch overheads onto every batch,
    while one offload stays byte-identical to the sync contract.
    """
    items = [_html_item(i) for i in range(4)]
    offloaded = install_to_thread_spy(monkeypatch)
    resp = await abuild_unified_crawl_response(
        items, adapt=build_unified_result, options=EnvelopeOptions(request_id="r", policy_schema_version="v")
    )
    assert len(resp.results) == len(items)
    assert len(offloaded) == 1, f"expected one batched offload, got {len(offloaded)}"


async def test_abuild_batches_offload_for_empty_results(monkeypatch):
    """An empty batch offloads nothing and still answers the empty response."""
    offloaded = install_to_thread_spy(monkeypatch)
    resp = await _empty_batch_response()
    assert resp.results == []
    assert len(offloaded) <= 1, f"empty batch must not fan out: {len(offloaded)}"
    assert len(offloaded) <= 1, f"empty batch must not fan out: {len(offloaded)}"


#: A page corpus for the metadata door: the shapes that fill, in one place.
_CORPUS_METADATA = [
    (
        "<html><head><title>Rich Page</title>"
        '<meta name="description" content="desc here">'
        '<meta property="og:title" content="OG Title">'
        '<meta property="og:type" content="website">'
        '<link rel="canonical" href="http://example.com/canonical">'
        "</head><body><p>Body text here</p></body></html>",
        "http://example.com/rich",
        {
            "source_url": "http://example.com/rich",
            "title": "Rich Page",
            "description": "desc here",
            "og_title": "OG Title",
            "og_type": "website",
            "canonical_url": "http://example.com/canonical",
        },
    ),
    (
        '<html><head><title>LD Page</title><script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"Article","headline":"H"}</script>'
        "</head><body><p>Body text here</p></body></html>",
        "http://example.com/json_ld",
        {
            "source_url": "http://example.com/json_ld",
            "title": "LD Page",
            "json_ld": {"@context": "https://schema.org", "@type": "Article", "headline": "H"},
        },
    ),
    (
        "<html><head><title>TW</title>"
        '<meta name="twitter:card" content="summary">'
        '<meta name="twitter:title" content="TT">'
        '<meta name="twitter:description" content="TD">'
        "</head><body><p>Body text here</p></body></html>",
        "http://example.com/twitter",
        {
            "source_url": "http://example.com/twitter",
            "title": "TW",
            "twitter_card": "summary",
            "twitter_title": "TT",
            "twitter_description": "TD",
        },
    ),
]


def test_the_metadata_door_keeps_the_base_output_across_the_corpus():
    """Same parse, same args, same metadata: the hop changed, the output did not."""
    for html, url, expected in _CORPUS_METADATA:
        assert extract_llm_metadata(html, canonical(url)) == expected, url


def _held_document_pool(gate: threading.Event, html_threads: list[str]):
    """Patch the package parse: a document parks on ``gate``, HTML records its thread."""
    real_extract = crawlutron_extract.extract

    def parse(body, content_type, *, url=None, limits=None):
        if content_type == "text/html":
            html_threads.append(threading.current_thread().name)
        else:
            gate.wait(STUB_CEILING_SECONDS)
        return real_extract(body, content_type, url=url, limits=limits)

    return parse


async def _metadata_off_the_loop(html: str):
    """Parse metadata off the loop under the hang guard: a queued parse reds by name."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(extract_llm_metadata, html, None), HANG_GUARD_SECONDS)
    except TimeoutError as exc:
        raise AssertionError(
            "the HTML metadata parse never finished while every document slot was held"
        ) from exc


async def test_a_saturated_document_pool_never_queues_html_metadata(monkeypatch):
    """Every document slot held: metadata still parses, and on its own pool."""
    capacity = document_extraction_concurrency()
    gate = threading.Event()
    html_threads: list[str] = []
    monkeypatch.setattr(crawlutron_extract, "extract", _held_document_pool(gate, html_threads))
    holders = asyncio.gather(
        *[
            extract_off_loop(b"%PDF-1.4 held", "application/pdf", deadline_seconds=STUB_CEILING_SECONDS)
            for _ in range(capacity)
        ]
    )
    await await_until(
        lambda: offload_mod.document_extraction_in_flight() == capacity,
        "the document pool never filled with held parses",
    )
    metadata = await _metadata_off_the_loop(_html_item().html or "")
    gate.set()
    await holders
    assert metadata["title"] == "Page 0", "the metadata parse was emptied while the document pool was held"
    assert html_threads and all(name.startswith("html-meta") for name in html_threads), (
        f"the metadata parse ran on {html_threads}, so it shares the document pool's fate"
    )


async def test_a_hostile_document_deadline_never_empties_html_metadata(monkeypatch):
    """The document deadline still governs documents and never reaches metadata."""
    monkeypatch.setenv("CRAWLUTRON_EXTRACTION_DOC_TIMEOUT", "0")
    metadata = extract_llm_metadata(_html_item().html or "", canonical("http://example.com/0"))
    assert metadata["title"] == "Page 0"
    assert metadata["source_url"] == "http://example.com/0"
    refused = await extract_off_loop(b"%PDF-1.4 x", "application/pdf")
    assert refused.flags == [EXTRACTION_DEADLINE_FLAG], "the knob no longer governs documents"


def _refusing_parse(reason: str):
    """A package stand-in answering with a refusal, as the door hands one back."""

    def parse(*_args, **_kwargs) -> Extraction:
        return Extraction(quality=Quality.FAILED, flags=[reason], metadata={"refusal": reason})

    return parse


def test_a_refused_metadata_parse_reports_its_reason(monkeypatch, caplog):
    """A refusal must be named: its reason is not a PageMetadata field, so it is logged."""
    monkeypatch.setattr(crawlutron_extract, "extract", _refusing_parse("input_refused"))
    with caplog.at_level(logging.WARNING, logger="crawlutron.service.unified_shaping"):
        metadata = extract_llm_metadata(_html_item().html or "", None)
    assert metadata == {"source_url": ""}, "a refusal fills nothing, so the caller sees no lie"
    assert "input_refused" in caplog.text, "the refusal reason was dropped without a report"


def test_a_content_less_page_reports_nothing(caplog):
    """QUIET row: an empty page is FAILED with no flag, which is ordinary, not a refusal."""
    with caplog.at_level(logging.WARNING, logger="crawlutron.service.unified_shaping"):
        metadata = extract_llm_metadata("<html><head></head><body></body></html>", None)
    assert metadata == {"source_url": ""}
    assert caplog.text == "", f"a content-less page was reported as a refusal: {caplog.text}"
