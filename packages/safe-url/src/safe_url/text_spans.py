"""Pure lexical helpers, typed assignment parsing, and record-span boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from itertools import groupby

from safe_url import text_delimiters as _delims
from safe_url.secret_name_opinion import _NameClass, classify_name
from safe_url.text_delimiters import (
    _is_url_reference,
    _normalize_assignment_text,
    _top_level_separator_runs,
)

__all__ = [
    "AssignmentKind",
    "AssignmentToken",
    "DELIMITERS",
    "Delimiter",
    "QuoteMode",
    "SegmentKind",
    "Separator",
    "TokenKind",
    "WrapperKind",
    "parse_assignment_key",
]

_ASCII_WS = frozenset(" \t\n\r\f\v")
_SEPARATOR_CHARS = frozenset("=:")

WrapperKind = _delims.WrapperKind
QuoteMode = _delims.QuoteMode
Delimiter = _delims.Delimiter
DELIMITERS = _delims.DELIMITERS
Separator = _delims.Separator


class SegmentKind(StrEnum):
    """The lexical kind of one maximal non-ASCII-whitespace slice."""

    GAP = auto()
    WHITESPACE_TOKEN = auto()
    CONTENT = auto()


class TokenKind(StrEnum):
    """Whether a content token is classified as a URL reference or plain text."""

    URL_REFERENCE = auto()
    PLAIN = auto()


class AssignmentKind(StrEnum):
    """How a content token carries assignment syntax around its visible characters."""

    NONE = auto()
    OPEN = auto()
    ATTACHED = auto()


@dataclass(frozen=True, slots=True)
class AssignmentToken:
    """One content token's assignment syntax, separator, and stripped key name."""

    kind: AssignmentKind
    separator: Separator | None
    name: str


@dataclass(frozen=True, slots=True)
class _Segment:
    """One gap, invisible-only token, or content token slice of the input."""

    kind: SegmentKind
    text: str


def _is_ascii_whitespace(char: str) -> bool:
    return char in _ASCII_WS


_is_invisible = _delims._is_invisible_char


def _content_kind(chunk: str) -> SegmentKind:
    """Classify one non-gap chunk as content or an invisible-only whitespace token."""
    if chunk.isascii() and chunk.isprintable():
        return SegmentKind.CONTENT
    return SegmentKind.WHITESPACE_TOKEN if all(map(_is_invisible, chunk)) else SegmentKind.CONTENT


def _segments(text: str) -> list[_Segment]:
    """Split into ASCII gaps, invisible-only tokens, and visible content tokens."""
    if text.isascii() and text.isprintable():
        return [
            _Segment(SegmentKind.GAP if is_gap else SegmentKind.CONTENT, "".join(group))
            for is_gap, group in groupby(text, key=_is_ascii_whitespace)
        ]
    return [
        _Segment(SegmentKind.GAP if is_gap else _content_kind(chunk), chunk)
        for is_gap, group in groupby(text, key=_is_ascii_whitespace)
        for chunk in ("".join(group),)
    ]


def parse_assignment_key(token: str) -> AssignmentToken:
    """Parse one content token's assignment kind, separator, and stripped key name."""
    if not token:
        return AssignmentToken(AssignmentKind.NONE, None, "")
    if _is_url_reference(token):
        return AssignmentToken(AssignmentKind.NONE, None, token)
    text = _normalize_assignment_text(token)
    if not text:
        return AssignmentToken(AssignmentKind.NONE, None, "")
    if text != token and _is_url_reference(text):
        return AssignmentToken(AssignmentKind.NONE, None, text)
    if not _SEPARATOR_CHARS.intersection(text):
        return AssignmentToken(AssignmentKind.NONE, None, text)
    runs = _top_level_separator_runs(text)
    if not runs:
        return AssignmentToken(AssignmentKind.NONE, None, text)
    # Quiet exception prefixes suppress NAME classification only, never
    # assignment structure; skip past quiet COLON prefixes.
    effective_start = 0
    chosen: tuple[int, int, Separator, str] | None = None
    for start, end, separator in runs:
        name = _delims._trim_invisible(text[effective_start:start], right=True)
        if separator is Separator.COLON and classify_name(name) is _NameClass.QUIET:
            effective_start = end
            continue
        chosen = (start, end, separator, name)
        break
    if chosen is None:
        return AssignmentToken(AssignmentKind.NONE, None, text)
    start, end, separator, name = chosen
    value = _delims._trim_invisible(text[end:], right=False)
    if not value:
        return AssignmentToken(AssignmentKind.OPEN, separator, name)
    if not name:
        return AssignmentToken(AssignmentKind.ATTACHED, separator, "")
    return AssignmentToken(AssignmentKind.ATTACHED, separator, name)


def _assignment_kind(text: str) -> AssignmentKind:
    """The assignment kind of one content token."""
    return parse_assignment_key(text).kind


def _has_record_break(gap: str) -> bool:
    return "\n" in gap or "\r" in gap


def _consume_record(parts: list[_Segment], start: int) -> int:
    """Index of the first record-break gap at or after start, or the list end."""
    probe = start
    while probe < len(parts):
        segment = parts[probe]
        if segment.kind is SegmentKind.GAP and _has_record_break(segment.text):
            return probe
        probe += 1
    return probe


def _mask_to_record_end(parts: list[_Segment], start: int) -> int:
    """End index consuming a record span while preserving one trailing whitespace run."""
    if start >= len(parts):
        return start
    end = _consume_record(parts, start)
    run = end
    while run > start and parts[run - 1].kind in (SegmentKind.GAP, SegmentKind.WHITESPACE_TOKEN):
        run -= 1
    return run
