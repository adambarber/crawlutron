"""Typed scope matcher: match links against a crawl scope on typed URL
components instead of a caller-supplied regex.
"""

from __future__ import annotations

from safe_url.normalized_url import NormalizedUrl

__all__ = ["scope_allows"]


def scope_allows(scope: NormalizedUrl | None, candidate: NormalizedUrl) -> bool:
    """Typed scope check. None is unscoped; otherwise match site and path prefix."""
    if scope is None:
        return True
    if candidate.site != scope.site:
        return False
    return candidate.path.startswith(scope.path)
