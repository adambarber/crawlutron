"""Typed delimiter roster, scan state, wrapper stripping, and pair key helpers."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum, auto
from types import MappingProxyType

__all__ = ["DELIMITERS", "Delimiter", "QuoteMode", "Separator", "WrapperKind"]

_SEPARATOR_CHARS = frozenset("=:")
_SENTENCE_MARKS = frozenset(".,;:!?")


class Separator(StrEnum):
    """The separator spelling a token or wrapper carries."""

    EQUALS = auto()
    COLON = auto()


class WrapperKind(StrEnum):
    """Every printable delimiter wrapper recognised in text redaction."""

    DOUBLE_QUOTE = auto()
    SINGLE_QUOTE = auto()
    BACKTICK = auto()
    PAREN = auto()
    BRACKET = auto()
    BRACE = auto()
    ANGLE = auto()
    CURLY_DOUBLE = auto()
    CURLY_SINGLE = auto()
    GUILLEMET = auto()
    SINGLE_GUILLEMET = auto()
    CORNER = auto()
    WHITE_CORNER = auto()
    ANGLE_BRACKET = auto()
    DOUBLE_ANGLE_BRACKET = auto()
    LENTICULAR = auto()
    FULLWIDTH_PAREN = auto()
    FULLWIDTH_BRACKET = auto()
    FULLWIDTH_BRACE = auto()


class QuoteMode(StrEnum):
    """How an opened delimiter closes and how escapes interact inside it."""

    BACKSLASH_DOUBLE = auto()
    BACKSLASH = auto()
    STACK = auto()


@dataclass(frozen=True, slots=True)
class Delimiter:
    """One printable wrapper row: kind, opened and closed spellings, and quote mode."""

    kind: WrapperKind
    opener: str
    closer: str
    quote_mode: QuoteMode


DELIMITERS: tuple[Delimiter, ...] = (
    Delimiter(WrapperKind.DOUBLE_QUOTE, '"', '"', QuoteMode.BACKSLASH_DOUBLE),
    Delimiter(WrapperKind.SINGLE_QUOTE, "'", "'", QuoteMode.BACKSLASH_DOUBLE),
    Delimiter(WrapperKind.BACKTICK, "`", "`", QuoteMode.BACKSLASH),
    Delimiter(WrapperKind.PAREN, "(", ")", QuoteMode.STACK),
    Delimiter(WrapperKind.BRACKET, "[", "]", QuoteMode.STACK),
    Delimiter(WrapperKind.BRACE, "{", "}", QuoteMode.STACK),
    Delimiter(WrapperKind.ANGLE, "<", ">", QuoteMode.STACK),
    Delimiter(WrapperKind.CURLY_DOUBLE, "\u201c", "\u201d", QuoteMode.STACK),
    Delimiter(WrapperKind.CURLY_SINGLE, "\u2018", "\u2019", QuoteMode.STACK),
    Delimiter(WrapperKind.GUILLEMET, "\u00ab", "\u00bb", QuoteMode.STACK),
    Delimiter(WrapperKind.SINGLE_GUILLEMET, "\u2039", "\u203a", QuoteMode.STACK),
    Delimiter(WrapperKind.CORNER, "\u300c", "\u300d", QuoteMode.STACK),
    Delimiter(WrapperKind.WHITE_CORNER, "\u300e", "\u300f", QuoteMode.STACK),
    Delimiter(WrapperKind.ANGLE_BRACKET, "\u3008", "\u3009", QuoteMode.STACK),
    Delimiter(WrapperKind.DOUBLE_ANGLE_BRACKET, "\u300a", "\u300b", QuoteMode.STACK),
    Delimiter(WrapperKind.LENTICULAR, "\u3010", "\u3011", QuoteMode.STACK),
    Delimiter(WrapperKind.FULLWIDTH_PAREN, "\uff08", "\uff09", QuoteMode.STACK),
    Delimiter(WrapperKind.FULLWIDTH_BRACKET, "\uff3b", "\uff3d", QuoteMode.STACK),
    Delimiter(WrapperKind.FULLWIDTH_BRACE, "\uff5b", "\uff5d", QuoteMode.STACK),
)

_BY_OPENER = MappingProxyType({row.opener: row for row in DELIMITERS})
_BY_CLOSER = MappingProxyType({row.closer: row for row in DELIMITERS})
_DELIMITER_CHARS = frozenset(_BY_OPENER) | frozenset(_BY_CLOSER)
_SPECIAL_CHARS = _DELIMITER_CHARS | {"\\"}
_TOP_SPECIAL_CHARS = _SPECIAL_CHARS | _SEPARATOR_CHARS
_CONTAINER_KINDS = frozenset({WrapperKind.PAREN, WrapperKind.BRACKET, WrapperKind.BRACE})
_CONTAINER_OPENERS = frozenset(
    delimiter.opener for delimiter in DELIMITERS if delimiter.kind in _CONTAINER_KINDS
)


@dataclass(frozen=True, slots=True)
class _DelimiterState:
    """Bounded delimiter scan state: open stack, escape, pending quote, mismatch flag."""

    stack: tuple[Delimiter, ...] = ()
    escaped: bool = False
    pending_quote: Delimiter | None = None
    ambiguous: bool = False


def _is_invisible_char(char: str) -> bool:
    code = ord(char)
    if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
        return True
    if char.isascii():
        return False
    return char.isspace() or unicodedata.category(char)[0] in {"Z", "C", "M"}


def _first_visible(text: str, start: int) -> int:
    if text.isascii() and text.isprintable():
        return min(start, len(text))
    index = start
    while index < len(text) and _is_invisible_char(text[index]):
        index += 1
    return index


def _trim_invisible(text: str, *, right: bool = True) -> str:
    """Strip invisible edge characters without a per-step slice copy."""
    if text.isascii() and text.isprintable():
        return text
    start = 0
    end = len(text)
    while start < end and _is_invisible_char(text[start]):
        start += 1
    if right:
        while end > start and _is_invisible_char(text[end - 1]):
            end -= 1
    return text[start:end]


def _advance(state: _DelimiterState, char: str) -> tuple[_DelimiterState, int, bool, bool]:
    """Feed one character; report pop count, push flag, and whether this char closed."""
    if state.ambiguous:
        return state, 0, False, False
    stack = state.stack
    popped = 0
    pending = state.pending_quote
    if pending is not None:
        if char == pending.closer:
            return _DelimiterState(stack, False, None, False), 0, False, False
        stack = stack[:-1]
        popped = 1
        state = _DelimiterState(stack, False, None, False)
    if state.escaped:
        return _DelimiterState(stack, False, None, False), popped, False, False
    if not stack:
        opener = _BY_OPENER.get(char)
        if opener is not None:
            return _DelimiterState((opener,), False, None, False), popped, True, False
        return _DelimiterState((), False, None, False), popped, False, False
    top = stack[-1]
    if top.quote_mode is not QuoteMode.STACK:
        if char == "\\":
            return _DelimiterState(stack, True, None, False), popped, False, False
        if char == top.closer:
            if top.quote_mode is QuoteMode.BACKSLASH_DOUBLE:
                return _DelimiterState(stack, False, top, False), popped, False, False
            return _DelimiterState(stack[:-1], False, None, False), popped + 1, False, True
        return _DelimiterState(stack, False, None, False), popped, False, False
    opener = _BY_OPENER.get(char)
    if opener is not None:
        return _DelimiterState(stack + (opener,), False, None, False), popped, True, False
    closer = _BY_CLOSER.get(char)
    if closer is not None:
        if top.kind is closer.kind and char == top.closer:
            return _DelimiterState(stack[:-1], False, None, False), popped + 1, False, True
        return _DelimiterState(stack, False, None, True), popped, False, False
    return _DelimiterState(stack, False, None, False), popped, False, False


def _finish(state: _DelimiterState) -> tuple[_DelimiterState, bool]:
    """Resolve a pending quote at a chunk boundary; report whether it closed one."""
    pending = state.pending_quote
    if pending is None:
        return state, False
    if state.ambiguous or not state.stack or state.stack[-1] is not pending:
        return _DelimiterState(state.stack, False, None, True), False
    return _DelimiterState(state.stack[:-1], False, None, False), True


def _delimiter_events(
    text: str, state: _DelimiterState
) -> Iterator[tuple[int, _DelimiterState, int, bool, bool]]:
    """Yield special-character transitions carrying the updated state."""
    for index, char in enumerate(text):
        if char not in _SPECIAL_CHARS and not state.escaped and state.pending_quote is None:
            continue
        state, popped, pushed, popped_here = _advance(state, char)
        yield index, state, popped, pushed, popped_here
        if state.ambiguous:
            return


def _feed_delimiters(state: _DelimiterState, text: str) -> tuple[_DelimiterState, int | None]:
    """Scan one chunk from a carried state; report the first full-stack closure index."""
    closed_at: int | None = None
    for index, next_state, popped, _pushed, popped_here in _delimiter_events(text, state):
        state = next_state
        if state.ambiguous:
            break
        if popped and not state.stack and closed_at is None:
            closed_at = index if popped_here else index - 1
    if not state.ambiguous and state.pending_quote is not None:
        state, popped_finish = _finish(state)
        if popped_finish and not state.stack and closed_at is None:
            closed_at = len(text) - 1
    return state, closed_at


def _scan_delimiters(text: str, state: _DelimiterState | None = None) -> _DelimiterState:
    """Scan a complete chunk from an optional carried state."""
    return _feed_delimiters(state or _DelimiterState(), text)[0]


def _delimiter_pairs(text: str) -> dict[int, int]:
    """Matched opener-to-closer indices in one linear pass; empty on ambiguity."""
    state = _DelimiterState()
    opens: list[int] = []
    pairs: dict[int, int] = {}
    for index, next_state, popped, pushed, popped_here in _delimiter_events(text, state):
        state = next_state
        if state.ambiguous:
            return {}
        for pop_order in range(popped):
            if not opens:
                return {}
            open_index = opens.pop()
            if popped > 1 and pop_order == 0:
                pairs[open_index] = index - 1
            else:
                pairs[open_index] = index if popped_here else index - 1
        if pushed:
            opens.append(index)
    finished = False
    if state.pending_quote is not None:
        state, finished = _finish(state)
    if state.ambiguous:
        return {}
    if finished and opens:
        open_index = opens.pop()
        pairs[open_index] = len(text) - 1
    return pairs


def _matched_outer(text: str) -> tuple[int, int] | None:
    """The first visible opener's matching closer index, when balanced."""
    start = _first_visible(text, 0)
    if start >= len(text):
        return None
    delimiter = _BY_OPENER.get(text[start])
    if delimiter is None:
        return None
    pairs = _delimiter_pairs(text)
    close = pairs.get(start)
    if close is None:
        return None
    return start, close


