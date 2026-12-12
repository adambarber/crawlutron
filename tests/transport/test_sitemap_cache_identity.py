"""A sitemap walk is cached under its complete identity: every bound that shaped it
is part of its key, so a wider caller never reads a narrower walk's entry.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from crawlutron.transport.fetch_helpers import (
    SITEMAP_CACHE,
    SITEMAP_MAX_DEPTH,
    SITEMAP_MAX_DOCUMENTS,
    SITEMAP_MAX_URLS,
    fetch_sitemap_urls,
)
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_ROOT = "http://bounds.test/sitemap.xml"
type _Pages = set[tuple[NormalizedUrl, str | None]]
type _Walk = Callable[[], Awaitable[_Pages]]

_INDEX_OPEN = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
_URLSET_OPEN = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'


def _index(*children: str) -> str:
    inner = "".join(f"<sitemap><loc>{child}</loc></sitemap>" for child in children)
    return f"{_INDEX_OPEN}{inner}</sitemapindex>"


def _urlset(*locs: str) -> str:
    inner = "".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    return f"{_URLSET_OPEN}{inner}</urlset>"


def _routed(routes: dict[str, str]) -> FetcherDouble:
    def answer(url, *_args):
        return (200, routes.get(url.raw, _urlset()), "application/xml")

    return FetcherDouble(answer)


async def _narrow_then_wide(narrow: _Walk, wide: _Walk) -> tuple[_Pages, _Pages]:
    """One narrow walk then one wide walk over the same URL; cleared after."""
    try:
        narrow_set = await narrow()
        wide_set = await wide()
    finally:
        SITEMAP_CACHE.clear()
    return narrow_set, wide_set


def _pages(
    fetcher: FetcherDouble,
    root: NormalizedUrl,
    *,
    max_urls: int = SITEMAP_MAX_URLS,
    max_depth: int = SITEMAP_MAX_DEPTH,
    max_documents: int = SITEMAP_MAX_DOCUMENTS,
    timeout: float = 10.0,
) -> _Walk:
    """A walk over ``root`` under one caller's bounds, bound but not yet run."""

    async def run() -> _Pages:
        return await fetch_sitemap_urls(
            fetcher,
            root,
            timeout,
            max_urls=max_urls,
            max_depth=max_depth,
            max_documents=max_documents,
            host_policy=UNRESTRICTED_HOST_POLICY,
        )

    return run


def _fan_tree(root_url: str, pages: int) -> dict[str, str]:
    """An index of ``pages`` children, each a urlset resolving one page."""
    children = [f"{root_url}/child{i}.xml" for i in range(pages)]
    routes = {root_url: _index(*children)}
    routes.update({child: _urlset(f"{root_url}/p{i}") for i, child in enumerate(children)})
    return routes


async def test_a_wider_page_budget_is_not_served_a_narrower_walk() -> None:
    fetcher = _routed(_fan_tree(_ROOT, 5))
    root = canonical(_ROOT)
    narrow, wide = await _narrow_then_wide(
        _pages(fetcher, root, max_urls=2), _pages(fetcher, root, max_urls=5)
    )
    assert len(narrow) == 2, narrow
    assert len(wide) == 5, "the narrow walk's entry answered the caller with the wider page budget"


def _chain_routes() -> dict[str, str]:
    return {
        _ROOT: _index(f"{_ROOT}/mid.xml"),
        f"{_ROOT}/mid.xml": _index(f"{_ROOT}/leaf.xml"),
        f"{_ROOT}/leaf.xml": _urlset(f"{_ROOT}/page"),
    }


async def test_a_deeper_walk_is_not_served_a_shallower_one() -> None:
    fetcher = _routed(_chain_routes())
    root = canonical(_ROOT)
    narrow, wide = await _narrow_then_wide(
        _pages(fetcher, root, max_depth=1), _pages(fetcher, root, max_depth=3)
    )
    assert narrow == set(), narrow
    assert len(wide) == 1, "the shallow walk's entry answered the caller with the deeper budget"


async def test_a_larger_node_budget_is_not_served_a_smaller_walk() -> None:
    fetcher = _routed(_chain_routes())
    root = canonical(_ROOT)
    narrow, wide = await _narrow_then_wide(
        _pages(fetcher, root, max_documents=2), _pages(fetcher, root, max_documents=3)
    )
    assert narrow == set(), narrow
    assert len(wide) == 1, "the smaller walk's entry answered the caller with the larger node budget"


async def test_a_longer_timeout_is_not_served_a_shorter_walk() -> None:
    routes = {_ROOT: _index(f"{_ROOT}/child.xml"), f"{_ROOT}/child.xml": _urlset(f"{_ROOT}/page")}

    async def answer(url, _headers, timeout, *_args):
        if timeout < 5:  # the short walk's child is a transport failure, so it caches empty
            return (500, "", "application/xml")
        return (200, routes.get(url.raw, _urlset()), "application/xml")

    narrow, wide = await _narrow_then_wide(
        _pages(FetcherDouble(answer), canonical(_ROOT), timeout=0.05),
        _pages(FetcherDouble(answer), canonical(_ROOT)),
    )
    assert narrow == set(), narrow
    assert len(wide) == 1, "the short-timeout walk's entry answered the caller with the longer timeout"


async def test_parallel_callers_with_different_bounds_do_not_share_one_walk() -> None:
    root = canonical(_ROOT)
    routes = _fan_tree(root.raw, 5)

    async def slow_answer(url, *_args):
        for _ in range(5):
            await asyncio.sleep(0)
        return (200, routes.get(url.raw, _urlset()), "application/xml")

    fetcher = FetcherDouble(slow_answer)
    try:
        narrow, wide = await asyncio.gather(
            fetch_sitemap_urls(fetcher, root, 10, max_urls=2, host_policy=UNRESTRICTED_HOST_POLICY),
            fetch_sitemap_urls(fetcher, root, 10, max_urls=5, host_policy=UNRESTRICTED_HOST_POLICY),
        )
    finally:
        SITEMAP_CACHE.clear()
    assert len(narrow) == 2, narrow
    assert len(wide) == 5, "a parallel caller joined a walk bounded by another caller's budget"


async def test_the_same_bounds_still_reuse_the_walk() -> None:
    """The positive control: keying by bounds must not turn the cache off."""
    root = canonical(_ROOT)
    fetcher = _routed(_fan_tree(root.raw, 5))
    try:
        first = await fetch_sitemap_urls(fetcher, root, 10, max_urls=5, host_policy=UNRESTRICTED_HOST_POLICY)
        fetched = len(fetcher.calls)
        second = await fetch_sitemap_urls(fetcher, root, 10, max_urls=5, host_policy=UNRESTRICTED_HOST_POLICY)
    finally:
        SITEMAP_CACHE.clear()
    assert first == second
    assert len(fetcher.calls) == fetched, "an identical caller re-walked a cached sitemap"
