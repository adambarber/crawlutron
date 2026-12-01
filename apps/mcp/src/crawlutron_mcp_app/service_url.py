"""Service discovery for the MCP app: an env URL plus an explicit flag override.

The running-service requirement is operational (compose health + this URL), never
a manifest dependency. Resolution is total: an unset/empty knob falls back.
"""

from __future__ import annotations

import os

from crawlutron.deployment import DEFAULT_BASE_URL

__all__ = ["resolve_api_key", "resolve_base_url"]


def _non_empty(value: str | None) -> str | None:
    """A knob value with empty/whitespace treated as unset (the shell's ``:-``)."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def resolve_base_url(flag: str | None = None) -> str:
    """The explicit flag, else ``CRAWLUTRON_BASE_URL``, else the documented default."""
    return _non_empty(flag) or _non_empty(os.environ.get("CRAWLUTRON_BASE_URL")) or DEFAULT_BASE_URL


def resolve_api_key(flag: str | None = None) -> str | None:
    """The explicit flag, else ``CRAWLUTRON_API_KEY``; absent is a real value (anonymous)."""
    return _non_empty(flag) or _non_empty(os.environ.get("CRAWLUTRON_API_KEY"))
