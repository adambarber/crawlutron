"""Shared sitemap XML builders and routed fetcher for sitemap walk tests."""

from __future__ import annotations

from tests._fetch_doubles import FetcherDouble

_INDEX_OPEN = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
_URLSET_OPEN = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'


def index(*children: str) -> str:
    """One sitemap index document naming ``children``."""
    inner = "".join(f"<sitemap><loc>{child}</loc></sitemap>" for child in children)
    return f"{_INDEX_OPEN}{inner}</sitemapindex>"


def urlset(*locs: str) -> str:
    """One sitemap urlset document naming ``locs``."""
    inner = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"{_URLSET_OPEN}{inner}</urlset>"


def routed(routes: dict[str, str]) -> FetcherDouble:
    """A sitemap origin serving ``routes``; anything else answers an empty urlset."""

    def answer(url, *_args):
        return (200, routes.get(url.raw, urlset()), "application/xml")

    return FetcherDouble(answer)
