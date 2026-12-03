"""Helper for building crawl tasks in transport tests."""

from __future__ import annotations

from crawlutron.models.crawl_task import CrawlTask
from tests._policy_factories import canonical


def _task(index: int, url: str) -> CrawlTask:
    return CrawlTask(index=index, original_url=url, normalized_url=canonical(url))
