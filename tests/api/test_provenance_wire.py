"""ProvenanceBlock emission at the worker-thread shaping seam: off-loop, honest, header-blind."""

from __future__ import annotations

import hashlib
import threading

from crawlutron.models.crawl_diagnostics import CrawlDiagnostics
from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.provenance_block import ProvenanceBlock
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.service.response_shaping import (
    EnvelopeOptions,
    abuild_unified_crawl_response,
    build_unified_crawl_response,
    build_unified_result,
)
from crawlutron.vocabulary.identity import USER_AGENT_TOKEN
from crawlutron.vocabulary.strategies import HTTP_DECLARED_CRAWLER
from crawlutron_mcp.crawl_shaping import CrawlProjection, projected
from tests._result_builders import engine_result


def _item(
    *,
    headers: dict[str, str] | None = None,
    html: str | None = "<html>body</html>",
    markdown: str | None = "# Title\nbody",
    text: str | None = "body",
):
    """One engine result with a full robots block, overridable headers/content."""
    diagnostics: CrawlDiagnostics = {
        "robots": {
            "url": "https://example.com/robots.txt",
            "allowed": True,
            "crawl_delay_seconds": 2.0,
            "sitemaps": ["https://example.com/sitemap.xml"],
            "reused_from_engine": False,
            "evaluation": "evaluated",
        }
    }
    return engine_result(
        "https://example.com/a",
        "rendered",
        selected_strategy=HTTP_DECLARED_CRAWLER,
        html=html,
        markdown=markdown,
        text=text,
        headers={} if headers is None else headers,
        diagnostics=diagnostics,
    )


def test_the_public_builder_emits_one_exact_provenance_block():
    """Sync builder emits the block from allowlisted result fields; kills a deleted seam write."""
    item = _item(headers={"set-cookie": "session=abc"})
    response = build_unified_crawl_response([item])
    provenance = response.results[0].provenance
    assert provenance == ProvenanceBlock(
        schema_version="1",
        strategy=response.results[0].selected_strategy,
        ua_token=USER_AGENT_TOKEN,
        robots_allowed=True,
        robots_evaluation="evaluated",
        robots_source_url="https://example.com/robots.txt",
        raw_content_sha256=hashlib.sha256(b"<html>body</html>").hexdigest(),
        extracted_content_sha256=hashlib.sha256(b"# Title\nbody\x00body").hexdigest(),
    )
    assert response.model_dump()["results"][0]["provenance"] == provenance.model_dump()


async def test_provenance_is_computed_in_the_worker_thread_not_the_envelope(monkeypatch):
    """Async shaping computes provenance off the event loop; kills moving it to _response_envelope."""
    real = ProvenanceBlock.from_result
    seen_threads: list[int] = []

    def spy(cls: type[ProvenanceBlock], result: UnifiedCrawlResult) -> ProvenanceBlock:
        seen_threads.append(threading.get_ident())
        return real(result)

    monkeypatch.setattr(ProvenanceBlock, "from_result", classmethod(spy))
    response = await abuild_unified_crawl_response(
        [_item()], adapt=build_unified_result, options=EnvelopeOptions(request_id="r")
    )
    assert len(seen_threads) == 1
    assert seen_threads[0] != threading.get_ident()
    assert response.results[0].provenance is not None


def test_header_mutation_leaves_provenance_byte_identical():
    """Changing response headers never changes provenance bytes; kills folding header values."""
    first = build_unified_crawl_response(
        [_item(headers={"set-cookie": "session=alpha", "x-trace": "one"})]
    ).results[0]
    second = build_unified_crawl_response(
        [_item(headers={"set-cookie": "session=beta", "x-trace": "two"})]
    ).results[0]
    assert first.headers != second.headers
    assert first.provenance is not None and second.provenance is not None
    assert first.provenance.model_dump_json() == second.provenance.model_dump_json()


def test_failed_shaping_arm_emits_honest_null_provenance():
    """A poison item's failure fallback carries nulls, never content from the doomed item."""
    item = _item(
        headers={"set-cookie": "secret"},
        html="<html>doomed</html>",
        markdown="# doomed",
        text="doomed",
    )

    def exploding(result, *, delta_context=None, chunking=None):
        del delta_context, chunking
        raise RuntimeError("shape failed")

    response = build_unified_crawl_response([item], adapt=exploding)
    result = response.results[0]
    assert result.status == CrawlStatus.failed
    assert result.error == "result_shaping_failed"
    assert result.provenance == ProvenanceBlock(
        schema_version="1",
        strategy=None,
        ua_token=USER_AGENT_TOKEN,
        robots_allowed=None,
        robots_evaluation=None,
        robots_source_url=None,
        raw_content_sha256=None,
        extracted_content_sha256=None,
    )


def test_empty_delivery_through_builder_reports_both_hashes_none():
    """Empty html/markdown/text yields None hashes through the builder; kills hashing ''."""
    item = _item(html="", markdown="", text="")
    response = build_unified_crawl_response([item])
    provenance = response.results[0].provenance
    assert provenance is not None
    assert provenance.raw_content_sha256 is None
    assert provenance.extracted_content_sha256 is None


async def test_mcp_full_projection_keeps_provenance_and_extract_drops_it():
    """MCP full crawl keeps the block; extracted projection stays quiet without it."""
    response = build_unified_crawl_response([_item()])
    assert response.results[0].provenance is not None

    async def full_response() -> object:
        return response

    async def extracted_response() -> object:
        return response

    full = await projected(full_response(), CrawlProjection.from_crawl)
    assert full.results[0].provenance == response.results[0].provenance
    extracted = await projected(extracted_response(), CrawlProjection.from_extract)
    assert not hasattr(extracted, "provenance")
    assert extracted.pages[0].markdown == "# Title\nbody"
