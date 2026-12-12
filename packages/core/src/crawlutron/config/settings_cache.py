"""The process-wide settings cache: one parse of os.environ per process.

Tests reset it through ``get_cached_settings.cache_clear()``; production never does.
"""

from __future__ import annotations

from functools import cache

from crawlutron.config.settings import CrawlerSettings


@cache
def get_cached_settings() -> CrawlerSettings:
    """Return the settings for this process, parsing os.environ once."""
    return CrawlerSettings.from_mapping()
