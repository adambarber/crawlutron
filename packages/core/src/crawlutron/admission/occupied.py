"""The occupied-set seam shared by link admission and requeue."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from safe_url.normalized_url import NormalizedUrl

__all__ = ["OccupiedSet", "occupied_size"]


class OccupiedSet(Protocol):
    """A membership view that also reports the true occupied page count."""

    def __contains__(self, url: object) -> bool: ...

    def add(self, url: NormalizedUrl) -> None: ...

    def discard(self, url: object) -> None: ...

    def update(self, urls: Iterable[NormalizedUrl]) -> None: ...

    def occupied_count(self) -> int: ...


def occupied_size(known: set[NormalizedUrl] | OccupiedSet) -> int:
    """Occupied page count: plain sets report len, views their SQL count."""
    if isinstance(known, set):
        return len(known)
    return known.occupied_count()
