"""Charset detection and lossy-safe decoding.

BOM -> Content-Type -> <meta charset> -> strict UTF-8 -> lossy. Never raises.
"""

from __future__ import annotations

from safe_url.safe_regex import compile_bounded, match_bounded

__all__ = ["decode_content"]

# BOM -> charset, longest BOM first so UTF-32 (4 bytes) wins over UTF-16 (2 bytes).
_BOM_CHARS = (
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)

# Bounded meta-charset scan: first 8 KiB only, no full HTML parse.
_META_CHARSET_RE = compile_bounded(r'(?i)<meta[^>]+charset\s*=\s*["\']?([^\s"\']+)')
_META_CONTENT_TYPE_RE = compile_bounded(
    r'(?i)<meta[^>]+http-equiv\s*=\s*["\']?content-type["\']?'
    r'[^>]+content\s*=\s*["\']?[^;\s"]*;\s*charset\s*=\s*([^\s"\']+)'
)

_META_SCAN_BYTES = 8192


def _strip_bom(content: bytes) -> tuple[bytes, str | None]:
    """Strip a leading BOM, returning (body, charset) or (content, None)."""
    for bom, charset in _BOM_CHARS:
        if content.startswith(bom):
            return content[len(bom) :], charset
    return content, None


_CHARSET_CT_RE = compile_bounded(r'(?i);\s*charset\s*=\s*["\']?([^\s";]+)')


def _parse_content_type_charset(content_type: str) -> str | None:
    """Extract charset= from Content-Type, with or without quotes."""
    if not content_type:
        return None
    match = match_bounded(_CHARSET_CT_RE, content_type)
    return match.group(1).strip().lower() if match else None


def _scan_meta_charset(content: bytes) -> str | None:
    """Scan the first 8 KiB for an HTML meta charset declaration."""
    head = content[:_META_SCAN_BYTES]
    text = head.decode("utf-8", errors="replace")
    for pattern in (_META_CHARSET_RE, _META_CONTENT_TYPE_RE):
        match = match_bounded(pattern, text)
        if match:
            return match.group(1).strip().lower()
    return None


def _detect_charset(content: bytes, content_type: str) -> str:
    """Resolve charset by priority: BOM -> Content-Type -> meta -> UTF-8."""
    _, bom_charset = _strip_bom(content)
    if bom_charset:
        return bom_charset

    declared = _parse_content_type_charset(content_type)
    if declared:
        return declared

    if "text/html" in content_type.lower():
        meta = _scan_meta_charset(content)
        if meta:
            return meta

    return "utf-8"


def decode_content(content: bytes, content_type: str) -> tuple[str, str, list[str]]:
    """Decode content, never raising: returns (text, charset, flags).

    Decode failure is reported only through the charset_lossy flag, and the
    returned charset is always the one the text was decoded with.
    """
    flags: list[str] = []
    body, _bom_charset = _strip_bom(content)

    charset = _detect_charset(content, content_type)

    try:
        text = body.decode(charset)
    except UnicodeDecodeError:
        # One bad byte must not discard the declared decode: replace in place, but a
        # body that decodes strictly as UTF-8 was mis-declared, and that reading wins.
        flags.append("charset_lossy")
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            text = body.decode(charset, errors="replace")
        else:
            charset = "utf-8"
    except LookupError:
        # A name the registry refuses never decoded anything, so say what did.
        charset = "utf-8"
        flags.append("charset_lossy")
        text = body.decode(charset, errors="replace")

    return text, charset, flags
