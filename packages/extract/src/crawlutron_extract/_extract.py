"""The extract() entry point: bounded, deterministic, never-raise.

Slice 3: HTML single-pass extraction with quality ladder.
Slice 4: CSV/JSON/XML text format extraction.
"""

from __future__ import annotations

from dataclasses import replace
from typing import NamedTuple

from crawlutron_extract.charset import decode_content
from crawlutron_extract.formats import (
    blank_extraction,
    empty_extraction,
    html_extraction,
    office_extraction,
    pdf_extraction,
    plain_text_quality,
    text_extraction,
)
from crawlutron_extract.limits import ExtractLimits, apply_caps
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.selection import SELECTION_IGNORED_FLAG, Selectors, extract_selected
from safe_url.safe_regex import RegexTimeout

__all__ = ["DEFAULT_LIMITS", "extract", "is_html_content_type"]

DEFAULT_LIMITS = ExtractLimits()

#: Legacy binary container types refused with a flag (skip the charset ladder).
_CONTAINER_TYPES = ("application/msword",)

#: Content types handled by the shared text-format extractor.
_TEXT_TYPES = frozenset(
    {
        "text/csv",
        "application/csv",
        "application/json",
        "application/jsonl",
        "text/json",
        "application/xml",
        "text/xml",
    }
)
#: Prefixes for parameterised text types (e.g. ``text/csv; charset=...``).
_TEXT_TYPE_STARTS = frozenset(
    {"text/csv;", "application/json;", "application/jsonl;", "application/xml;", "text/xml;"}
)


def _metadata(content_type: str | None, url: str | None) -> dict[str, str]:
    """Build the extraction metadata dict from content type and URL."""
    metadata: dict[str, str] = {}
    if content_type:
        metadata["content_type"] = content_type
    if url is not None:
        metadata["url"] = url
    return metadata


def _is_office(ctype: str) -> bool:
    """True when ``ctype`` is an office container (DOCX/PPTX/XLSX/EPUB)."""
    return (
        ctype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        or ctype == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        or ctype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        or ctype == "application/epub+zip"
    )


def is_html_content_type(content_type: str | None) -> bool:
    """Whether a content type is the extractor's HTML markup type."""
    ctype = (content_type or "").lower()
    return ctype == "text/html" or ctype.startswith("text/html;")


def _is_refused_type(ctype: str) -> bool:
    """True when ``ctype`` is not one of the supported text/HTML/XML/JSON/CSV types."""
    return not (
        is_html_content_type(ctype)
        or ctype == "text/csv"
        or ctype.startswith("text/csv;")
        or ctype == "application/csv"
        or ctype == "application/json"
        or ctype.startswith("application/json;")
        or ctype == "application/jsonl"
        or ctype.startswith("application/jsonl;")
        or ctype == "text/json"
        or ctype == "application/xml"
        or ctype.startswith("application/xml;")
        or ctype == "text/xml"
        or ctype.startswith("text/xml;")
        or ctype.startswith("text/")
    )


class _Body(NamedTuple):
    """One fetched body plus the parse context every format builder shares."""

    content: bytes
    content_type: str
    url: str | None
    limits: ExtractLimits
    metadata: dict[str, str]
    flags: list[str]


def _extract_body(body: _Body, selectors: Selectors) -> Extraction:
    """Route to the selected body when the caller narrowed, else the dispatched one."""
    if selectors.active:
        return _selected_body(body, selectors)
    return _dispatched_body(body)


