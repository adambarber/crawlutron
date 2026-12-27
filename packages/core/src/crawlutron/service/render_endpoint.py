"""``/v1/render`` endpoint core: pooled-browser render, in service.

Wraps service.render.render_request with the unified shape; service never imports api.
"""

import logging

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.browser_pool_exhausted import BrowserPoolExhaustedError
from crawlutron.models.render_request import RenderRequest
from crawlutron.models.unified_crawl_response import UnifiedCrawlResponse
from crawlutron.service.errors import BrowserPoolUnavailable, DomainError, ValidationRefusal
from crawlutron.service.receipts import receipt_signer_for
from crawlutron.service.render import render_request
from crawlutron.service.response_shaping import arender_response_from_result
from crawlutron.transport.browser_pool import PooledBrowserWorker, get_browser_pool

_logger = logging.getLogger(__name__)


async def render_rejection(error: ValueError) -> DomainError:
    """``/v1/render``'s reject envelope: 400, ValueError text as the message.

    ``code`` is the machine-readable contract clients branch on, so this is a named
    factory handed to the gate, not a literal at a raise.
    """
    return ValidationRefusal("validation_error", str(error), status=400)


async def render(
    payload: RenderRequest,
    settings: CrawlerSettings,
    policy_file_sha256: str | None = None,
) -> UnifiedCrawlResponse:
    """Render ``payload`` URLs with the pooled browser worker.

    Readiness and caller admission live at the door; refusals propagate as ``ValueError``.
    """
    # An absent pool refuses 503 (startup/shutdown) rather than an AttributeError 500.
    pool = get_browser_pool()
    if pool is None:
        raise BrowserPoolUnavailable()
    pooled_worker = PooledBrowserWorker(pool)
    try:
        result = await render_request(
            payload,
            settings=settings,
            worker=pooled_worker,
            policy_file_sha256=policy_file_sha256,
        )
    except BrowserPoolExhaustedError as error:
        _logger.warning("render_request_pool_exhausted", extra={"error": str(error)})
        raise BrowserPoolUnavailable(str(error)) from error
    _logger.info(
        "render_request_completed",
        extra={"url_count": len(result.get("results", []))},
    )
    # the SAME per-item shape guard /v1/crawl uses, so a result the adapter cannot read
    # degrades to a terminal failure for that item instead of 500ing the response.
    return await arender_response_from_result(result, receipt_signer=receipt_signer_for(settings))


__all__ = ["render", "render_rejection"]
