"""Typed scope matcher: match links against a crawl scope on typed URL
components instead of a caller-supplied regex.
"""

from __future__ import annotations

from safe_url.normalized_url import NormalizedUrl

__all__ = ["scope_allows"]


def scope_allows(scope: NormalizedUrl | None, candidate: NormalizedUrl) -> bool:
    """Typed scope check. None is unscoped; site must match; path is slash-bounded
    (equality or child-of, never raw prefix)."""
    if scope is None:
        return True
    if candidate.site != scope.site:
        return False
    if scope.path == "/":
        return True
    if candidate.path == scope.path:
        return True
    if scope.path.endswith("/"):
        return candidate.path.startswith(scope.path)
    return candidate.path.startswith(scope.path + "/")
