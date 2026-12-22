"""Typed token/quote/delimiter/assignment model for text redaction.

One linear whole-text scan produces typed :class:`Span` records and the
derived :class:`AssignmentSpan` records exposed via :class:`SpanModel`.
Grammar-bearing text is owned by this single typed model; no hand-rolled
colon/prefix scanner lives outside it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import builtins

from safe_url import text_delimiters as _delims
from safe_url.secret_name_opinion import NameSink, classify_name, is_secret_name
from safe_url.text_delimiters import (
    _BY_CLOSER,
    _BY_OPENER,
    _CONTAINER_KINDS,
    _DelimiterState,
    _feed_delimiters,
)

_ASCII_WS = frozenset(" \t\n\r\f")
_SECRET_CHARS = frozenset("=:")


def _is_ascii_ws(char: str) -> bool:
    return char in _ASCII_WS


def _is_invisible_char(char: str) -> bool:
    code = ord(char)
    if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
        return True
    if char.isascii():
        return False
    return char.isspace() or __import__("unicodedata").category(char)[0] in {"Z", "C", "M"}


def _is_gap_char(char: str) -> bool:
    return char in _ASCII_WS or _is_invisible_char(char)


class SpanKind(StrEnum):
    """The lexical kind of one span in the whole-text scan."""

    GAP = "gap"
    TOKEN = "token"
    QUOTE = "quote"
    CONTAINER = "container"
    SEPARATOR = "separator"


@dataclass(frozen=True, slots=True)
class Span:
    """One typed span: kind, source text, and [start, end) positions."""

    kind: SpanKind
    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class AssignmentSpan:
    """One secret name -> value assignment located in the source text."""

    name: str
    value: str | None
    name_start: int
    name_end: int
    value_start: int | None
    value_end: int | None
    separator: _delims.Separator | None
    in_container: bool
    is_quoted: bool
    quiet_prefix: str | None
    container_end: int | None


def _is_ascii_ws(char: str) -> bool:
    return char in _ASCII_WS


def _real_segments(name: str) -> list[str]:
    """Whitespace-delimited segments of ``name`` with real content (single
    character segments are noise and do not count as preservable segments)."""
    return [seg for seg in name.split() if len(seg) > 1]


class SpanModel:
    """One linear whole-text scan producing typed spans and assignments.

    Openers start candidates anywhere (not only at index 0). Gaps inside open
    wrappers are absorbed; newline/CR stops a span; matching closer stacks with
    quote escapes; spans extend through trailing ``=``/``:`` runs; separators
    are only recognised outside wrappers. The quiet exception prefix
    (``ValueError:`` / ``TypeError:`` for builtin ``BaseException`` subclasses)
    suppresses name classification only, never assignment structure. Unmatched
    / mismatched / unclosed wrappers fail closed to record end.
    """

    def __init__(self, text: str):
        self._text = text
        self._spans: list[Span] = []
        self._assignments: list[AssignmentSpan] = []
        self._spans, self._assignments = self._scan(text, 0, len(text), None)

    @property
    def spans(self) -> list[Span]:
        return self._spans

    @property
    def assignments(self) -> list[AssignmentSpan]:
        return self._assignments

    # -- one level scan ----------------------------------------------

    def _scan(self, text: str, base: int, limit: int, container_end: int | None):
        """Scan ``text[base:limit]`` at one level.

        Returns the flat typed spans and the assignments found at this and any
        nested level (positions are absolute in the original text).
        """
        spans: list[Span] = []
        assignments: list[AssignmentSpan] = []
        index = base
        while index < limit:
            char = text[index]
            if _is_gap_char(char):
                end = index
                while end < limit and _is_gap_char(text[end]):
                    end += 1
                spans.append(Span(SpanKind.GAP, text[index:end], index, end))
                index = end
                continue
            opener = _BY_OPENER.get(char)
            if opener is not None:
                end = self._scan_wrapper(text, index, limit, opener)
                kind = (
                    SpanKind.CONTAINER if opener.kind in _CONTAINER_KINDS else SpanKind.QUOTE
                )
                spans.append(Span(kind, text[index:end], index, end))
                # Quoted key candidate: a secret-named quote followed by a
                # top-level separator is an assignment (P0/P1 text redaction).
                inner = text[index + 1 : end - 1] if end - index > 2 else ""
                quiet = self._quiet_prefix(text, index)
                sep_at, sep_kind = self._next_separator(text, end, limit)
                if sep_at is not None and self._is_secret_name(inner, quiet):
                    value_start, value_end = self._value_span(text, sep_at + 1, limit)
                    assignments.append(
                        AssignmentSpan(
                            name=inner,
                            value=text[value_start:value_end] if value_start is not None else None,
                            name_start=index + 1,
                            name_end=end - 1,
                            value_start=value_start,
                            value_end=value_end,
                            separator=sep_kind,
                            in_container=opener.kind in _CONTAINER_KINDS,
                            is_quoted=True,
                            quiet_prefix=quiet,
                            container_end=container_end,
                        )
                    )
                # Recurse into the wrapper interior for nested assignments.
                # Quote interiors are only scanned when already inside a container,
                # so that a quoted key like "token=SECRET" at top level is left to
                # whole-token pair-secret handling rather than producing a bogus
                # assignment from the separator inside the quote.
                if end - index > 2 and (
                    opener.kind in _CONTAINER_KINDS or container_end is not None
                ):
                    _, inner = self._scan(
                        text,
                        index + 1,
                        end - 1,
                        end if opener.kind in _CONTAINER_KINDS else container_end,
                    )
                    assignments.extend(inner)
                index = end
                continue
            if char in _BY_CLOSER or char in _SECRET_CHARS:
                index += 1
                continue
            end = index
            stoppers = frozenset(_BY_OPENER) | frozenset(_BY_CLOSER) | _SECRET_CHARS | frozenset(_ASCII_WS)
            while end < limit and text[end] not in stoppers and not _is_invisible_char(text[end]):
                end += 1
            token = text[index:end]
            spans.append(Span(SpanKind.TOKEN, token, index, end))
            # Unquoted key candidate at this level.
            quiet = self._quiet_prefix(text, index)
            sep_at, sep_kind = self._next_separator(text, end, limit)
            if sep_at is not None and self._is_secret_name(token, quiet):
                value_start, value_end = self._value_span(text, sep_at + 1, limit)
                assignments.append(
                    AssignmentSpan(
                        name=token,
                        value=text[value_start:value_end] if value_start is not None else None,
                        name_start=index,
                        name_end=end,
                        value_start=value_start,
                        value_end=value_end,
                        separator=sep_kind,
                        in_container=container_end is not None,
                        is_quoted=False,
                        quiet_prefix=quiet,
                        container_end=container_end,
                    )
                )
            index = end
        return spans, assignments

    def _scan_wrapper(self, text: str, index: int, limit: int, opener) -> int:
        """Scan from an opener at ``index`` to the index after its matching
        closer, absorbing invisible gaps and respecting record breaks."""
        state = _DelimiterState((opener,))
        index += 1
        while index < limit:
            char = text[index]
            if _is_gap_char(char):
                if char in "\n\r":
                    return self._fail_closed(text, index, limit)
                index += 1
                continue
            closer = _BY_CLOSER.get(char)
            if closer is not None and closer.kind is opener.kind and char == opener.closer:
                return index + 1
            if opener.quote_mode is not _delims.QuoteMode.STACK:
                if char == "\\":
                    index += 1
                    if index < limit:
                        index += 1
                    continue
                if char == opener.closer:
                    return index + 1
            state, _closed = _feed_delimiters(state, char)
            if state.ambiguous:
                return self._fail_closed(text, index, limit)
            index += 1
        return self._fail_closed(text, index, limit)

    def _fail_closed(self, text: str, index: int, limit: int) -> int:
        """An unmatched / mismatched / unclosed wrapper consumes to record end."""
        while index < limit and text[index] not in "\n\r":
            index += 1
        return index

    def _next_separator(self, text: str, start: int, limit: int):
        """The first top-level separator run at or after ``start`` within limit."""
        index = start
        while index < limit and _is_ascii_ws(text[index]):
            index += 1
        if index >= limit or text[index] not in _SECRET_CHARS:
            return None, None
        sep_start = index
        has_colon = False
        while index < limit and text[index] in _SECRET_CHARS:
            if text[index] == ":":
                has_colon = True
            index += 1
        return sep_start, (_delims.Separator.COLON if has_colon else _delims.Separator.EQUALS)

    def _value_span(self, text: str, start: int, limit: int):
        """Locate the value span after a separator, absorbing wrappers."""
        index = start
        while index < limit and _is_ascii_ws(text[index]):
            index += 1
        if index >= limit:
            return None, None
        char = text[index]
        if char in _BY_OPENER:
            end = self._scan_wrapper(text, index, limit, _BY_OPENER[char])
            return index, end
        if char in _BY_CLOSER or char in _SECRET_CHARS or _is_ascii_ws(char):
            return index, index
        end = index
        stoppers = frozenset(_BY_OPENER) | frozenset(_BY_CLOSER) | _SECRET_CHARS | frozenset(_ASCII_WS)
        while end < limit and text[end] not in stoppers:
            end += 1
        return index, end

    def _quiet_prefix(self, text: str, index: int) -> str | None:
        """The quiet exception prefix immediately before ``index``, or None."""
        end = index
        start = end
        while start > 0 and not _is_ascii_ws(text[start - 1]) and text[start - 1] not in _BY_OPENER:
            start -= 1
        candidate = text[start:end]
        if len(candidate) > 1 and candidate[-1] == ":":
            name = candidate[:-1]
            if self._is_builtin_exception(name):
                return candidate
        return None

    @staticmethod
    def _is_builtin_exception(name: str) -> bool:
        candidate = getattr(builtins, name, None)
        return isinstance(candidate, type) and issubclass(candidate, BaseException)

    def _is_secret_name(self, token: str, quiet: str | None) -> bool:
        if quiet is not None:
            return True
        return is_secret_name(token)
