"""One discovery fetch (robots.txt / sitemap.xml): fetch, decompress, decode.

The sitemap walk in fetch_helpers depends on this module, never the reverse.
"""

from __future__ import annotations

import contextlib
import inspect
import logging
from collections.abc import Mapping
from typing import NamedTuple, cast

from crawlutron.models.http_fetch_result import HttpFetchResult as HttpFetchResult
from crawlutron.models.http_fetcher import HttpFetcher as HttpFetcher
from crawlutron.transport.body_decode import decode_body_off_loop
from crawlutron.transport.decompression import (
    decompress_body_off_loop as _decompress_body_off_loop,
)
from crawlutron.transport.decompression import (
    undecodable_codings,
)
from crawlutron.vocabulary.limits import DISCOVERY_BODY_MAX_BYTES
from safe_url.normalized_url import NormalizedUrl

logger = logging.getLogger(__name__)

# Request headers as the discovery fetch takes them: a mapping it only
# reads, or None for "send none" -- one declaration, owned by the core.
type _RequestHeaders = Mapping[str, str] | None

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
            content_encoding = resp_headers.get("content-encoding", "")
            if undecodable_codings(content_encoding):
                # A coding this service cannot decode has no text to offer: refuse
                # the body, keep its header, never read compressed bytes as text.
                logger.warning("discovery body refused: undecodable content-encoding %s", content_encoding)
                return Discovery(None, status, resp_headers)
            try:
                body = await _decompress_body_off_loop(
                    resp.body,
                    content_encoding,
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
