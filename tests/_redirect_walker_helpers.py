"""The injected ``store_cookies`` seam used by RedirectWalker tests."""

from __future__ import annotations

from collections.abc import Mapping

from safe_url.normalized_url import NormalizedUrl


class _CookieStore:
    """The injected ``store_cookies`` seam; records each (url, headers) planting."""

    def __init__(self) -> None:
        self.calls: list[tuple[NormalizedUrl, dict[str, str]]] = []

    async def __call__(self, url: NormalizedUrl, headers: Mapping[str, str]) -> None:
        self.calls.append((url, dict(headers)))