def _strip_outer_wrappers(text: str) -> str:
    """Remove repeated matched outer delimiter wrappers, preserving trailing text."""
    current = _trim_invisible(text, right=True)
    while True:
        matched = _matched_outer(current)
        if matched is None:
            return current
        start, close = matched
        current = _trim_invisible(current[:start] + current[start + 1 : close] + current[close + 1 :])


def _strip_leading_container(text: str) -> str:
    """Remove one unmatched leading JSON/repr container opener if present."""
    if not text:
        return text
    delimiter = _BY_OPENER.get(text[0])
    if delimiter is not None and delimiter.kind in _CONTAINER_KINDS:
        return _trim_invisible(text[1:], right=True)
    return text


def _normalize_assignment_text(token: str) -> str:
    """Trim invisible edges, then strip matched wrappers and unmatched container openers."""
    if token.isascii() and token.isprintable() and not _DELIMITER_CHARS.intersection(token):
        return token
    current = _trim_invisible(token, right=True)
    while True:
        stripped = _strip_outer_wrappers(current)
        if stripped != current:
            current = stripped
            continue
        reduced = _strip_leading_container(current)
        if reduced != current:
            current = reduced
            continue
        return current


def _looks_like_url_reference(text: str) -> bool:
    """Cheap pre-check before invoking the reference parser for scheme-bearing tokens."""
    return "://" in text or text.startswith(("/", "./", "../"))


