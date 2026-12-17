"""Request-pipeline state builder shared by sitemap seed tests."""

from __future__ import annotations

import asyncio

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.http_fetcher import HttpFetcher
from crawlutron.orchestration.engine import fresh_seeds
from crawlutron.orchestration.request_pipeline import PipelineDependencies, PipelineState
from crawlutron.orchestration.resource_governor import resource_governor
from crawlutron.storage import result_store
from crawlutron.transport.cache import HttpCache as _HttpCache
from crawlutron.transport.content_cache import ContentCache as _ContentCache
from crawlutron_admit.sensing.pressure_gates import ResourceGate
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl


def build_pipeline_state(
    *,
    payload_url: str,
    url_pairs: list[tuple[str, NormalizedUrl]],
    policy: CrawlPolicy,
    settings: CrawlerSettings,
    fetcher: HttpFetcher,
    content_cache: _ContentCache,
) -> PipelineState:
    """One production pipeline state wired for sitemap seed tests."""
    return PipelineState(
        payload=CrawlRequest(url=payload_url),
        settings=settings,
        url_pairs=url_pairs,
        policy=policy,
        fetcher=fetcher,
        cffi=fetcher,
        host_policy=HostPolicy.unrestricted(),
        shutdown_event=asyncio.Event(),
        browser_worker=None,
        cache=_HttpCache(),
        content_cache=None,
        webhook_url=None,
        spill_store=result_store.CrawlSpillStore(":memory:"),
        dependencies=PipelineDependencies(
            get_content_cache=lambda: content_cache,
            fresh_seeds=fresh_seeds,
            fetch_and_decode=None,
            shared_http_cache=_HttpCache(),
            resource_gate=ResourceGate(memory_ratio=lambda: 0.0, cpu_ratio=lambda: 0.0),
            resource_governor=resource_governor(),
        ),
    )
