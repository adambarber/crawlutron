"""Document extraction: fetch a document URL, extract Markdown via crawlutron_extract.

A slot is taken before the fetch and handed to the parse worker, which owns it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from crawlutron.config.settings import CrawlerSettings

_logger = logging.getLogger(__name__)

#: Ceiling on document input bytes fed to the package extractor.
_DOC_EXTRACTION_MAX_BYTES = 20 * 1024 * 1024


async def _afetch_document_bytes(
    url: NormalizedUrl,
    *,
    timeout_seconds: float | None = None,
) -> bytes:
    """Fetch document bytes over the single redirect walk: every hop re-pinned,
    body capped per hop. The budget is the resolved document deadline; none falls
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


def document_budget(
    timeout_seconds: float | None, settings: CrawlerSettings | None
) -> tuple[float | None, float | None]:
    """The deadline and admission ceiling one document extraction runs under.

    An explicit ``timeout_seconds`` is the deadline; held settings supply it
    otherwise and always the ceiling. No settings defers both to the settings home.
    """
    if settings is None:
        return timeout_seconds, None
    deadline = timeout_seconds if timeout_seconds is not None else settings.extraction_doc_timeout
    return deadline, settings.extraction_doc_acquire_timeout


async def extract_document_text(
    url: NormalizedUrl,
    timeout_seconds: float | None = None,
    *,
    settings: CrawlerSettings | None = None,
) -> str:
    """One document's text, fetched and extracted inside a single admission slot.

    The slot is taken before the fetch, so a waiter pins no body bytes; the slot also
    carries the deadline, so the parse inherits what admission and the fetch left.
    """

    deadline, ceiling = document_budget(timeout_seconds, settings)
    slot = await reserve_document_slot(deadline, ceiling)
    if slot is None:
        return ""
    handed_off = False
    try:
        # The resolved deadline, not the raw request budget: an absent one would
        # let the configured document deadline bound the slot and parse but not the fetch.
        pdf_bytes = await _afetch_document_bytes(url, timeout_seconds=deadline)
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