def _is_url_reference(text: str) -> bool:
    from safe_url._url_syntax import RefusedReference, parse_reference

    return _looks_like_url_reference(text) and not isinstance(
        parse_reference(text, allow_bare=False), RefusedReference
    )


def _separator_at_top_level(state: _DelimiterState, char: str) -> bool:
    """Whether a separator character sits outside every open quote or wrapper span."""
    if state.ambiguous or state.escaped:
        return False
    if state.pending_quote is not None:
        if char == state.pending_quote.closer:
            return False
        return len(state.stack) == 1
    return not state.stack


def _plain_separator_runs(text: str) -> tuple[tuple[int, int, Separator], ...]:
    """Separator runs for text with no delimiter characters; every run is top level."""
    runs: list[tuple[int, int, Separator]] = []
    length = len(text)
    index = 0
    while index < length:
        equal = text.find("=", index)
        colon = text.find(":", index)
        if equal < 0 and colon < 0:
            break
        if equal < 0:
            start = colon
        elif colon < 0:
            start = equal
        else:
            start = equal if equal < colon else colon
        end = start
        has_colon = False
        while end < length and text[end] in _SEPARATOR_CHARS:
            if text[end] == ":":
                has_colon = True
            end += 1
        runs.append((start, end, Separator.COLON if has_colon else Separator.EQUALS))
        index = end
    return tuple(runs)


