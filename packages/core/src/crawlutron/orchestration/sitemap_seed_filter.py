"""Bounded fail-open freshness filtering for sitemap seed candidates."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from safe_url.normalized_url import NormalizedUrl
from safe_url.url_redaction import redact_urls_in_text

if TYPE_CHECKING:
    from crawlutron.orchestration.request_pipeline import PipelineState
    from crawlutron.transport.content_cache import ContentCache

_logger = logging.getLogger(__name__)


async def fresh_sitemap_seeds(
    candidates: Iterable[tuple[NormalizedUrl, str | None]],
    content_cache: ContentCache | None,
    state: PipelineState,
    job_index: int,
) -> set[NormalizedUrl]:
    """Run the freshness filter off-loop; an unreadable cache fails open to re-crawl."""
    try:
        return await asyncio.to_thread(
            state.dependencies.fresh_seeds,
            candidates,
            content_cache,
            state.policy,
            settings=state.settings,
        )
    except Exception:
        # Fail open: an unreadable freshness cache re-crawls every candidate rather
        # than dropping the sitemap's seeds with a mislabelled fetch failure.
        _logger.warning("sitemap_seed_filter_failed", extra={"job": redact_urls_in_text(str(job_index))})
        return set()
