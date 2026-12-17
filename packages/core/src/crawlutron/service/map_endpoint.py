"""The mapping core behind ``/v1/map`` (HTTP door stays in api.map_endpoint)."""

import asyncio
import logging
import time

from crawlutron.config.settings_cache import get_cached_settings
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.discovery_config import DiscoveryConfig
from crawlutron.models.map_request import MapRequest
from crawlutron.models.site_map_response import SiteMapPayload
from crawlutron.service.crawl_executor import execute_crawl
from crawlutron.service.errors import DomainError
from crawlutron.service.main_helpers import record_crawl_completion
from crawlutron.service.site_map import build_site_map
from crawlutron.vocabulary.limits import MAX_DISCOVERED_LINKS
from safe_url.host_policy import HostPolicy

logger = logging.getLogger(__name__)


async def map_site(
    payload: MapRequest,
    settings=None,  # injected via Depends(get_settings)
    shutdown_event: asyncio.Event | None = None,  # injected via Depends(get_shutdown_event)
) -> SiteMapPayload:
    """Map ``payload.root_url`` to its discovered-link frontier.

    Readiness admission (``request_gate``) and caller admission (``admit``) live
    at the door; this runs only the mapping crawl.
    """
    if payload.policy.chunking is not None:
        # The site-map response carries URLs only, so chunks could never reach the wire.
        raise DomainError(
            422,
            "chunking_not_supported_on_map",
            "policy.chunking is not supported on /v1/map: the site-map response carries URLs only. "
            "Call POST /v1/crawl or POST /v1/jobs with "
            "policy.chunking={'strategy': 'heading_path'} to receive chunks, or omit policy.chunking.",
            {"field": "policy.chunking", "supported_doors": ["/v1/crawl", "/v1/jobs"]},
        )
    # Built on the model, not a dumped dict: the engine receives what pydantic
    # validated, reshaped into the declared request model discovery forces on.
    policy = payload.policy.model_copy(
        update={
            "discovery": DiscoveryConfig(robots=True, sitemaps=True, feeds=True),
            "limits": payload.policy.limits.model_copy(update={"max_discovered_links": MAX_DISCOVERED_LINKS}),
        }
    )
    crawl = CrawlRequest(url=payload.url, policy=policy)
    _crawl_started = time.monotonic()
    active_settings = settings or get_cached_settings()
    result = await execute_crawl(
        crawl,
        settings=active_settings,
        shutdown_event=shutdown_event,
    )
    await record_crawl_completion(
        result,
        _crawl_started,
        event="map_request_completed",
        logger=logger,
    )
    return build_site_map(result, host_policy=HostPolicy.from_settings(active_settings))


__all__ = ["map_site"]
