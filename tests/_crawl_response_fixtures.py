"""Shared payload builders for stored single-shot crawl responses."""

from __future__ import annotations

from crawlutron.models.crawl_status import CrawlStatus
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.models.unified_crawl_result import UnifiedCrawlResult
from crawlutron.vocabulary.taxonomy import CrawlClassification
from tests._policy_factories import canonical


def completed_single_shot_payload(request_id: str = "test-id") -> dict[str, object]:
    """The stored response payload one completed single-shot crawl leaves."""
    result = UnifiedCrawlResult(
        original_url="http://example.com/",
        normalized_url=canonical("http://example.com/"),
        final_url=canonical("http://example.com/"),
        status=CrawlStatus.success,
        classification=CrawlClassification.rendered,
        selected_strategy="HTTP_DECLARED_CRAWLER",
    )
    return UnifiedCrawlResponse(
        request_id=request_id,
        submitted_count=1,
        policy_schema_version="2026-06-23",
        success=True,
        results=[result],
    ).model_dump()


__all__ = ["completed_single_shot_payload"]
