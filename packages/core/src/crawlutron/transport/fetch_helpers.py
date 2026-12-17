"""Shared HTTP fetch helpers for robots.txt and sitemap parsing.

Centralizes the common pattern of fetching, decompressing, and decoding
robots.txt/sitemap.xml responses used in engine.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import html
import logging
from bisect import bisect_right as _bisect_right
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from crawlutron.models.http_fetcher import HttpFetcher as HttpFetcher
from crawlutron.runtime import process_state
from crawlutron.safety.bounded_ttl import BoundedTTLCache
from crawlutron.transport.discovery_fetch import fetch_text
from crawlutron.vocabulary.limits import (
    SITEMAP_CACHE_MAX_ENTRIES,
    SITEMAP_CACHE_TTL_SECONDS,
    SITEMAP_FAILURE_TTL_SECONDS,
    SITEMAP_FANOUT_TIMEOUT_SECONDS,
    SITEMAP_INDEX_FANOUT,
    SITEMAP_MAX_DEPTH,
    SITEMAP_MAX_DOCUMENTS,
    SITEMAP_MAX_URLS,
)
from crawlutron_admit import Count, Duration
from crawlutron_admit.task_scope import Grace, NamedRegistry, ScopeRefused, TaskScope
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl

logger = logging.getLogger(__name__)

#: One sitemap walk's complete identity: the URL and policy plus every bound that
#: shapes the resolved set, so a truncated walk can never answer a wider caller.
type SitemapCacheKey = tuple[str, HostPolicy, int, int, int, float]


def sitemap_cache_key(
    sitemap_url: NormalizedUrl,
    host_policy: HostPolicy,
    timeout_seconds: float,
    *,
    max_depth: int = SITEMAP_MAX_DEPTH,
    max_urls: int = SITEMAP_MAX_URLS,
    max_documents: int = SITEMAP_MAX_DOCUMENTS,
) -> SitemapCacheKey:
    """The one spelling of a sitemap cache key: every input that shapes the walk."""
    return (sitemap_url.raw, host_policy, max_depth, max_urls, max_documents, timeout_seconds)


@dataclass
class _SitemapWalk:
    """The shared state of one recursion pass, mutated by every visited node.

    ``visited`` and ``page_urls`` are carried through the fan-out and mutated
    in place, so a walk that hits its caps resolves in fewer passes."""

    fetcher: HttpFetcher
    timeout_seconds: float
    host_policy: HostPolicy
    max_depth: int
    max_urls: int
    max_documents: int
    visited: set[NormalizedUrl]
    page_urls: set[tuple[NormalizedUrl, str | None]] = field(default_factory=set)
    documents: int = 0
    truncated: bool = False

    def cache_key(self, url: NormalizedUrl) -> SitemapCacheKey:
        """This walk's complete cache identity for ``url`` -- bounds included."""
        return sitemap_cache_key(
            url,
            self.host_policy,
            self.timeout_seconds,
            max_depth=self.max_depth,
            max_urls=self.max_urls,
            max_documents=self.max_documents,
        )


async def single_flight[K, T](
    inflight: dict[K, asyncio.Task[T]],
    key: K,
    factory: Callable[[], Awaitable[T]],
) -> T:
    task = inflight.get(key)
    if task is None:

        async def run() -> T:
            return await factory()

        task = asyncio.create_task(run())
        inflight[key] = task

        def discard(done: asyncio.Task[T]) -> None:
            if inflight.get(key) is done:
                inflight.pop(key, None)

        task.add_done_callback(discard)
    return await asyncio.shield(task)


# Sitemap cache: one locked, bounded, TTL'd store (crawlutron.safety.bounded_ttl).
# The lock lives inside the chokepoint, so no call site can forget it.
SITEMAP_CACHE: BoundedTTLCache[SitemapCacheKey, tuple[list, str | None, str | None]] = BoundedTTLCache(
    max_entries=SITEMAP_CACHE_MAX_ENTRIES, ttl=SITEMAP_CACHE_TTL_SECONDS
)


# Body size past which the lastmod association runs in a worker thread.
_COLLECT_OFFLOAD_MIN_BYTES = 262_144


def _tag_at(text: str, tag: str, index: int) -> int:
    """End offset of the case-insensitive ``tag`` at ``index``, or -1."""
    end = index + len(tag)
    return end if end <= len(text) and text[index:end].lower() == tag else -1


