"""Charset detection and lossy-safe decoding.

BOM -> Content-Type -> <meta charset> -> strict UTF-8 -> lossy. Never raises.
"""

from __future__ import annotations

import codecs

__all__ = ["decode_content"]

# BOM -> charset, longest BOM first so UTF-32 (4 bytes) wins over UTF-16 (2 bytes).
_BOM_CHARS = (
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)

_META_SCAN_BYTES = 8192

#: Wide encodings read ASCII as NUL-interleaved, so a strict UTF-8 retry would "succeed".
_WIDE_CHARSETS = frozenset({"utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"})


def _canonical_charset(name: str) -> str:
    """The codec registry's name for a charset that has already decoded a body once."""
    return codecs.lookup(name).name


def _strip_bom(content: bytes) -> tuple[bytes, str | None]:
    """Strip a leading BOM, returning (body, charset) or (content, None)."""
    for bom, charset in _BOM_CHARS:
        if content.startswith(bom):
            return content[len(bom) :], charset
    return content, None


def _skip_spaces(value: str, index: int) -> int:
    while index < len(value) and value[index].isspace():
        index += 1
    return index


def _parse_content_type_charset(content_type: str) -> str | None:
    """Extract charset= from Content-Type, with or without quotes."""
    lower = content_type.lower()
    index = 0
    while index < len(lower):
        semi = lower.find(";", index)
        if semi == -1:
            return None
        cursor = _skip_spaces(lower, semi + 1)
        if lower.startswith("charset", cursor):
            cursor = _skip_spaces(lower, cursor + len("charset"))
            if cursor < len(lower) and lower[cursor] == "=":
                cursor = _skip_spaces(lower, cursor + 1)
                if cursor < len(lower) and lower[cursor] in ('"', "'"):
                    cursor += 1
                start = cursor
                while (
                    cursor < len(lower)
                    and (not lower[cursor].isspace())
                    and lower[cursor] not in ('"', ";")
                ):
                    cursor += 1
                if cursor > start:
                    return lower[start:cursor].strip()
        index = semi + 1
    return None


def _charset_token(lower: str, start: int, end: int, *, stop: str) -> str | None:
    cursor = start
    while cursor < end and (not lower[cursor].isspace()) and lower[cursor] not in stop:
        cursor += 1
    if cursor > start:
        return lower[start:cursor].strip()
    return None


def _meta_charset_in_tag(lower: str) -> str | None:
    index = 0
    while index < len(lower):
        tag = lower.find("<meta", index)
        if tag == -1:
            return None
        end = lower.find(">", tag)
        tag_end = len(lower) if end == -1 else end
        cursor = tag + 5
        while cursor < tag_end:
            pos = lower.find("charset", cursor)
            if pos == -1 or pos >= tag_end:
                break
            if pos > tag + 5:
                name_end = _skip_spaces(lower, pos + len("charset"))
                if name_end < tag_end and lower[name_end] == "=":
                    value = _skip_spaces(lower, name_end + 1)
                    if value < tag_end and lower[value] in ('"', "'"):
                        value += 1
                    token = _charset_token(lower, value, tag_end, stop="\"'")
                    if token:
                        return token
            cursor = pos + 1
        index = tag + 5
    return None


def _charset_in_content_value(lower: str, start: int, tag_end: int) -> str | None:
    cursor = start
    while cursor < tag_end and lower[cursor] not in (';', '"', ' ', '\t', '\n', '\r', '\f'):
        cursor += 1
    if cursor >= tag_end or lower[cursor] != ";":
        return None
    cursor = _skip_spaces(lower, cursor + 1)
    if not lower.startswith("charset", cursor):
        return None
    cursor = _skip_spaces(lower, cursor + len("charset"))
    if cursor >= tag_end or lower[cursor] != "=":
        return None
    cursor = _skip_spaces(lower, cursor + 1)
    if cursor < tag_end and lower[cursor] in ('"', "'"):
        cursor += 1
    return _charset_token(lower, cursor, tag_end, stop="\"'")


def _meta_http_equiv_charset_in_tag(lower: str) -> str | None:
    index = 0
    while index < len(lower):
        tag = lower.find("<meta", index)
        if tag == -1:
            return None
        end = lower.find(">", tag)
        tag_end = len(lower) if end == -1 else end
        cursor = tag + 5
        while cursor < tag_end:
            pos = lower.find("http-equiv", cursor)
            if pos == -1 or pos >= tag_end:
                break
            if pos > tag + 5:
                name_end = _skip_spaces(lower, pos + len("http-equiv"))
                if name_end < tag_end and lower[name_end] == "=":
                    value = _skip_spaces(lower, name_end + 1)
                    quote = ""
                    if value < tag_end and lower[value] in ('"', "'"):
                        quote = lower[value]
                        value += 1
                    if lower.startswith("content-type", value):
                        value += len("content-type")
                        if quote and value < tag_end and lower[value] == quote:
                            value += 1
                        elif not quote and value < tag_end and lower[value] in ('"', "'"):
                            value += 1
                        search = value
                        while search < tag_end:
                            cpos = lower.find("content", search)
                            if cpos == -1 or cpos >= tag_end:
                                break
                            if cpos > value:
                                cend = _skip_spaces(lower, cpos + len("content"))
                                if cend < tag_end and lower[cend] == "=":
                                    cval = _skip_spaces(lower, cend + 1)
                                    if cval < tag_end and lower[cval] in ('"', "'"):
                                        cval += 1
                                    found = _charset_in_content_value(lower, cval, tag_end)
                                    if found is not None:
                                        return found
                            search = cpos + 1
            cursor = pos + 1
        index = tag + 5
    return None


def _scan_meta_charset(content: bytes) -> str | None:
    """Scan the first 8 KiB for an HTML meta charset declaration."""
    head = content[:_META_SCAN_BYTES]
    text = head.decode("utf-8", errors="replace")
    lower = text.lower()
    for finder in (_meta_charset_in_tag, _meta_http_equiv_charset_in_tag):
        found = finder(lower)
        if found is not None:
            return found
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
        text = body.decode(charset)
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

    return text, charset, flags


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
