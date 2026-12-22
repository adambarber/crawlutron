"""Public lexical types and the single typed assignment-key parser.

The whole-text scan now lives in :mod:`safe_url.text_span_model`; this module
keeps only the public type surface plus a thin :func:`parse_assignment_key`
shim that delegates to the delimiter primitives in :mod:`safe_url.text_delimiters`.
No whole-text scanner lives here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto

from safe_url import text_delimiters as _delims
from safe_url.secret_name_opinion import _NameClass, classify_name
from safe_url.text_delimiters import (
    _normalize_assignment_text,
    _top_level_separator_runs,
)
from safe_url.text_delimiters import (
    Delimiter,
    DELIMITERS,
    QuoteMode,
    Separator,
    WrapperKind,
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

_SEPARATOR_CHARS = frozenset("=:")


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
    """One content token's assignment kind, separator, and stripped key name."""

    kind: AssignmentKind
    separator: Separator | None
    name: str


def parse_assignment_key(token: str) -> AssignmentToken:
    """Parse one content token's assignment kind, separator, and stripped key name.

    Delegates the delimiter scan to :mod:`safe_url.text_delimiters`; the quiet
    exception prefix suppresses name classification only, never assignment
    structure.
    """
    if not token:
        return AssignmentToken(AssignmentKind.NONE, None, "")
    if _delims._is_url_reference(token):
        return AssignmentToken(AssignmentKind.NONE, None, token)
    text = _normalize_assignment_text(token)
    if not text:
        return AssignmentToken(AssignmentKind.NONE, None, "")
    if text != token and _delims._is_url_reference(text):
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
