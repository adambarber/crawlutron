"""The extract() entry point: bounded, deterministic, never-raise.

Slice 3: HTML single-pass extraction with quality ladder.
Slice 4: CSV/JSON/XML text format extraction.
"""

from __future__ import annotations

from typing import cast

from crawlutron_extract.charset import decode_content
from crawlutron_extract.html_pass import extract_html
from crawlutron_extract.limits import RICH_TEXT_FLOOR, ExtractLimits
from crawlutron_extract.models import Extraction, Quality
from crawlutron_extract.office import extract_office
from crawlutron_extract.pdf_pass import extract_pdf
from crawlutron_extract.text_format import extract_text_format
from safe_url import HostPolicy, NormalizedUrl

__all__ = ["DEFAULT_LIMITS", "extract"]

DEFAULT_LIMITS = ExtractLimits()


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
        return Quality.LOW

    if lossy:
        return Quality.LOW

    if not has_body_text:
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

    Shared by CSV/JSON/XML branches to avoid duplicating the same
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


def _empty_extraction(
    *,
    quality: Quality,
    flag: str,
    flags: list[str],
    metadata: dict[str, str],
    charset: str | None,
) -> Extraction:
    """Build an empty Extraction with the given quality and flag."""
    return Extraction(
        quality=quality,
        flags=flags + [flag],
        metadata=metadata,
        text="",
        markdown="",
        links=[],
        frames=[],
        forms=[],
        tables=[],
        truncated=False,
        charset=charset,
    )


def _classify_content_type(ctype: str) -> tuple[bool, bool]:
    """Return (is_office, is_container) for a content type."""
    container_types = ("application/msword",)
    is_office = (
        ctype == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        or ctype == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        or ctype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        or ctype == "application/epub+zip"
    )
    is_container = ctype in container_types
    return is_office, is_container


def _is_text_type(ctype: str) -> bool:
    """True when the content type is a text format extract() handles."""
    return (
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


def _handle_pdf(
    content: bytes,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
) -> Extraction:
    """Handle PDF container extraction."""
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
    return Extraction(
        quality=pdf_quality,
        flags=flags,
        metadata=metadata,
        text=pdf_text,
        markdown=pdf_markdown,
        links=pdf_links,
        frames=pdf_frames,
        forms=pdf_forms,
        tables=pdf_tables,
        truncated=pdf_truncated,
        charset=None,
        links_refused=0,
    )


def _handle_office(
    content: bytes,
    content_type: str,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
) -> Extraction:
    """Handle office container extraction."""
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
    return Extraction(
        quality=of_quality,
        flags=flags,
        metadata=metadata,
        text=of_text,
        markdown=of_markdown,
        links=of_links,
        frames=of_frames,
        forms=of_forms,
        tables=of_tables,
        truncated=of_truncated,
        charset=None,
        links_refused=0,
    )


def _handle_binary(
    content: bytes,
    ctype: str,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
    url: str | None,
) -> Extraction | None:
    """Handle PDF/DOC/office containers; return Extraction or None when not binary."""
    if ctype == "application/pdf":
        return _handle_pdf(content, limits, metadata, flags)
    is_office, is_container = _classify_content_type(ctype)
    if is_container:
        charset: str | None = None
        return _empty_extraction(
            quality=Quality.LOW,
            flag=f"{ctype.split('/')[-1]}_unsupported",
            flags=flags,
            metadata=metadata,
            charset=charset,
        )
    if is_office:
        return _handle_office(content, ctype, limits, metadata, flags)
    return None


def _detect_content_types(ctype: str) -> tuple[bool, bool, bool, bool]:
    """Return (is_html, is_csv, is_json, is_xml) for a content type."""
    is_html = ctype == "text/html" or ctype.startswith("text/html;")
    is_csv = ctype == "text/csv" or ctype.startswith("text/csv;") or ctype == "application/csv"
    is_json = (
        ctype == "application/json"
        or ctype.startswith("application/json;")
        or ctype == "application/jsonl"
        or ctype.startswith("application/jsonl;")
        or ctype == "text/json"
    )
    is_xml = (
        ctype == "application/xml"
        or ctype.startswith("application/xml;")
        or ctype == "text/xml"
        or ctype.startswith("text/xml;")
    )
    return is_html, is_csv, is_json, is_xml


def _handle_html_extraction(
    text: str,
    mime_type: str,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
    url: str | None = None,
) -> tuple[str, str, list, list, list, list[list[list[str]]], bool, Quality, list[str], int]:
    """Handle HTML content extraction; returns all Extraction fields."""
    policy = HostPolicy.unrestricted()
    html = extract_html(text, limits, base_url=url, policy=policy)
    metadata.update(html["metadata"])
    text = html["text"]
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
        content_type=mime_type,
        text=text,
        flags=flags,
        found_main=html["found_main"],
        html_links=links,
        html_frames=frames,
        html_forms=forms,
        html_tables=tables,
    )
    return text, markdown, links, frames, forms, tables, truncated, quality, flags, links_refused


def _handle_text(
    content: bytes,
    content_type: str,
    ctype: str,
    limits: ExtractLimits,
    metadata: dict[str, str],
    flags: list[str],
    *,
    url: str | None,
) -> tuple[str, str, list, list, list, list[list[list[str]]], bool, Quality, str | None, int, list[str]]:
    """Extract text-format content; return all Extraction fields except quality_flags."""
    text, charset, flags = decode_content(content, content_type)
    if charset:
        metadata["charset"] = charset

    markdown = ""
    links: list = []
    frames: list = []
    forms: list = []
    tables: list[list[list[str]]] = []
    truncated = False
    quality = Quality.FAILED
    links_refused = 0

    is_html, is_csv, is_json, is_xml = _detect_content_types(ctype)
    if is_html:
        (
            text,
            markdown,
            links,
            frames,
            forms,
            tables,
            truncated,
            quality,
            flags,
            links_refused,
        ) = _handle_html_extraction(text, content_type, limits, metadata, flags, url)
    elif is_csv or is_json or is_xml:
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
    elif ctype.startswith("text/"):
        quality = Quality.LOW if text.strip() else Quality.FAILED

    return text, markdown, links, frames, forms, tables, truncated, quality, charset, links_refused, flags


def _build_metadata(
    content_type: str | None,
    url: str | None,
) -> dict[str, str]:
    """Build the metadata dict from content type and URL."""
    metadata: dict[str, str] = {}
    if content_type:
        metadata["content_type"] = content_type
    if url is not None:
        metadata["url"] = url
    return metadata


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
    metadata = _build_metadata(content_type, url)

    ctype = content_type.lower()
    flags: list[str] = []

    binary = _handle_binary(content, ctype, limits, metadata, flags, url)
    if binary is not None:
        return binary

    if not _is_text_type(ctype):
        return _empty_extraction(
            quality=Quality.FAILED,
            flag="format_refused",
            flags=[],
            metadata=metadata,
            charset=None,
        )

    (
        text,
        markdown,
        links,
        frames,
        forms,
        tables,
        truncated,
        quality,
        charset,
        links_refused,
        flags,
    ) = _handle_text(content, content_type, ctype, limits, metadata, flags, url=url)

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
