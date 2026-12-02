"""Document extraction: fetch a document URL, extract Markdown via crawlutron_extract.

Admission is taken before the fetch, so a queued extraction pins no body bytes; a
refused or failed extraction degrades to empty text.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncGenerator, Mapping
from concurrent.futures import ThreadPoolExecutor

from crawlutron.runtime.resource_budget import document_extraction_concurrency
from crawlutron.transport.httpx_transport import HttpxTransport
from crawlutron.transport.redirect_walker import RedirectWalker
from crawlutron.transport.timeouts import Timeouts
from crawlutron_extract import extract as _package_extract
from safe_url.normalized_url import NormalizedUrl

#: How many document extractions may hold a body at once (CPU-derived).
_DOC_EXTRACTION_CONCURRENCY = document_extraction_concurrency()

#: One admission slot per concurrent extraction, held from fetch to text; a
#: ``threading`` semaphore because each extraction runs on its own loop.
_DOC_EXTRACTION_ADMISSION = threading.BoundedSemaphore(_DOC_EXTRACTION_CONCURRENCY)

#: Admission waits park on these threads, never on a parse thread: a parked
#: submission holds no body bytes and cannot starve the extraction it waits for.
_DOC_EXTRACTION_WAITERS = ThreadPoolExecutor(
    max_workers=_DOC_EXTRACTION_CONCURRENCY, thread_name_prefix="document-admission"
)

#: Ceiling on document input bytes fed to the package extractor.
_DOC_EXTRACTION_MAX_BYTES = 20 * 1024 * 1024


@contextlib.asynccontextmanager
async def _admitted_document_slot() -> AsyncGenerator[None, None]:
    """Hold one document slot, waiting off the loop, and release it on every exit."""
    await asyncio.get_running_loop().run_in_executor(
        _DOC_EXTRACTION_WAITERS, _DOC_EXTRACTION_ADMISSION.acquire
    )
    try:
        yield
    finally:
        _DOC_EXTRACTION_ADMISSION.release()


async def _afetch_document_bytes(
    url: NormalizedUrl,
    *,
    timeout_seconds: float | None = None,
) -> bytes:
    """Fetch document bytes over the single redirect walk: every hop re-pinned,
    body capped per hop. The budget is the caller's request budget; none falls
    to the posture. Extraction plants no hop cookies."""
    from crawlutron.transport import pooled_clients

    await pooled_clients.drain_pending_client_closes()
    budget = Timeouts.for_request(timeout_seconds) if timeout_seconds is not None else Timeouts.defaults()

    async def _noop_store_cookies(hop_url: NormalizedUrl, response_headers: Mapping[str, str]) -> None:
        """Document extraction is read-only: no hop cookies are planted."""
        return None

    result = await RedirectWalker(HttpxTransport(), store_cookies=_noop_store_cookies).walk(
        url, {}, budget.read, max_bytes=_DOC_EXTRACTION_MAX_BYTES
    )
    if result is None:
        # The walker always returns a terminal result or raises.
        raise AssertionError("the redirect walker returned no terminal result")
    return result.body


async def _extract_document_body(
    pdf_bytes: bytes, content_type: str | None, url: NormalizedUrl | None
) -> str:
    """Extract Markdown text from an admitted document body via the package."""
    result = await asyncio.to_thread(
        _package_extract,
        pdf_bytes,
        content_type or "application/pdf",
        url=url.raw if url is not None else None,
    )
    return result.markdown or result.text or ""


def default_document_text_extractor(url: NormalizedUrl, timeout_seconds: float | None = None) -> str:
    """Fetch a document URL and extract Markdown via the package.

    Runs off the loop via asyncio.to_thread under a concurrency cap; degrades to
    empty text on failure. Sync signature for the browser strategy.
    """

    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="document-extract") as pool:
            text = pool.submit(asyncio.run, extract_document_text(url, timeout_seconds)).result()
    except Exception:  # fetch or extract failure yields empty text
        return ""
    return text or ""


async def extract_document_text(url: NormalizedUrl, timeout_seconds: float | None = None) -> str:
    """One document's text, fetched and extracted inside a single admission slot.

    The slot is held from before the fetch, so a waiting extraction has pinned no
    body bytes; a failure of either half degrades to empty text.
    """

    try:
        async with _admitted_document_slot():
            pdf_bytes = await _afetch_document_bytes(url, timeout_seconds=timeout_seconds)
            if not pdf_bytes:
                return ""
            content_type = "application/pdf" if pdf_bytes.startswith(b"%PDF") else ""
            return await _extract_document_body(pdf_bytes, content_type, url)
    except Exception:  # fetch or extract failure yields empty text
        return ""
