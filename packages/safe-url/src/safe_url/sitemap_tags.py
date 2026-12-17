"""Deterministic linear scanners for static sitemap XML tags.

Static tag literals are vetted linear and never use the wall-clock bounded door;
the scanners reproduce the retired ``regex`` ``(?i)`` and ``\\s`` semantics.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator

__all__ = [
    "collapse_whitespace",
    "contains_dtd_or_entity_declaration",
    "iter_lastmod_bodies",
    "iter_loc_bodies",
    "iter_loc_bodies_with_attributes",
    "iter_sitemap_close_starts",
    "iter_sitemap_open_starts",
]

#: The 25 code points ``regex``'s ``\s`` matches: ``str.isspace()`` minus the
#: four C0 separators 0x1c-0x1f, which the regex engine excludes.
_WHITESPACE = frozenset(
    " \t\n\r\v\f\x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def _char_matches(pattern_char: str, text_char: str) -> bool:
    """True when ``regex``'s ``(?i)`` matches ``text_char`` to ``pattern_char``."""
    if pattern_char == "i":
        return text_char in "iI\u0130"
    if pattern_char == "I":
        return text_char in "iI\u0131"
    if pattern_char in ("s", "S"):
        return text_char in "sS\u017f"
    return text_char.casefold() == pattern_char.casefold()


def _tag_at(text: str, tag: str, index: int) -> int:
    """End offset of case-insensitive ``tag`` at ``index``, or -1."""
    end = index + len(tag)
    if end > len(text):
        return -1
    return end if all(_char_matches(tag[i], text[index + i]) for i in range(len(tag))) else -1


def _find_tag(text: str, tag: str, start: int) -> int:
    """Offset of the next case-insensitive ``tag`` at or after ``start``, or -1."""
    index = text.find("<", start)
    while index != -1:
        if _tag_at(text, tag, index) != -1:
            return index
        index = text.find("<", index + 1)
    return -1


def _is_word_char(char: str) -> bool:
    """True when ``char`` belongs to the regex engine's Unicode ``\\w`` class."""
    category = unicodedata.category(char)
    if category[0] in ("L", "M") or category in ("Nd", "Nl", "Pc"):
        return True
    if char in ("\u200c", "\u200d"):
        return True
    if category == "So":
        code = ord(char)
        return (
            0x24B6 <= code <= 0x24E9
            or 0x1F130 <= code <= 0x1F149
            or 0x1F150 <= code <= 0x1F169
            or 0x1F170 <= code <= 0x1F189
        )
    return False


def _tag_head_end(text: str, start: int, prefix_len: int) -> int:
    """End offset of a tag head's first ``>`` from ``start``, or -1."""
    length = len(text)
    head = start + prefix_len
    while head < length and text[head] not in "<>":
        head += 1
    return head + 1 if head < length and text[head] == ">" else -1


def iter_loc_bodies(text: str) -> Iterator[tuple[int, str]]:
    """Linear scan for ``(?i)<loc>\\s*([^<\\s]+)\\s*</loc>`` matches."""
    pos = 0
    length = len(text)
    while (start := _find_tag(text, "<loc>", pos)) != -1:
        index = start + len("<loc>")
        while index < length and text[index] in _WHITESPACE:
            index += 1
        body_start = index
        while index < length and text[index] != "<" and text[index] not in _WHITESPACE:
            index += 1
        body = text[body_start:index]
        while index < length and text[index] in _WHITESPACE:
            index += 1
        end = _tag_at(text, "</loc>", index) if body else -1
        if end == -1:
            pos = start + 1
            continue
        yield start, body
        pos = end


def iter_lastmod_bodies(text: str) -> Iterator[tuple[int, str]]:
    """Linear scan for ``(?i)<lastmod>([^<]+)</lastmod>`` matches."""
    pos = 0
    while (start := _find_tag(text, "<lastmod>", pos)) != -1:
        body_start = start + len("<lastmod>")
        body_end = text.find("<", body_start)
        end = _tag_at(text, "</lastmod>", body_end) if body_end > body_start else -1
        if end == -1:
            pos = start + 1
            continue
        yield start, text[body_start:body_end]
        pos = end


def _iter_tag_starts(text: str, tag: str) -> Iterator[int]:
    """Yield every case-insensitive ``tag`` start in ``text``."""
    pos = 0
    while (start := _find_tag(text, tag, pos)) != -1:
        yield start
        pos = start + 1


def _iter_word_bounded_heads(text: str, tag: str) -> Iterator[tuple[int, int]]:
    """Yield ``(start, head_end)`` for word-bounded ``tag`` heads in document order."""
    for start in _iter_tag_starts(text, tag):
        after = start + len(tag)
        head_end = (
            -1 if after < len(text) and _is_word_char(text[after]) else _tag_head_end(text, start, len(tag))
        )
        if head_end == -1:
            continue
        yield start, head_end


def iter_loc_bodies_with_attributes(text: str) -> Iterator[tuple[int, str]]:
    """Linear scan for ``(?is)<loc\\b[^<>]*>([^<]*)</loc>`` matches."""
    for start, body_start in _iter_word_bounded_heads(text, "<loc"):
        body_end = text.find("<", body_start)
        end = _tag_at(text, "</loc>", body_end) if body_end != -1 else -1
        if end == -1:
            continue
        yield start, text[body_start:body_end]


def iter_sitemap_open_starts(text: str) -> Iterator[int]:
    """Linear scan for ``(?i)<sitemap\\b[^<>]*>`` match starts."""
    for start, _head_end in _iter_word_bounded_heads(text, "<sitemap"):
        yield start


def iter_sitemap_close_starts(text: str) -> Iterator[int]:
    """Linear scan for ``(?i)</sitemap\\s*>`` match starts."""
    pos = 0
    length = len(text)
    while (start := _find_tag(text, "</sitemap", pos)) != -1:
        after = start + len("</sitemap")
        while after < length and text[after] in _WHITESPACE:
            after += 1
        if after >= length or text[after] != ">":
            pos = start + 1
            continue
        yield start
        pos = after + 1


def collapse_whitespace(text: str) -> str:
    """Replace each run of regex-``\\s`` whitespace with one space."""
    out: list[str] = []
    in_space = False
    for char in text:
        if char in _WHITESPACE:
            if not in_space:
                out.append(" ")
                in_space = True
        else:
            out.append(char)
            in_space = False
    return "".join(out)


def contains_dtd_or_entity_declaration(text: str) -> bool:
    """True when ``(?i)<!DOCTYPE\\s`` or ``(?i)<!ENTITY\\s`` matches anywhere."""
    length = len(text)
    for tag in ("<!DOCTYPE", "<!ENTITY"):
        for start in _iter_tag_starts(text, tag):
            after = start + len(tag)
            if after < length and text[after] in _WHITESPACE:
                return True
    return False