def _selected_body(body: _Body, selectors: Selectors) -> Extraction:
    """The extraction scoped to the caller's selection; a non-markup body is named."""
    if "text/html" not in body.content_type.lower():
        unscoped = _dispatched_body(body)
        return replace(unscoped, flags=[*unscoped.flags, SELECTION_IGNORED_FLAG])
    text, charset, decode_flags = decode_content(body.content, body.content_type)
    if charset:
        body.metadata["charset"] = charset
    selected = extract_selected(text, selectors, limits=body.limits, metadata=body.metadata)
    lossy = "charset_lossy" in decode_flags
    # A refusal is a verdict, not a weak success: the lossy downgrade only applies
    # to content the selection actually produced.
    quality = Quality.LOW if lossy and selected.quality is not Quality.FAILED else selected.quality
    return blank_extraction(
        quality=quality,
        text=selected.text,
        markdown=selected.markdown,
        charset=charset,
        truncated=selected.truncated,
        flags=[*decode_flags, *selected.flags],
        metadata=selected.metadata,
    )


def _dispatched_body(body: _Body) -> Extraction:
    """Dispatch a decoded-or-binary body to the right extractor; build the Extraction."""
    content, content_type = body.content, body.content_type
    metadata, flags, limits = body.metadata, body.flags, body.limits
    ctype = content_type.lower()
    if ctype == "application/pdf":
        return pdf_extraction(content, limits, metadata, flags)
    if _is_office(ctype):
        return office_extraction(content, content_type, limits, metadata, flags)
    if ctype in _CONTAINER_TYPES:
        return empty_extraction(
            quality=Quality.LOW,
            flag=f"{ctype.split('/')[-1]}_unsupported",
            flags=flags,
            metadata=metadata,
            charset=None,
        )
    if _is_refused_type(ctype):
        return empty_extraction(
            quality=Quality.FAILED,
            flag="format_refused",
            flags=flags,
            metadata=metadata,
            charset=None,
        )
    text, charset, flags = decode_content(content, content_type)
    if charset:
        metadata["charset"] = charset
    return _extract_decoded(text, charset, flags, metadata, content_type, body.url, limits)


def _extract_decoded(
    text: str,
    charset: str | None,
    flags: list[str],
    metadata: dict[str, str],
    content_type: str,
    url: str | None,
    limits: ExtractLimits,
) -> Extraction:
    """Build the Extraction from decoded text by content type."""
    ctype_l = content_type.lower()
    if ctype_l in _TEXT_TYPES or any(ctype_l.startswith(t) for t in _TEXT_TYPE_STARTS):
        return text_extraction(text, limits, content_type, flags, metadata)
    if is_html_content_type(ctype_l):
        (
            text,
            markdown,
            links,
            frames,
            forms,
            tables,
            truncated,
            quality,
            links_refused,
        ) = html_extraction(text, flags, metadata, url, limits)
        return blank_extraction(
            markdown=markdown,
            quality=quality,
            text=text,
            links=links,
            frames=frames,
            forms=forms,
            tables=tables,
            truncated=truncated,
            links_refused=links_refused,
            charset=charset,
            flags=flags,
            metadata=metadata,
        )
    # Plain text: no format extractor ran. Empty -> FAILED, else LOW.
    text, truncated = apply_caps(text, limits, flags)
    return blank_extraction(
        quality=plain_text_quality(text),
        text=text,
        markdown="",
        truncated=truncated,
        charset=charset,
        flags=flags,
        metadata=metadata,
    )


def extract(
    content: bytes,
    content_type: str,
    *,
    url: str | None = None,
    limits: ExtractLimits = DEFAULT_LIMITS,
    selectors: Selectors | None = None,
) -> Extraction:
    """Extract bounded, deterministic output; oversized input is refused.

    ``selectors`` narrows to the matched markup; a selection that cannot be
    honoured or a damaged member of any decoded codec is a named result, never a raise.
    """
    if len(content) > limits.max_input_bytes:
        return Extraction(quality=Quality.FAILED, flags=["input_refused"])
    metadata = _metadata(content_type, url)
    flags: list[str] = []
    selection = selectors if selectors is not None else Selectors()
    body = _Body(content, content_type, url, limits, metadata, flags)
    try:
        return _extract_body(body, selection)
    except RegexTimeout:
        # A bound that is hit is a reported refusal, never a raised exception.
        return Extraction(quality=Quality.FAILED, flags=[*flags, "regex_capped"])
