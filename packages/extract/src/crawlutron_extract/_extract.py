"""The extract() entry point: bounded, deterministic, never-raise.

Slice 3: HTML single-pass extraction with quality ladder.
Slice 4: CSV/JSON/XML text format extraction.
"""

from __future__ import annotations

from typing import cast

from crawlutron_extract.charset import decode_content
from crawlutron_extract.html_pass import extract_html
from crawlutron_extract.limits import RICH_TEXT_FLOOR, ExtractLimits, apply_caps
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.office import extract_office
from crawlutron_extract.pdf_pass import extract_pdf
from crawlutron_extract.text_format import extract_text_format
from safe_url import HostPolicy, NormalizedUrl
from safe_url.safe_regex import RegexTimeout

__all__ = ["DEFAULT_LIMITS", "extract"]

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


def _is_refused_type(ctype: str) -> bool:
    """True when ``ctype`` is not one of the supported text/HTML/XML/JSON/CSV types."""
    return not (
        ctype == "text/html"
        or ctype.startswith("text/html;")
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


def _apply_text_format(
    fmt: dict[str, object],
    metadata: dict[str, str],
    flags: list[str],
) -> tuple[
    str,
    str,
    list[NormalizedUrl],
    list,
    list,
    list[list[list[str]]],
    bool,
    Quality,
]:
    """Apply a text-format result dict to local variables.

    Shared by PDF/office/text branches to avoid duplicating the same
    dict-unpacking logic three times.
    """
    metadata.update(cast(dict[str, str], fmt["metadata"]))
    text = cast(str, fmt["text"])
    markdown = cast(str, fmt["markdown"])
    links = cast(list[NormalizedUrl], fmt["links"])
    frames = cast(list[dict[str, str]], fmt["frames"])
    forms = cast(list[dict[str, str]], fmt["forms"])
    tables = cast(list[list[list[str]]], fmt["tables"])
    truncated = cast(bool, fmt["truncated"])
    flags.extend(cast(list[str], fmt.get("quality_flags", [])))
    quality = _resolve_text_format_quality(cast(str, fmt.get("_quality", "failed")))
    return text, markdown, links, frames, forms, tables, truncated, quality


def _resolve_quality(
    *,
    content_type: str,
    text: str,
    flags: list[str],
    found_main: bool,
    html_links: list,
    html_frames: list,
    html_forms: list,
    html_tables: list,
) -> Quality:
    """Apply the quality ladder: FAILED < LOW < MEDIUM < HIGH."""
    lossy = "charset_lossy" in flags
    has_body_text = len(text.strip()) > 0
    has_content = (
        has_body_text
        or len(html_links) > 0
        or len(html_frames) > 0
        or len(html_forms) > 0
        or len(html_tables) > 0
    )

    if not has_content:
        return Quality.FAILED

    if "text/html" not in content_type.lower():
        # Non-HTML: no main-content concept; decoded text alone is LOW.
        return Quality.LOW

    if lossy:
        return Quality.LOW

    if not has_body_text:
        # Only boilerplate/links/frames/forms were found.
        return Quality.LOW

    if found_main and len(text) >= RICH_TEXT_FLOOR:
        return Quality.HIGH

    return Quality.MEDIUM


def _resolve_text_format_quality(quality_str: str) -> Quality:
    """Map text format quality string to Quality enum."""
    mapping = {
        "high": Quality.HIGH,
        "medium": Quality.MEDIUM,
        "low": Quality.LOW,
        "failed": Quality.FAILED,
    }
    return mapping.get(quality_str, Quality.FAILED)


def _empty_extraction(
    *,
    quality: Quality,
    flag: str,
    flags: list[str],
    metadata: dict[str, str],
    charset: str | None,
) -> Extraction:
    """Build an empty Extraction with the given quality and flag."""
    return _blank_extraction(
        quality=quality,
        flags=flags + [flag],
        metadata=metadata,
        charset=charset,
    )


def _pdf_extraction(
    content: bytes,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
) -> Extraction:
    """PDF tier-1 text sweep; below the quality floor returns empty + low."""
    fmt = extract_pdf(content, limits)
    (
        pdf_text,
        pdf_markdown,
        pdf_links,
        pdf_frames,
        pdf_forms,
        pdf_tables,
        pdf_truncated,
        pdf_quality,
    ) = _apply_text_format(fmt, metadata, flags)
    return _blank_extraction(
        quality=pdf_quality,
        text=pdf_text,
        markdown=pdf_markdown,
        links=pdf_links,
        frames=pdf_frames,
        forms=pdf_forms,
        tables=pdf_tables,
        truncated=pdf_truncated,
        charset=None,
        links_refused=0,
        flags=flags,
        metadata=metadata,
    )


def _office_extraction(
    content: bytes,
    content_type: str,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
) -> Extraction:
    """Office containers (DOCX/PPTX/XLSX/EPUB) extracted via zip+XML."""
    fmt = extract_office(content, content_type, limits)
    (
        of_text,
        of_markdown,
        of_links,
        of_frames,
        of_forms,
        of_tables,
        of_truncated,
        of_quality,
    ) = _apply_text_format(fmt, metadata, flags)
    return _blank_extraction(
        quality=of_quality,
        markdown=of_markdown,
        text=of_text,
        links=of_links,
        frames=of_frames,
        forms=of_forms,
        tables=of_tables,
        truncated=of_truncated,
        links_refused=0,
        charset=None,
        metadata=metadata,
        flags=flags,
    )


def _text_extraction(
    text: str,
    limits: ExtractLimits,
    content_type: str,
    flags: list[str],
    metadata: dict[str, str],
) -> Extraction:
    """CSV/JSON/XML text format extraction."""
    fmt = extract_text_format(text, content_type, limits)
    (
        text,
        markdown,
        links,
        frames,
        forms,
        tables,
        truncated,
        quality,
    ) = _apply_text_format(fmt, metadata, flags)
    return _blank_extraction(
        quality=quality,
        text=text,
        markdown=markdown,
        links=links,
        frames=frames,
        forms=forms,
        tables=tables,
        truncated=truncated,
        links_refused=0,
        charset=None,
        metadata=metadata,
        flags=flags,
    )


def _plain_text_quality(text: str) -> Quality:
    """Plain text: empty is FAILED, otherwise LOW."""
    return Quality.LOW if text.strip() else Quality.FAILED


def _blank_extraction(
    *,
    quality: Quality,
    flags: list[str],
    metadata: dict[str, str],
    text: str = "",
    markdown: str = "",
    links: list | None = None,
    frames: list | None = None,
    forms: list | None = None,
    tables: list | None = None,
    charset: str | None = None,
    links_refused: int = 0,
    truncated: bool = False,
) -> Extraction:
    """Build an Extraction with all list outputs empty and no truncation."""
    if links is None:
        links = []
    if frames is None:
        frames = []
    if forms is None:
        forms = []
    if tables is None:
        tables = []
    return Extraction(
        quality=quality,
        flags=flags,
        metadata=metadata,
        text=text,
        markdown=markdown,
        links=links,
        frames=frames,
        forms=forms,
        tables=tables,
        truncated=truncated,
        charset=charset,
        links_refused=links_refused,
    )


def _html_extraction(
    text: str,
    charset: str | None,
    flags: list[str],
    metadata: dict[str, str],
    url: str | None,
    limits: ExtractLimits,
) -> tuple[str, str, list, list, list, list[list[list[str]]], bool, Quality, int]:
    """Single-pass HTML extraction with quality ladder; returns all outputs."""
    policy = HostPolicy.unrestricted()
    html = extract_html(text, limits, base_url=url, policy=policy)
    metadata.update(html["metadata"])
    markdown = html["markdown"]
    links = html["links"]
    frames = html["frames"]
    forms = html["forms"]
    tables = html["tables"]
    truncated = html["truncated"]
    if html["links_refused"] > 0:
        flags.append("links_refused")
    flags.extend(html.get("flags", []))
    links_refused = html["links_refused"]
    quality = _resolve_quality(
        content_type=metadata.get("content_type", ""),
        text=html["text"],
        flags=flags,
        found_main=html["found_main"],
        html_links=links,
        html_frames=frames,
        html_forms=forms,
        html_tables=tables,
    )
    return (
        html["text"],
        markdown,
        links,
        frames,
        forms,
        tables,
        truncated,
        quality,
        links_refused,
    )


def _extract_body(
    content: bytes,
    content_type: str,
    url: str | None,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
) -> Extraction:
    """Dispatch a decoded-or-binary body to the right extractor; build the Extraction."""
    ctype = content_type.lower()
    if ctype == "application/pdf":
        return _pdf_extraction(content, limits, metadata, flags)
    if _is_office(ctype):
        return _office_extraction(content, content_type, limits, metadata, flags)
    if ctype in _CONTAINER_TYPES:
        return _empty_extraction(
            quality=Quality.LOW,
            flag=f"{ctype.split('/')[-1]}_unsupported",
            flags=flags,
            metadata=metadata,
            charset=None,
        )
    if _is_refused_type(ctype):
        return _empty_extraction(
            quality=Quality.FAILED,
            flag="format_refused",
            flags=flags,
            metadata=metadata,
            charset=None,
        )
    text, charset, flags = decode_content(content, content_type)
    if charset:
        metadata["charset"] = charset
    return _extract_decoded(text, charset, flags, metadata, content_type, url, limits)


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
        return _text_extraction(text, limits, content_type, flags, metadata)
    if ctype_l == "text/html" or ctype_l.startswith("text/html;"):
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
        ) = _html_extraction(text, charset, flags, metadata, url, limits)
        return _blank_extraction(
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
    return _blank_extraction(
        quality=_plain_text_quality(text),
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
) -> Extraction:
    """Extract bounded, deterministic output. Refuses oversized input.

    Never raises on hostile input; returns quality="failed" instead."""
    if len(content) > limits.max_input_bytes:
        return Extraction(quality=Quality.FAILED, flags=["input_refused"])
    metadata = _metadata(content_type, url)
    flags: list[str] = []
    try:
        return _extract_body(content, content_type, url, limits, metadata, flags)
    except RegexTimeout:
        # A bound that is hit is a reported refusal, never a raised exception.
        return Extraction(quality=Quality.FAILED, flags=[*flags, "regex_capped"])