def _find_tag(text: str, tag: str, start: int) -> int:
    """Offset of the next case-insensitive ``tag`` at or after ``start``, or -1."""
    index = text.find("<", start)
    while index != -1:
        if _tag_at(text, tag, index) != -1:
            return index
        index = text.find("<", index + 1)
    return -1


def _iter_loc_matches(text: str) -> Iterator[tuple[int, str]]:
    """Linear scan for ``<loc>`` bodies with the retired regex's exact spans."""
    pos = 0
    length = len(text)
    while (start := _find_tag(text, "<loc>", pos)) != -1:
        index = start + len("<loc>")
        while index < length and text[index].isspace():
            index += 1
        body_start = index
        while index < length and text[index] != "<" and not text[index].isspace():
            index += 1
        body = text[body_start:index]
        while index < length and text[index].isspace():
            index += 1
        end = _tag_at(text, "</loc>", index) if body else -1
        if end == -1:
            pos = start + 1
            continue
        yield start, body
        pos = end


def _iter_lastmod_matches(text: str) -> Iterator[tuple[int, str]]:
    """Linear scan for ``<lastmod>`` bodies with the retired regex's exact spans."""
    pos = 0
    while (start := _find_tag(text, "<lastmod>", pos)) != -1:
        body_start = start + len("<lastmod>")
        body_end = text.find("<", body_start)
        end = _tag_at(text, "</lastmod>", body_end) if body_end > body_start else -1
        if end == -1:
            pos = start + 1
            continue
        yield start, text[body_start:body_end]
        pos = end


def admit_same_site_loc(base: NormalizedUrl, candidate: str) -> NormalizedUrl | None:
    """Resolve one sitemap loc against ``base`` and admit it only on the same site.

    ``resolve`` admits any public host on its own, so this site filter -- not the
    resolve -- is the security boundary. None is a refusal or an unparseable loc.
    """
    admitted = base.resolve(candidate)
    if admitted is None or admitted.site != base.site:
        return None
    return admitted


def admit_same_site_locs(
    base: NormalizedUrl, candidates: Iterable[str], *, limit: int | None = None
) -> list[NormalizedUrl]:
    """Every candidate that :func:`admit_same_site_loc` admits, up to ``limit``.

    The cap bounds accepted locs, not raw lines, so a hostile body cannot spend
    the budget on foreign or unparseable entries.
    """
    admitted: list[NormalizedUrl] = []
    for candidate in candidates:
        if limit is not None and len(admitted) >= limit:
            break
        loc = admit_same_site_loc(base, candidate)
        if loc is not None:
            admitted.append(loc)
    return admitted


def _collect_page_entries(
    text: str,
    current_url: NormalizedUrl,
    page_urls: set[tuple[NormalizedUrl, str | None]],
) -> None:
    """Associate each page ``<loc>`` with its neighboring ``<lastmod>``.

    Matched by byte offsets so wrapped and bare entry shapes both parse; the
    ascending lastmod offsets bisect in, keeping large sitemaps linear."""
    loc_items = [(pos, html.unescape(body)) for pos, body in _iter_loc_matches(text)]
    lastmod_items = [(pos, body.strip()) for pos, body in _iter_lastmod_matches(text)]
    # finditer yields ascending offsets, so these positions are already sorted.
    lastmod_positions = [pos for pos, _ in lastmod_items]
    text_end = len(text)
    for idx, (pos, loc) in enumerate(loc_items):
        next_pos = loc_items[idx + 1][0] if idx + 1 < len(loc_items) else text_end
        first = _bisect_right(lastmod_positions, pos)
        lastmod = (
            lastmod_items[first][1]
            if first < len(lastmod_positions) and lastmod_positions[first] < next_pos
            else None
        )
        admitted = admit_same_site_loc(current_url, loc)
        if admitted is not None:
            page_urls.add((admitted, lastmod))


