"""Transport protocol and result types for the unified fetch walk.

reads time.monotonic() for hop timing

wall-consumer
"""

from __future__ import annotations

import functools
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from crawlutron.models.http_fetch_result import HttpFetchResult
from crawlutron.transport.decompression import (
    DecompressionTooLargeError,
    undecodable_codings,
)
from crawlutron.transport.decompression import (
    decompress_body_off_loop as _decompress_body_off_loop,
)
from safe_url.normalized_url import NormalizedUrl

#: The result of one transport hop -- read by the walk layer as
#: url/final_url/status_code/headers/body/elapsed_ms.
FetchResult = HttpFetchResult


class Closeable(Protocol):
    """Minimal interface: anything with an async ``aclose()``. Both httpx and
    curl_cffi responses satisfy this, so transports can share ``terminal_fetch_result``
    without importing either client's concrete response type at runtime."""

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True)
class FetchRequest:
    """One logical hop: the admitted URL, headers and timeout.

    The proxy owns fresh DNS and the only dial; the app never carries a connect URL.
    """

    headers: dict[str, str]
    url: NormalizedUrl
    timeout_seconds: float

    @property
    def tls_hostname(self) -> str | None:
        """The logical hostname TLS must attest, never a resolved IP."""
        return self.url.tls_hostname

    def is_proxy_dial_failure(self, headers: Mapping[str, str]) -> bool:
        """Only plain-HTTP answers carry a proxy dial marker; HTTPS tunnels carry origin bytes."""
        return self.url.scheme == "http" and headers.get("x-crawlutron-egress-refusal") == "dial-failed"


class Transport(Protocol):
    """One pinned hop: send the request, cap the body, return a FetchResult.
    Implementations read the body with ``read_capped_async`` so capping lives in
    one place across both backends; on cap breach they raise ``BodyTooLarge``.
    """

    async def fetch(self, request: FetchRequest, *, max_bytes: int) -> FetchResult: ...


def _http_error_result(
    url: NormalizedUrl,
    final_url: NormalizedUrl,
    started: float,
    status_code: int,
) -> HttpFetchResult:
    """Shared error result builder for 4xx/5xx with empty body."""
    return HttpFetchResult(
        url=url,
        final_url=final_url,
        status_code=status_code,
        headers={"content-type": "application/octet-stream"},
        body=b"",
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )


def http_413(url: NormalizedUrl, final_url: NormalizedUrl, started: float) -> HttpFetchResult:
    """Standard 413 (payload too large) result.

    Takes the logical ``final_url``, never a response-derived IP literal, which
    would leak topology."""
    return _http_error_result(url, final_url, started, 413)


def http_408_deadline(url: NormalizedUrl, final_url: NormalizedUrl, started: float) -> HttpFetchResult:
    """Walk deadline exhausted (408 Request Timeout).

    Uses the same shape as http_413 but with 408 status. The walk-wide
    monotonic deadline was exceeded before any hop could complete."""
    return _http_error_result(url, final_url, started, 408)


def _lowercased(headers: Mapping[str, str]) -> dict[str, str]:
    """Lowercase every header key; values pass through unchanged."""
    return {key.lower(): value for key, value in headers.items()}


def redirect_fetch_result(
    request: FetchRequest,
    status_code: int,
    started: float,
    headers: dict[str, str],
    raw_headers: Mapping[str, str] | None,
) -> FetchResult:
    """FetchResult for a redirect response: no body, headers passed through."""
    return FetchResult(
        url=request.url,
        final_url=request.url,
        status_code=status_code,
        headers=headers,
        body=b"",
        elapsed_ms=int((time.monotonic() - started) * 1000),
        _raw_headers=raw_headers,
    )


def redirect_from_headers(
    request: FetchRequest,
    status_code: int,
    started: float,
    headers: Mapping[str, str],
) -> FetchResult:
    """Build a redirect ``FetchResult`` from a transport's raw headers multidict.

    Lowers the keys for the result dict while preserving the original multidict
    for cookie capture via ``get_list``.
    """
    return redirect_fetch_result(
        request,
        status_code,
        started,
        _lowercased(headers),
        headers,
    )


async def finish_fetch(
    *,
    url: NormalizedUrl,
    final_url: NormalizedUrl,
    headers: dict[str, str],
    started: float,
    raw_headers: Mapping[str, str] | None,
    raw: bytes | bytearray,
    status_code: int,
    max_bytes: int,
) -> HttpFetchResult:
    """Decompress and build the terminal result -- shared tail used by both
    transports so decompression and header casing cannot diverge. Cookie
    persistence is the walker's job (store_hop_cookies), not this tail's."""
    too_large = functools.partial(http_413, url, final_url, started)
    content_encoding = headers.get("content-encoding", "")
    try:
        body = await _decompress_body_off_loop(raw, content_encoding, max_output_bytes=max_bytes)
    except DecompressionTooLargeError:
        return too_large()
    result_headers = {key: value for key, value in headers.items()}
    # The header is consumed only when every coding was decoded (or was a
    # no-op); a coding that passed through stays named so extraction refuses it.
    if not undecodable_codings(content_encoding):
        result_headers.pop("content-encoding", None)
    return HttpFetchResult(
        url=url,
        final_url=final_url,
        status_code=status_code,
        headers=result_headers,
        body=body,
        elapsed_ms=int((time.monotonic() - started) * 1000),
        _raw_headers=raw_headers,
    )


async def terminal_fetch_result(
    response: Closeable,
    request: FetchRequest,
    started: float,
    max_bytes: int,
    headers: dict[str, str],
    raw_headers: Mapping[str, str] | None,
    raw: bytes | bytearray,
    status_code: int,
) -> FetchResult:
    """Terminal hop result: release the response and run finish_fetch."""
    await response.aclose()
    return await finish_fetch(
        url=request.url,
        final_url=request.url,
        headers=headers,
        started=started,
        raw_headers=raw_headers,
        raw=raw,
        status_code=status_code,
        max_bytes=max_bytes,
    )


async def terminal_from_response(
    response: Closeable,
    request: FetchRequest,
    started: float,
    max_bytes: int,
    headers: Mapping[str, str],
    raw: bytes | bytearray,
    status_code: int,
) -> FetchResult:
    """Terminal hop result from a transport's raw headers multidict.

    Lowers the keys for the result dict while preserving the original multidict
    for cookie capture via ``get_list``.
    """
    return await terminal_fetch_result(
        response,
        request,
        started,
        max_bytes,
        _lowercased(headers),
        headers,
        raw,
        status_code,
    )