def _top_level_separator_runs(text: str) -> tuple[tuple[int, int, Separator], ...]:
    """Top-level separator runs outside quote and wrapper spans, in written order."""
    if not _SEPARATOR_CHARS.intersection(text):
        return ()
    if not _DELIMITER_CHARS.intersection(text):
        return _plain_separator_runs(text)
    state = _DelimiterState()
    runs: list[tuple[int, int, Separator]] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char not in _TOP_SPECIAL_CHARS and not state.escaped and state.pending_quote is None:
            index += 1
            continue
        if char in _SEPARATOR_CHARS and _separator_at_top_level(state, char):
            start = index
            has_colon = False
            while index < length and text[index] in _SEPARATOR_CHARS:
                if text[index] == ":":
                    has_colon = True
                state, _popped, _pushed, _here = _advance(state, text[index])
                index += 1
            runs.append((start, index, Separator.COLON if has_colon else Separator.EQUALS))
            continue
        state, _popped, _pushed, _here = _advance(state, char)
        if state.ambiguous:
            return tuple(runs)
        index += 1
    return tuple(runs)


def _trailing_separator(text: str) -> Separator | None:
    """The separator kind of a trailing separator run, or None."""
    trimmed = _trim_invisible(text, right=True)
    if not trimmed or trimmed[-1] not in _SEPARATOR_CHARS:
        return None
    at = len(trimmed) - 1
    has_colon = False
    while at >= 0 and trimmed[at] in _SEPARATOR_CHARS:
        if trimmed[at] == ":":
            has_colon = True
        at -= 1
    return Separator.COLON if has_colon else Separator.EQUALS


def _attached_state(token: str) -> _DelimiterState:
    """Carried delimiter state left open by a leading wrapper or value suffix wrapper."""
    trimmed = _trim_invisible(token, right=True)
    first = _first_visible(trimmed, 0)
    if first < len(trimmed) and _BY_OPENER.get(trimmed[first]) is not None:
        return _scan_delimiters(trimmed)
    at = max(trimmed.rfind("="), trimmed.rfind(":"))
    if at < 0:
        return _DelimiterState()
    suffix = trimmed[at + 1 :]
    suffix_first = _first_visible(suffix, 0)
    if suffix_first >= len(suffix) or _BY_OPENER.get(suffix[suffix_first]) is None:
        return _DelimiterState()
    return _scan_delimiters(suffix)


def _leading_delimiter(token: str) -> Delimiter | None:
    """The delimiter opened by the first visible character of a token."""
    start = _first_visible(token, 0)
    if start >= len(token):
        return None
    return _BY_OPENER.get(token[start])


def _strip_sentence_punctuation(text: str) -> str:
    """Trim trailing sentence punctuation and unmatched delimiter closers."""
    end = len(text)
    while end > 0 and (text[end - 1] in _SENTENCE_MARKS or text[end - 1] in _BY_CLOSER):
        end -= 1
    return text[:end]


def _pair_key_names(piece: str) -> tuple[str, ...]:
    """Names before every separator run in one ampersand field, wrappers stripped."""
    names: list[str] = []
    start = 0
    index = 0
    length = len(piece)
    while index < length:
        equal = piece.find("=", index)
        colon = piece.find(":", index)
        if equal < 0 and colon < 0:
            break
        if equal < 0:
            run_start = colon
        elif colon < 0:
            run_start = equal
        else:
            run_start = equal if equal < colon else colon
        if run_start > start:
            names.append(piece[start:run_start])
        end = run_start
        while end < length and piece[end] in _SEPARATOR_CHARS:
            end += 1
        start = end
        index = end
    return tuple(names)


_ASCII_WS = frozenset(" \t\n\r\f")


def _is_ascii_ws(char: str) -> bool:
    return char in _ASCII_WS


def _is_gap_char(char: str) -> bool:
    return char in _ASCII_WS or _is_invisible_char(char)


def _fail_closed(text: str, index: int, limit: int) -> int:
    """An unmatched / mismatched / unclosed wrapper consumes to record end."""
    while index < limit and text[index] not in "\n\r":
        index += 1
    return index


def _scan_wrapper(text: str, index: int, limit: int, opener) -> int:
    """Scan from an opener at ``index`` to the index after its matching closer,
    absorbing invisible gaps and respecting record breaks; fail closed to record
    end on an unmatched, mismatched, or unclosed wrapper."""
    state = _DelimiterState((opener,))
    index += 1
    while index < limit:
        char = text[index]
        if _is_gap_char(char):
            if char in "\n\r":
                return _fail_closed(text, index, limit)
            index += 1
            continue
        closer = _BY_CLOSER.get(char)
        if closer is not None and closer.kind is opener.kind and char == opener.closer:
            return index + 1
        if opener.quote_mode is not QuoteMode.STACK:
            if char == "\\":
                index += 1
                if index < limit:
                    index += 1
                continue
            if char == opener.closer:
                return index + 1
        state, _closed = _feed_delimiters(state, char)
        if state.ambiguous:
            return _fail_closed(text, index, limit)
        index += 1
    return _fail_closed(text, index, limit)
