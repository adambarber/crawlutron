"""Typed token/quote/delimiter/assignment model for text redaction.

One linear whole-text scan produces typed :class:`Span` records and the
derived :class:`AssignmentSpan` records exposed via :class:`SpanModel`.
Grammar-bearing text is owned by this single typed model; no hand-rolled
colon/prefix scanner lives outside it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from safe_url._url_syntax import RefusedReference, parse_reference
from safe_url.secret_name_opinion import is_secret_name
from safe_url.text_delimiters import (
    _ASCII_WS,
    _BY_CLOSER,
    _BY_OPENER,
    _CONTAINER_KINDS,
    _SEPARATOR_CHARS,
    Separator,
    _is_ascii_ws,
    _is_gap_char,
    _is_invisible_char,
    _is_url_reference,
    _scan_wrapper,
)


def _is_secret_name(token: str, quiet: str | None) -> bool:
    if quiet is not None:
        return True
    return is_secret_name(token)


class SpanKind(StrEnum):
    """The lexical kind of one span in the whole-text scan."""

    GAP = "gap"
    TOKEN = "token"
    QUOTE = "quote"
    CONTAINER = "container"
    SEPARATOR = "separator"
    NAME = "name"
    VALUE = "value"
    ASSIGNMENT = "assignment"


@dataclass(frozen=True, slots=True)
class Span:
    """One typed span: kind, source text, and [start, end) positions."""

    kind: SpanKind
    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class QuoteSpan:
    """One quoted wrapper span: the quoted text and its [start, end) positions."""

    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ContainerSpan:
    """One container wrapper span: the wrapped text and its [start, end) positions."""

    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class SeparatorSpan:
    """One separator run span: the separator text and its [start, end) positions."""

    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class NameSpan:
    """One assignment name span: the name text and its [start, end) positions."""

    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ValueSpan:
    """One assignment value span: the value text and its [start, end) positions."""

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
    separator: Separator | None
    in_container: bool
    is_quoted: bool
    quiet_prefix: str | None
    container_end: int | None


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
        self._quote_spans: list[QuoteSpan] = []
        self._container_spans: list[ContainerSpan] = []
        self._separator_spans: list[SeparatorSpan] = []
        self._name_spans: list[NameSpan] = []
        self._value_spans: list[ValueSpan] = []
        self._spans, self._assignments = self._scan(text, 0, len(text), None)

    @property
    def spans(self) -> list[Span]:
        return self._spans

    @property
    def assignments(self) -> list[AssignmentSpan]:
        return self._assignments

    @property
    def quote_spans(self) -> list[QuoteSpan]:
        return self._quote_spans

    @property
    def container_spans(self) -> list[ContainerSpan]:
        return self._container_spans

    @property
    def separator_spans(self) -> list[SeparatorSpan]:
        return self._separator_spans

    @property
    def name_spans(self) -> list[NameSpan]:
        return self._name_spans

    @property
    def value_spans(self) -> list[ValueSpan]:
        return self._value_spans

    # -- one level scan ----------------------------------------------

    def _scan(self, text: str, base: int, limit: int, container_end: int | None):
        """Scan ``text[base:limit]`` at one level.

        Returns the flat typed spans and the assignments found at this and any
        nested level (positions are absolute in the original text).
        """
        spans: list[Span] = []
        assignments: list[AssignmentSpan] = []
        index = base
        # A quiet URL token that was just kept shields the following ``=``/``:``
        # separator from being skipped, so ``https://e.test/token = "VALUE ONE"
        # next`` stays byte-identical instead of losing its separator.
        prev_was_quiet_url = False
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
                end = _scan_wrapper(text, index, limit, opener)
                kind = SpanKind.CONTAINER if opener.kind in _CONTAINER_KINDS else SpanKind.QUOTE
                spans.append(Span(kind, text[index:end], index, end))
                if opener.kind in _CONTAINER_KINDS:
                    self._container_spans.append(ContainerSpan(text[index:end], index, end))
                else:
                    self._quote_spans.append(QuoteSpan(text[index:end], index, end))
                inner = text[index + 1 : end - 1] if end - index > 2 else ""
                quiet = self._quiet_prefix(text, index)
                sep_start, sep_end, sep_kind = self._next_separator(text, end, limit)
                if sep_start is not None and _is_secret_name(inner, quiet):
                    # A URL reference inside a wrapper is quiet, not a secret name.
                    if _is_url_reference(inner):
                        index = end
                        continue
                    value_start, value_end = self._value_span(text, sep_end, limit)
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
                    self._name_spans.append(NameSpan(inner, index + 1, end - 1))
                    if value_start is not None:
                        self._value_spans.append(
                            ValueSpan(text[value_start:value_end], value_start, value_end)
                        )
                # Recurse into the wrapper interior for nested assignments.
                # Quote interiors are only scanned when already inside a container,
                # so that a quoted key like "token=SECRET" at top level is left to
                # whole-token pair-secret handling rather than producing a bogus
                # assignment from the separator inside the quote.
                if end - index > 2 and (opener.kind in _CONTAINER_KINDS or container_end is not None):
                    _, inner = self._scan(
                        text,
                        index + 1,
                        end - 1,
                        end if opener.kind in _CONTAINER_KINDS else container_end,
                    )
                    assignments.extend(inner)
                index = end
                continue
            if char in _BY_CLOSER or (char in _SEPARATOR_CHARS and not prev_was_quiet_url):
                index += 1
                continue
            end = index
            stoppers = frozenset(_BY_OPENER) | frozenset(_BY_CLOSER) | _SEPARATOR_CHARS | _ASCII_WS
            while end < limit and text[end] not in stoppers:
                end += 1
            token = text[index:end]
            spans.append(Span(SpanKind.TOKEN, token, index, end))
            # URL references are never assignment names: the scheme colon and the
            # rest of the reference stay one quiet token instead of being split.
            if not isinstance(parse_reference(token, allow_bare=False), RefusedReference):
                prev_was_quiet_url = True
                index = end
                continue
            prev_was_quiet_url = False
            quiet = self._quiet_prefix(text, index)
            sep_start, sep_end, sep_kind = self._next_separator(text, end, limit)
            if sep_start is not None:
                value_start, value_end = self._value_span(text, sep_end, limit)
                value_text = text[value_start:value_end] if value_start is not None else ""
                # A quiet-exception prefix (``ValueError:``) suppresses name
                # classification: the name is secret-equivalent and the whole
                # pair is masked as a quiet pair. Otherwise a secret name creates
                # an assignment, and a non-secret name only does so when the value
                # is itself a (non-URL) secret. URL values are owned by the URL
                # door, not by this check.
                if quiet is not None:
                    make_assignment = _is_secret_name(token, quiet)
                else:
                    value_is_secret = (
                        value_start is not None
                        and not _is_url_reference(value_text)
                        and is_secret_name(value_text)
                    )
                    make_assignment = _is_secret_name(token, quiet) or value_is_secret
                if make_assignment:
                    is_quoted = value_start is not None and text[value_start] in _BY_OPENER
                    assignments.append(
                        AssignmentSpan(
                            name=token,
                            value=value_text,
                            name_start=index,
                            name_end=end,
                            value_start=value_start,
                            value_end=value_end,
                            separator=sep_kind,
                            in_container=container_end is not None,
                            is_quoted=is_quoted,
                            quiet_prefix=quiet,
                            container_end=container_end,
                        )
                    )
                    self._name_spans.append(NameSpan(token, index, end))
                    if value_start is not None:
                        self._value_spans.append(ValueSpan(value_text, value_start, value_end))
            prev_was_quiet_url = False
            index = sep_end if sep_start is not None else end
        return spans, assignments

    def _next_separator(self, text: str, start: int, limit: int):
        """The first top-level separator run at or after ``start`` within limit.

        Stops at a record break (``\\n``/``\\r``) so a newline before a separator
        leaves the name unassigned, and absorbs invisible whitespace. Returns
        ``(sep_start, sep_end, kind)`` or ``(None, None, None)``.
        """
        index = start
        while index < limit and (
            text[index] in " \t" or (_is_invisible_char(text[index]) and text[index] not in "\n\r")
        ):
            index += 1
        if index >= limit or text[index] in "\n\r" or text[index] not in _SEPARATOR_CHARS:
            return None, None, None
        sep_start = index
        has_colon = False
        while index < limit and text[index] in _SEPARATOR_CHARS:
            if text[index] == ":":
                has_colon = True
            index += 1
        sep_end = index
        from safe_url.text_delimiters import Separator

        kind = Separator.COLON if has_colon else Separator.EQUALS
        self._separator_spans.append(SeparatorSpan(text[sep_start:sep_end], sep_start, sep_end))
        return sep_start, sep_end, kind

    def _value_span(self, text: str, start: int, limit: int):
        """Locate the value span after a separator, absorbing wrappers.

        Stops at a record break (``\\n``/``\\r``) so an empty value before a
        newline stays an open pair whose trailing bytes are preserved.
        """
        index = start
        while index < limit and (
            text[index] in " \t" or (_is_invisible_char(text[index]) and text[index] not in "\n\r")
        ):
            index += 1
        if index >= limit or text[index] in "\n\r":
            return None, None
        char = text[index]
        if char in _BY_OPENER:
            end = _scan_wrapper(text, index, limit, _BY_OPENER[char])
            return index, end
        if char in _BY_CLOSER or char in _SEPARATOR_CHARS or _is_ascii_ws(char):
            return index, index
        end = index
        # Angle brackets are consumed as part of a value (e.g. ``token=SECRET<``)
        # rather than stopping it, so they are not value span stoppers here.
        stoppers = (
            (frozenset(_BY_OPENER) - {"<", ">"})
            | (frozenset(_BY_CLOSER) - {">", "<"})
            | _SEPARATOR_CHARS
            | _ASCII_WS
        )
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
        import builtins

        candidate = getattr(builtins, name, None)
        return isinstance(candidate, type) and issubclass(candidate, BaseException)