async def _fanout_sitemap_children(
    walk: _SitemapWalk, current_url: NormalizedUrl, children: list[str], depth: int
) -> None:
    """Schedule bounded fan-out over one sitemapindex's children."""
    scope = TaskScope.process(
        registry=NamedRegistry("process:sitemap-fanout", Count(SITEMAP_INDEX_FANOUT), Duration(0.25)),
        grace=Grace(1.0),
    )
    # Admission first: a foreign child must not consume a fan-out slot or a wall
    # clock second, and the page cap bounds what is left to walk.
    admitted_children = [
        child
        for child in admit_same_site_locs(
            current_url, children, limit=max(0, walk.max_urls - len(walk.page_urls))
        )
        if child not in walk.visited
    ]
    try:
        for offset in range(0, len(admitted_children), SITEMAP_INDEX_FANOUT):
            if len(walk.page_urls) >= walk.max_urls:
                break
            chunk = admitted_children[offset : offset + SITEMAP_INDEX_FANOUT]
            handles = []
            for child in chunk:
                work = functools.partial(_recurse_sitemap, walk, child, depth + 1, None)
                handles.append(await scope.spawn(work))
            if handles:
                tasks = [handle.task for handle in handles]
                done, _ = await asyncio.wait(tasks, timeout=SITEMAP_FANOUT_TIMEOUT_SECONDS)
                for handle in handles:
                    if handle.task in done:
                        scope.stop_now(handle)
                    else:
                        # Stragglers stop through the door so one slow server
                        # cannot gate the entire resolution.
                        with contextlib.suppress(ScopeRefused):
                            await scope.stop(handle, Grace(1.0))
    finally:
        await scope.__aexit__(None, None, None)


async def _recurse_sitemap(
    walk: _SitemapWalk,
    current_url: NormalizedUrl,
    depth: int,
    cond_headers: Mapping[str, str] | None,
) -> tuple[str | None, str | None]:
    """Resolve one sitemap node into ``walk.page_urls``, recursing into indexes.

    Mutates ``walk.page_urls``; returns ``(etag, last_modified)``."""
    etag: str | None = None
    last_modified: str | None = None
    if depth > walk.max_depth or current_url in walk.visited or len(walk.page_urls) >= walk.max_urls:
        return etag, last_modified
    if walk.documents >= walk.max_documents:
        # A total node budget, not a page count: an all-index tree yields no
        # pages, so a page-only cap lets it fan out without limit.
        walk.truncated = True
        return etag, last_modified
    walk.visited.add(current_url)
    walk.documents += 1
    try:
        text, etag, last_modified, not_modified = await asyncio.wait_for(
            fetch_text(walk.fetcher, current_url, cond_headers, walk.timeout_seconds),
            timeout=walk.timeout_seconds,
        )
    except BaseException:
        # A node that failed was never resolved: drop the claim so a later
        # reference (or pass) retries it instead of skipping it for the walk's life.
        walk.visited.discard(current_url)
        raise
    if not_modified:
        # 304: reuse the previously resolved URLs. get_stale, not get: the
        # entry must be PRESENT, not fresh -- the origin confirmed the set.
        prev = SITEMAP_CACHE.get_stale(walk.cache_key(current_url))
        if prev:
            walk.page_urls.update(prev[0])
        return etag, last_modified
    if text is None:
        # No body and no cached set (transport failure, 5xx, ...): same retry rule.
        walk.visited.discard(current_url)
        return etag, last_modified
    if len(text) >= _COLLECT_OFFLOAD_MIN_BYTES:
        # Large bodies run their whole scan in a worker thread -- findall on a
        # 10MB sitemapindex holds the loop just like the page path.
        locs, lowered = await asyncio.to_thread(_scan_sitemap_text, text)
    else:
        locs, lowered = _scan_sitemap_text(text)
    if "<sitemapindex" in lowered:
        children = locs[: max(0, walk.max_urls - len(walk.page_urls))]
        await _fanout_sitemap_children(walk, current_url, children, depth)
        return etag, last_modified
    if len(text) >= _COLLECT_OFFLOAD_MIN_BYTES:
        await asyncio.to_thread(_collect_page_entries, text, current_url, walk.page_urls)
    else:
        _collect_page_entries(text, current_url, walk.page_urls)
    return etag, last_modified


# In-flight cold walks, keyed like the cache: parallel callers of one
# cold sitemap share one upstream walk instead of each walking it.
_INFLIGHT_SITEMAP: dict[SitemapCacheKey, asyncio.Task[set]] = {}


def _scan_sitemap_text(text: str) -> tuple[list[str], str]:
    """(locs, lowered) for one sitemap body -- the loop-blocking scan that
    large bodies offload."""
    return [html.unescape(body) for _, body in _iter_loc_matches(text)], text.lower()


