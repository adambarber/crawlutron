"""curl_cffi transport: one proxied hop per fetch() call.

reads time.monotonic() for fetch timing

wall-consumer
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Protocol, cast

from curl_cffi.requests.exceptions import RequestException
from curl_cffi.requests.models import STREAM_END

from crawlutron.runtime import process_state
from crawlutron.runtime.resource_lifecycle import DeferredClose, record_declined_close
from crawlutron.safety.bounded_io import BodyTooLarge, read_capped_async
from crawlutron.transport import http_client_pool, pinned_transport, pooled_clients
from crawlutron.transport.timeouts import Timeouts, stream_read_wait_seconds
from crawlutron.transport.transport import (
    Closeable,
    FetchRequest,
    FetchResult,
    http_413,
    redirect_from_headers,
    terminal_from_response,
)


class _CffiResponse(Protocol):
    """curl_cffi response shape used by this transport: headers, status, close."""

    headers: Mapping
    queue: asyncio.Queue[object]
    status_code: int

    async def aclose(self) -> None: ...


async def _cffi_chunks(
    response: _CffiResponse, timeout_seconds: float, started: float
) -> AsyncIterator[bytes]:
    """Yield curl_cffi queue chunks as bytes, ending at STREAM_END.

    A queued RequestException is raised; a stall raises TimeoutError so the
    caller's finally releases the handle without awaiting the producer.
    """
    deadline = started + timeout_seconds
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError("cffi chunk stream exceeded its overall deadline")
        # The total bound is the caller's remaining deadline (httpx's shape); the inner
        # wait is headroom the join guard derives from, never the live limit.
        async with asyncio.timeout(deadline - time.monotonic()):
            chunk = await asyncio.wait_for(
                response.queue.get(),
                timeout=stream_read_wait_seconds(timeout_seconds),
            )
        if isinstance(chunk, RequestException):
            raise chunk
        if chunk is STREAM_END:
            return
        yield cast(bytes, chunk)


#: One abandoned stream close gets this long before it is cancelled and recorded.
STREAM_CLOSE_TIMEOUT_SECONDS = 10.0


def _record_stream_close(reason: str, response: Closeable) -> None:
    record_declined_close(reason, type(response).__name__)


async def _bounded_stream_close(response: Closeable) -> None:
    """Close one abandoned stream under a hard budget, recording either failure."""
    try:
        async with asyncio.timeout(STREAM_CLOSE_TIMEOUT_SECONDS):
            await response.aclose()
    except TimeoutError:
        _record_stream_close("stream_close_timeout", response)
    except Exception:
        _record_stream_close("stream_close_failed", response)


def _record_evicted_close(response: Closeable) -> None:
    _record_stream_close("stream_close_evicted", response)


def _record_abandoned_close(response: Closeable) -> None:
    _record_stream_close("stream_close_abandoned", response)


_STREAM_CLOSES: DeferredClose[Closeable] = DeferredClose(
    aclose=_bounded_stream_close,
    max_pending=pooled_clients.PENDING_CLIENT_CLOSE_MAX,
    on_evict=_record_evicted_close,
    on_abandon=_record_abandoned_close,
)


def _reset() -> None:
    """Cancel and settle retained stream closes between process-state resets."""
    _STREAM_CLOSES.cancel_and_settle()


def _has() -> bool:
    """Whether any released stream close task is still retained."""
    return _STREAM_CLOSES.pending_count > 0


process_state.register(__name__, _reset, _has)


def release_stream_noblock(response: Closeable) -> None:
    """Schedule a best-effort stream close without awaiting it -- the caller is
    abandoning a live or wedged producer, and awaiting ``aclose`` would join that
    task and hang. The bounded owner cancels a wedged close and records why."""
    if getattr(response, "aclose", None) is None:  # queue-contract fakes carry no close handle
        return
    _STREAM_CLOSES.schedule(response, skip_if_closed=False)


class CffiTransport:
    """curl_cffi backend: one proxied hop per ``fetch()`` call.

    Raises on transport failure so the caller can fall back to plain httpx;
    TLS-handshake failures always propagate (impersonation never completed).
    """

    def __init__(self, *, release_stream_noblock: Callable[[Closeable], None] | None = None) -> None:
        self._release_stream_noblock = release_stream_noblock

    async def fetch(self, request: FetchRequest, *, max_bytes: int) -> FetchResult:
        """Send one proxied curl_cffi hop and return its result.

        Raises ``BodyTooLarge`` (the walker maps it to http_413); on transport
        failure raises so the caller can fall back to httpx.
        """
        started = time.monotonic()
        response = await self._dial(request)
        return await self._handle_response(response, request, started, max_bytes)

    async def _dial(self, request: FetchRequest) -> _CffiResponse:
        """Dial one hop through the shared proxied session; return the response."""
        await pooled_clients.drain_pending_client_closes()
        client = http_client_pool.get_cffi_session()
        # The proxy owns pinning and dialing; the wire keeps the logical URL so
        # SNI and certificate verification attest to the caller's hostname.
        response = await client.get(
            request.url.raw,
            headers=request.headers,
            allow_redirects=False,
            stream=True,
            timeout=Timeouts.for_request(request.timeout_seconds).read,
        )
        # Only a plain-HTTP answer can carry the proxy's dial marker; an HTTPS
        # refusal is a CONNECT error before any origin response exists.
        if request.is_proxy_dial_failure(response.headers):
            await response.aclose()
            raise RequestException("egress proxy could not reach the pinned target")
        # curl_cffi 0.17.0 types ``queue`` as a sync queue.Queue (models.py:130) yet
        # awaits it on its async path (models.py:405); the runtime object satisfies this.
        return cast(_CffiResponse, response)

    async def _handle_response(
        self,
        response: _CffiResponse,
        request: FetchRequest,
        started: float,
        max_bytes: int,
    ) -> FetchResult:
        """Content-length gate, redirect, or terminal body read for one cffi hop."""
        stream_release = self._release_stream_noblock or release_stream_noblock
        try:
            content_length = response.headers.get("content-length")
            if pinned_transport.declared_length_exceeds(content_length, max_bytes):
                await response.aclose()
                return http_413(request.url, request.url, started)

            status_code, location = response.status_code, response.headers.get("location")
            if 300 <= status_code < 400 and location is not None:
                # Redirect: do not read the body; the walker advances the hop.
                await response.aclose()
                return redirect_from_headers(request, status_code, started, response.headers)

            # Terminal: cap the body via read_capped_async (one cap, both transports).
            try:
                raw = await read_capped_async(
                    _cffi_chunks(response, request.timeout_seconds, started), max_bytes
                )
            except BodyTooLarge:
                stream_release(response)
                raise
            except (RequestException, asyncio.CancelledError, TimeoutError):
                stream_release(response)
                raise

            return await terminal_from_response(
                response, request, started, max_bytes, response.headers, raw, status_code
            )
        except (BodyTooLarge, RequestException, asyncio.CancelledError, TimeoutError):
            raise
        except Exception:
            # Best-effort release on any unexpected error.
            stream_release(response)
            with contextlib.suppress(Exception):
                await response.aclose()
            raise
