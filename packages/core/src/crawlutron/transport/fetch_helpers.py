"""Shared HTTP fetch helpers for robots.txt and sitemap parsing.

Centralizes the common pattern of fetching, decompressing, and decoding
robots.txt/sitemap.xml responses used in engine.py.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import html
import inspect
import logging
from bisect import bisect_right as _bisect_right
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import NamedTuple, cast

from crawlutron.models.http_fetch_result import HttpFetchResult as HttpFetchResult
from crawlutron.models.http_fetcher import HttpFetcher as HttpFetcher
from crawlutron.runtime import process_state
from crawlutron.safety.bounded_ttl import BoundedTTLCache
from crawlutron.safety.safe_regex import compile_bounded, match_bounded
from crawlutron.transport.body_decode import decode_body_off_loop
from crawlutron.transport.decompression import decompress_body_off_loop as _decompress_body_off_loop
from crawlutron.vocabulary.limits import (
    DISCOVERY_BODY_MAX_BYTES,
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

# Request headers as the discovery fetch takes them: a mapping it only
# reads, or None for "send none" -- one declaration, owned by the core.
type _RequestHeaders = Mapping[str, str] | None

logger = logging.getLogger(__name__)


# Discovery bodies (robots.txt / sitemap.xml) are attacker-influenced; cap their
# decompressed size so a hostile origin cannot OOM the service via a gzip bomb.


class Discovery(NamedTuple):
    """One discovery response (robots.txt / sitemap.xml): the owner of what a
    response *means*. ``headers is None`` is the transport-failure marker, and
    every accessor is total over it, so a consumer never reaches a ``.get`` on a missing header map.
    """

    text: str | None
    status: int | None
    headers: dict[str, str] | None

    def validators(self) -> tuple[str | None, str | None] | None:
        """``(etag, last_modified)`` when this response can revalidate a cache; ``None``
        when it cannot (a transport failure carries no headers, a non-200/304
        revalidates nothing) -- one decision, because as two predicates a caller could read through a gap.
        """
        if self.headers is None or self.status not in (200, 304):
            return None
        return self.headers.get("etag"), self.headers.get("last-modified")

    def not_modified(self) -> bool:
        """True only when the origin confirmed the cached body is unchanged."""
        return self.status == 304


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


async def _call_fetcher(
    fetcher: HttpFetcher,
    url: NormalizedUrl,
    headers: _RequestHeaders,
    timeout_seconds: float,
) -> HttpFetchResult:
    """Invoke the fetcher, tolerating the sync fetcher doubles the suite passes.
    The production protocol is async (a coroutine return); a sync double returns
    the result directly, and the one ``Any`` admits the seam's tolerance here.
    """
    # ``_RequestHeaders`` promises a mapping the fetch only reads; the
    # protocol promises a dict. The copy is the whole bridge between the two.
    sent = {} if headers is None else dict(headers)
    resp = fetcher(url, sent, timeout_seconds)
    if inspect.iscoroutine(resp):
        # Callers own the deadline: the sitemap walk and the robots fetch each
        # wrap this in one wait_for, so a second layer here would double the budget.
        resp = await resp
    return cast(HttpFetchResult, resp)


async def fetch_decode_discovery(
    fetcher: HttpFetcher,
    url: NormalizedUrl,
    headers: _RequestHeaders,
    timeout_seconds: float,
) -> Discovery:
    """Fetch, decompress and decode a discovery body (robots.txt / sitemap.xml):
    the single place the policy lives -- capped decompress against a gzip bomb.
    headers is None means "send none"; all fields are None on transport failure.
    """
    from crawlutron.transport.decompression import DecompressionTooLargeError

    with contextlib.suppress(Exception):
        resp = await _call_fetcher(fetcher, url, headers or {}, timeout_seconds)
        status = resp.status_code
        resp_headers = {key.lower(): value for key, value in resp.headers.items()}
        if status == 200:
            try:
                body = await _decompress_body_off_loop(
                    resp.body,
                    resp_headers.get("content-encoding", ""),
                    max_output_bytes=DISCOVERY_BODY_MAX_BYTES,
                )
            except DecompressionTooLargeError:
                return Discovery(None, status, resp_headers)
            return Discovery(
                await decode_body_off_loop(body, resp_headers.get("content-type")), status, resp_headers
            )
        return Discovery(None, status, resp_headers)
    return Discovery(None, None, None)


async def fetch_and_decode(
    fetcher: HttpFetcher,
    url: NormalizedUrl,
    headers: _RequestHeaders,
    timeout_seconds: float,
) -> tuple[str | None, int | None]:
    """Fetch a URL, returning ``(decoded body, HTTP status)``; the body is present
    only on 200, so the status lets callers tell a 404 from a 5xx (robots fails
    closed differently), and ``(None, None)`` is a transport-level failure.
    """
    resp = await fetch_decode_discovery(fetcher, url, headers, timeout_seconds)
    return resp.text, resp.status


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


async def fetch_text(
    fetcher: HttpFetcher,
    url: NormalizedUrl,
    cond_headers: Mapping[str, str] | None,
    timeout_seconds: float,
) -> tuple[str | None, str | None, str | None, bool]:
    """Fetch + decode a sitemap body: ``(text, etag, last_modified, not_modified)``.
    The sitemap layer's only addition is conditional semantics: a 304 means the
    body is unchanged, so callers reuse the previous set; validators stay addressable.
    """
    resp = await fetch_decode_discovery(fetcher, url, cond_headers, timeout_seconds)
    validators = resp.validators()
    if validators is None:
        return None, None, None, False
    etag, last_modified = validators
    if resp.not_modified():
        return None, etag, last_modified, True
    return resp.text, etag, last_modified, False


# Sitemap cache: one locked, bounded, TTL'd store (crawlutron.safety.bounded_ttl).
# The lock lives inside the chokepoint, so no call site can forget it.
SITEMAP_CACHE: BoundedTTLCache[tuple[str, HostPolicy], tuple[list, str | None, str | None]] = BoundedTTLCache(
    max_entries=SITEMAP_CACHE_MAX_ENTRIES, ttl=SITEMAP_CACHE_TTL_SECONDS
)


_LOC_PATTERN = compile_bounded(r"(?i)<loc>\s*([^<\s]+)\s*</loc>")
_LASTMOD_PATTERN = compile_bounded(r"(?i)<lastmod>([^<]+)</lastmod>")

# Body size past which the lastmod association runs in a worker thread.
_COLLECT_OFFLOAD_MIN_BYTES = 262_144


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
    loc_items = [
        (m.start(), html.unescape(m.group(1))) for m in match_bounded(_LOC_PATTERN, text, op="finditer")
    ]
    lastmod_items = [
        (m.start(), m.group(1).strip()) for m in match_bounded(_LASTMOD_PATTERN, text, op="finditer")
    ]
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
    text, etag, last_modified, not_modified = await asyncio.wait_for(
        fetch_text(walk.fetcher, current_url, cond_headers, walk.timeout_seconds),
        timeout=walk.timeout_seconds,
    )
    if not_modified:
        # 304: reuse the previously resolved URLs. get_stale, not get: the
        # entry must be PRESENT, not fresh -- the origin confirmed the set.
        prev = SITEMAP_CACHE.get_stale((current_url.raw, walk.host_policy))
        if prev:
            walk.page_urls.update(prev[0])
        return etag, last_modified
    if text is None:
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
_INFLIGHT_SITEMAP: dict[tuple[str, HostPolicy], asyncio.Task[set]] = {}


def _scan_sitemap_text(text: str) -> tuple[list[str], str]:
    """(locs, lowered) for one sitemap body -- the loop-blocking scan that
    large bodies offload."""
    return [html.unescape(loc) for loc in match_bounded(_LOC_PATTERN, text, op="findall")], text.lower()


def _cache_walk_result(
    cache_key: tuple[str, HostPolicy],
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
    cache_key: tuple[str, HostPolicy],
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
    cache_key = (sitemap_url.raw, host_policy)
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
