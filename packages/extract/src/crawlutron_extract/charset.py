"""Charset detection and lossy-safe decoding.

BOM -> Content-Type -> <meta charset> -> strict UTF-8 -> lossy. Never raises.
"""

from __future__ import annotations

import codecs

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

#: Wide encodings read ASCII as NUL-interleaved, so a strict UTF-8 retry would "succeed".
_WIDE_CHARSETS = frozenset({"utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"})


def _canonical_charset(name: str) -> str:
    """The codec registry's name for a declared charset, or the name itself when unknown."""
    try:
        return codecs.lookup(name).name
    except (LookupError, ValueError):
        return name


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

    Decode failure is reported only through `charset_lossy`, which is set when the
    decode wrote a replacement character, and the charset names the decoder used.
    """
    flags: list[str] = []
    body, bom_charset = _strip_bom(content)

    charset = _detect_charset(content, content_type)

    try:
        decoded = body.decode(charset)
    except UnicodeDecodeError:
        # One bad byte must not discard the declared decode, but a narrow body that
        # decodes strictly as UTF-8 was mis-declared, and that reading wins.
        misdeclared = _misdeclared_utf8(body, charset, bom_charset)
        if misdeclared is not None:
            return misdeclared, "utf-8", flags
        text = _lossy(body, charset, flags)
    except (LookupError, ValueError):
        # A name the registry cannot decode is not a charset (unknown, or a binary codec);
        # every non-text codec is refused at lookup, so no decoder of it ever runs.
        charset = "utf-8"
        text = _lossy(body, charset, flags)
    else:
        text, charset = _text_reading(decoded, body, charset, flags)

    return text, charset, flags


def _text_reading(decoded: object, body: bytes, charset: str, flags: list[str]) -> tuple[str, str]:
    """The codec's reading of ``body``: bytes from a binary codec (`hex`) is not text."""
    if isinstance(decoded, str):
        return decoded, charset
    return _lossy(body, "utf-8", flags), "utf-8"


def _lossy(body: bytes, charset: str, flags: list[str]) -> str:
    """Decode with replacement, flagging only when a replacement character was written."""
    text = body.decode(charset, errors="replace")
    if "\ufffd" in text:
        flags.append("charset_lossy")
    return text


def _misdeclared_utf8(body: bytes, charset: str, bom_charset: str | None) -> str | None:
    """The strict UTF-8 reading of a body whose declared narrow charset failed, if any."""
    canonical = _canonical_charset(charset)
    if bom_charset is not None or canonical == "utf-8" or canonical in _WIDE_CHARSETS:
        return None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return None
