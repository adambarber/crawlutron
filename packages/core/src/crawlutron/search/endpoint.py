"""``/v1/search`` endpoint handler."""

from __future__ import annotations

import logging
import time

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.search_request import SearchRequest
from crawlutron.models.search_response import SearchResponse
from crawlutron.models.search_result_item import SearchResultItem
from crawlutron.runtime.metrics import get_metrics
from crawlutron.search.providers import SearchProviderError, SearchProviderUnavailable
from crawlutron.search.providers_api import get_search_provider
from crawlutron.service.caller_auth import CALLER_QUOTA_ADMISSION, CallerQuotaAdmission, Tracking
from crawlutron.service.errors import SearchProviderError as DomainProviderError
from crawlutron.service.errors import SearchProviderUnavailable as DomainProviderUnavailable
from crawlutron.vocabulary.limits import (
    DEFAULT_SEARCH_LIMIT,
    MAX_SEARCH_LIMIT,
    SEARCH_TIMEOUT_SECONDS,
)
from safe_url.url_redaction import redact_urls_in_text

logger = logging.getLogger(__name__)


async def search(
    payload: SearchRequest,
    *,
    settings,
    caller: CallerIdentity | None = None,
    caller_auth: CallerQuotaAdmission | None = None,
    tracking: Tracking | None = None,
) -> SearchResponse:
    """Run a web search against the configured provider and shape the results.

    Readiness admission (``request_gate``) lives at the door; the caller-quota
    admission is entered here once, before the paid provider resolves.
    """
    port = CALLER_QUOTA_ADMISSION if caller_auth is None else caller_auth
    active_caller = caller if caller is not None else port.anonymous_caller()
    caller_id = active_caller.caller_id
    async with port.admit(active_caller, 0, tracking=tracking or Tracking()):
        try:
            provider = get_search_provider(settings)
        except SearchProviderUnavailable as error:
            logger.warning("search_request_unavailable", extra={"error": str(error)})
            raise DomainProviderUnavailable(str(error)) from error
        limit = max(1, min(payload.limit or DEFAULT_SEARCH_LIMIT, MAX_SEARCH_LIMIT))
        started = time.monotonic()
        try:
            results = await provider.search(payload.query, limit, float(SEARCH_TIMEOUT_SECONDS))
        except SearchProviderError as error:
            await get_metrics().observe_search(provider=provider.name, errors=1, caller_id=caller_id)
            logger.warning(
                "search_request_provider_error",
                extra={"provider": provider.name, "error": redact_urls_in_text(str(error))},
            )
            raise DomainProviderError(str(error)) from error
        elapsed_ms = (time.monotonic() - started) * 1000
        await get_metrics().observe_search(
            provider=provider.name, results=len(results), elapsed_ms=elapsed_ms, caller_id=caller_id
        )
        logger.info(
            "search_request_completed",
            extra={
                "provider": provider.name,
                "query": redact_urls_in_text(payload.query, mask_path=True),
                "result_count": len(results),
            },
        )
        return SearchResponse(
            success=True,
            query=payload.query,
            provider=provider.name,
            limit=len(results),
            data=[
                SearchResultItem(url=item.url, title=item.title, description=item.description)
                for item in results
            ],
        )


__all__ = ["search"]
