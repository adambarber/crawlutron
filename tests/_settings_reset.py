"""The suite's seam onto the process-wide settings cache.

Production never resets the cache; a test that patches the environment calls
``reset_settings_cache`` so the next read re-parses.
"""

from __future__ import annotations

from crawlutron.config.settings_cache import get_cached_settings


def reset_settings_cache() -> None:
    """Drop the cached instance so the next read re-parses the patched environment."""
    get_cached_settings.cache_clear()
