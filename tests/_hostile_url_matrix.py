"""Shared hostile-URL matrix: every door sweeps the same hostile URL shapes."""

from __future__ import annotations

HOSTILE_URLS: tuple[str, ...] = (
    "http://[::1",
    "http://[::1]:99999/",
    "http://example.com:/",
    "http:example.com",
    "//example.com",
    "http://example.com/#a#b",
    "http://exa%zzmple.com/",
    "http://example.com/%zz",
    "http://[fe80::1%25eth0]/",
    "http://user@/path",
    "http://:@example.com/",
    "http://.example.com/",
    "http://example.com..../",
    "http://example.com:0/",
    "https://[v7.x]/",
)

__all__ = ["HOSTILE_URLS"]