def _cache_walk_result(
    cache_key: SitemapCacheKey,
    page_urls: set[tuple[NormalizedUrl, str | None]],
    root_etag: str | None,
    root_lm: str | None,
) -> None:
    """Store one walk's outcome: failure (nothing, no validators) expires short.

    #675: an EMPTY result never replaces a non-empty cached entry -- a failed walk
    must not displace the last good set; only a walk with no prior entry caches failure."""
    if not page_urls and root_etag is None and root_lm is None:
        prior = SITEMAP_CACHE.get_stale(cache_key)
        if prior is not None and prior[0]:
            return
        SITEMAP_CACHE.put(cache_key, (list(page_urls), root_etag, root_lm), ttl=SITEMAP_FAILURE_TTL_SECONDS)
    else:
        SITEMAP_CACHE.put(cache_key, (list(page_urls), root_etag, root_lm))


async def _complete_walk(
    walk: _SitemapWalk,
    sitemap_url: NormalizedUrl,
    cache_key: SitemapCacheKey,
    conditional: dict[str, str] | None,
) -> set[tuple[NormalizedUrl, str | None]]:
    """Run one walk to its budget, report a truncation, and cache what it found."""
    root_etag, root_lm = await _recurse_sitemap(walk, sitemap_url, 0, conditional)
    if walk.truncated:
        # Reported, not silent: the pages found so far are returned, and the log
        # names the budget that stopped the walk.
        logger.warning(
            "sitemap walk truncated: document budget %d spent over %d fetches",
            walk.max_documents,
            walk.documents,
        )
    _cache_walk_result(cache_key, walk.page_urls, root_etag, root_lm)
    return walk.page_urls


async def fetch_sitemap_urls(
    fetcher: HttpFetcher,
    sitemap_url: NormalizedUrl,
    timeout_seconds: float,
    *,
    max_depth: int = SITEMAP_MAX_DEPTH,
    max_urls: int = SITEMAP_MAX_URLS,
    max_documents: int = SITEMAP_MAX_DOCUMENTS,
    conditional: dict[str, str] | None = None,
    host_policy: HostPolicy,
) -> set[tuple[NormalizedUrl, str | None]]:
    """Resolve a sitemap URL into ``(loc, lastmod)`` pairs, following indexes to
    ``max_depth`` and stopping at ``max_urls`` pages or ``max_documents`` nodes --
    an index-only tree collects no pages, so only the node budget bounds it.
    """
    visited: set[NormalizedUrl] = set()
    page_urls: set[tuple[NormalizedUrl, str | None]] = set()
    walk = _SitemapWalk(
        fetcher=fetcher,
        timeout_seconds=timeout_seconds,
        host_policy=host_policy,
        max_depth=max_depth,
        max_urls=max_urls,
        max_documents=max_documents,
        visited=visited,
        page_urls=page_urls,
    )
    cache_key = walk.cache_key(sitemap_url)
    fresh = SITEMAP_CACHE.get(cache_key)
    if fresh is not None:
        return set(fresh[0])
    stale = SITEMAP_CACHE.get_stale(cache_key)
    if conditional is None and stale:
        if stale[1]:
            conditional = {"If-None-Match": stale[1]}
        elif stale[2]:
            conditional = {"If-Modified-Since": stale[2]}
    try:

        async def walk_and_cache() -> set[tuple[NormalizedUrl, str | None]]:
            return await _complete_walk(walk, sitemap_url, cache_key, conditional)

        page_urls = await single_flight(_INFLIGHT_SITEMAP, cache_key, walk_and_cache)
    except Exception:
        # #675: a failed walk never writes the cache and never returns less
        # than the last known-good set (304-reuse survives the failure).
        if stale:
            return set(stale[0])
        raise
    if not page_urls and stale:
        # A completed walk that resolved nothing: same contract -- serve the
        # last good set; only a walk with NO prior entry caches the empty result.
        return set(stale[0])
    return page_urls


def _reset() -> None:
    """Drop cached sitemap documents.

    The cache is process-wide and its TTL is hours, so a test that crawls a sitemap
    once sees the same document for the rest of the session unless it clears this.
    """
    SITEMAP_CACHE.clear()


def _has() -> bool:
    """Whether any sitemap document is cached right now."""
    return bool(SITEMAP_CACHE)


process_state.register(__name__, _reset, _has)
