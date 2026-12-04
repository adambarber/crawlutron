"""Document extraction: fetch a document URL, extract Markdown via crawlutron_extract.

A slot is taken before the fetch and handed to the parse worker, which owns it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor

from crawlutron.transport.extraction_offload import (
    DocumentSlot,
    extract_off_loop,
    reserve_document_slot,
)
from crawlutron.transport.httpx_transport import HttpxTransport
from crawlutron.transport.redirect_walker import RedirectWalker
from crawlutron.transport.timeouts import Timeouts
from crawlutron_extract import Extraction
from safe_url.normalized_url import NormalizedUrl

_logger = logging.getLogger(__name__)

#: Ceiling on document input bytes fed to the package extractor.
_DOC_EXTRACTION_MAX_BYTES = 20 * 1024 * 1024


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
    pdf_bytes: bytes,
    content_type: str | None,
    url: NormalizedUrl | None,
    slot: DocumentSlot,
) -> str:
    """Extract Markdown text from an admitted document body via the package."""
    result = await extract_off_loop(
        pdf_bytes,
        content_type or "application/pdf",
        url=url.raw if url is not None else None,
        slot=slot,
    )
    return _text_or_refusal(result)


def _text_or_refusal(result: Extraction) -> str:
    """The extraction's text, or the named reason it was refused, never a silent empty."""
    text = result.markdown or result.text or ""
    if not text and result.flags:
        _logger.warning("document extraction produced no text: %s", ", ".join(result.flags))
    return text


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

    The slot is taken before the fetch, so a waiter pins no body bytes; the slot also
    carries the deadline, so the parse inherits what admission and the fetch left.
    """

    slot = await reserve_document_slot(timeout_seconds)
    if slot is None:
        return ""
    handed_off = False
    try:
        pdf_bytes = await _afetch_document_bytes(url, timeout_seconds=timeout_seconds)
        if not pdf_bytes:
            return ""
        content_type = "application/pdf" if pdf_bytes.startswith(b"%PDF") else ""
        handed_off = True
        return await _extract_document_body(pdf_bytes, content_type, url, slot)
    except Exception:  # fetch or extract failure yields empty text
        return ""
    finally:
        if not handed_off:
            slot.release()
