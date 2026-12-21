"""Named wire residual: exact raw echo fields kept by base contract.

Pinned fields: original_url, normalized_url, final_url, next_page_url, metadata url and source_url.
"""

from __future__ import annotations

import json

from crawlutron.models.page_metadata_response import PageMetadataResponse
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron_extract import extract
from safe_url import HostPolicy, NormalizedUrl

_SECRET = "https://e.test/p?token=SECRETVAL"
_POLICY = HostPolicy.unrestricted()


def _normalized() -> NormalizedUrl:
    return NormalizedUrl(_SECRET, policy=_POLICY)


def test_wire_result_url_fields_echo_raw_admitted_urls() -> None:
    """NAMED RESIDUAL: UnifiedCrawlResult url fields remain raw on the wire."""
    normalized = _normalized()
    result = UnifiedCrawlResult(
        original_url=_SECRET,
        normalized_url=normalized,
        final_url=normalized,
        next_page_url=normalized,
        status="success",
        classification="rendered",
        metadata=PageMetadataResponse(source_url=_SECRET),
    )
    dumped = json.loads(result.model_dump_json())
    assert dumped["original_url"] == _SECRET
    assert dumped["normalized_url"] == _SECRET
    assert dumped["final_url"] == _SECRET
    assert dumped["next_page_url"] == _SECRET
    assert dumped["metadata"]["source_url"] == _SECRET
    assert "SECRETVAL" in result.model_dump_json()


def test_extraction_metadata_url_field_echoes_raw_input() -> None:
    """NAMED RESIDUAL: extraction metadata.url is the raw caller URL, never rewritten."""
    result = extract(b"<p>x</p>", "text/html", url=_SECRET)
    assert result.metadata["url"] == _SECRET
    assert "SECRETVAL" in json.dumps(result.metadata)


def test_metadata_response_source_url_echoes_raw_input() -> None:
    """NAMED RESIDUAL: PageMetadataResponse.source_url is raw text on the wire."""
    response = PageMetadataResponse(source_url=_SECRET)
    dumped = json.loads(response.model_dump_json())
    assert dumped["source_url"] == _SECRET
    assert "SECRETVAL" in response.model_dump_json()
