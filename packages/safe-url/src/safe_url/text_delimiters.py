"""Typed delimiter roster, linear scan state and wrapper peeling for text redaction."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum, auto
from types import MappingProxyType

__all__ = ["DELIMITERS", "Delimiter", "QuoteMode", "Separator", "WrapperKind"]

_SEPARATOR_CHARS = frozenset("=:")
_SENTENCE_MARKS = frozenset(".,!?")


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
_NON_STACK_SPECIAL_CHARS = frozenset(
    char for row in DELIMITERS if row.quote_mode is not QuoteMode.STACK for char in (row.opener, row.closer)
) | {"\\"}
_FLATTEN_ROUNDS = len({row.kind for row in DELIMITERS if row.quote_mode is not QuoteMode.STACK}) + 1


class _ScanCompleteness(StrEnum):
    COMPLETE = auto()
    AMBIGUOUS = auto()
    UNCLOSED = auto()


class _CompletenessOutcome:
    __slots__ = ()
    completeness: _ScanCompleteness
    complete = property(lambda self: self.completeness is _ScanCompleteness.COMPLETE)


@dataclass(frozen=True, slots=True)
class _DelimiterPairs(_CompletenessOutcome):
    pairs: Mapping[int, int]
    completeness: _ScanCompleteness


@dataclass(frozen=True, slots=True)
class _SeparatorRuns(_CompletenessOutcome):
    runs: tuple[tuple[int, int, Separator], ...]
    completeness: _ScanCompleteness


@dataclass(frozen=True, slots=True)
class _FlattenResult(_CompletenessOutcome):
    text: str
    completeness: _ScanCompleteness


@dataclass(frozen=True, slots=True)
class _NormalizedText(_CompletenessOutcome):
    text: str
    wrapped: str
    completeness: _ScanCompleteness


def _scan_completeness(scan: _DelimiterScan) -> _ScanCompleteness:
    """The typed completeness of one finished scan state."""
    if scan.ambiguous:
        return _ScanCompleteness.AMBIGUOUS
    if scan.stack or scan.pending_quote is not None:
        return _ScanCompleteness.UNCLOSED
    return _ScanCompleteness.COMPLETE


class _DelimiterScan:
    __slots__ = ("ambiguous", "escaped", "pending_quote", "stack")

    def __init__(
        self,
        stack: list[Delimiter] | None = None,
        escaped: bool = False,
        pending_quote: Delimiter | None = None,
        ambiguous: bool = False,
    ) -> None:
        self.stack: list[Delimiter] = [] if stack is None else stack
        self.escaped = escaped
        self.pending_quote = pending_quote
        self.ambiguous = ambiguous

    def advance(self, char: str) -> tuple[int, bool, bool]:
        if self.ambiguous:
            return 0, False, False
        popped = 0
        pending = self.pending_quote
        if pending is not None:
            if char == pending.closer:
                self.escaped = False
                self.pending_quote = None
                return 0, False, False
            if self.stack:
                self.stack.pop()
            popped = 1
            self.escaped = False
            self.pending_quote = None
        if self.escaped:
            self.escaped = False
            return popped, False, False
        if not self.stack or self.stack[-1].quote_mode is QuoteMode.STACK:
            if (opener := _BY_OPENER.get(char)) is not None:
                self.stack.append(opener)
                return popped, True, False
            if not self.stack:
                return popped, False, False
            top = self.stack[-1]
            if (closer := _BY_CLOSER.get(char)) is not None:
                if top.kind is closer.kind and char == top.closer:
                    self.stack.pop()
                    return popped + 1, False, True
                self.ambiguous = True
            return popped, False, False
        top = self.stack[-1]
        if char == top.closer:
            if top.quote_mode is QuoteMode.BACKSLASH_DOUBLE:
                self.pending_quote = top
                return popped, False, False
            self.stack.pop()
            return popped + 1, False, True
        if char == "\\":
            self.escaped = True
        return popped, False, False

    def finish(self) -> bool:
        pending = self.pending_quote
        if pending is None:
            return False
        if self.ambiguous or not self.stack or self.stack[-1] is not pending:
            self.pending_quote = None
            self.ambiguous = True
            return False
        self.stack.pop()
        self.pending_quote = None
        return True


def _is_invisible_char(char: str) -> bool:
    code = ord(char)
    if code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F:
        return True
    return not char.isascii() and (char.isspace() or unicodedata.category(char)[0] in {"Z", "C", "M"})


def _trim_invisible(text: str, *, right: bool = True) -> str:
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


def _special_events(text: str, scan: _DelimiterScan) -> Iterator[tuple[int, int, bool, bool]]:
    for index, char in enumerate(text):
        if char not in _SPECIAL_CHARS and not scan.escaped and scan.pending_quote is None:
            continue
        popped, pushed, popped_here = scan.advance(char)
        yield index, popped, pushed, popped_here


def _feed_into(scan: _DelimiterScan, text: str) -> int | None:
    closed_at: int | None = None
    for index, popped, _pushed, popped_here in _special_events(text, scan):
        if scan.ambiguous:
            break
        if popped and not scan.stack and closed_at is None:
            closed_at = index if popped_here else index - 1
    if not scan.ambiguous and scan.finish() and not scan.stack and closed_at is None:
        closed_at = len(text) - 1
    return closed_at


def _feed_delimiters(scan: _DelimiterScan, text: str) -> tuple[_DelimiterScan, int | None]:
    next_scan = _DelimiterScan(scan.stack.copy(), scan.escaped, scan.pending_quote, scan.ambiguous)
    closed_at = _feed_into(next_scan, text)
    return next_scan, closed_at


def _delimiter_pairs(text: str) -> _DelimiterPairs:
    if not _NON_STACK_SPECIAL_CHARS.intersection(text):
        stack: list[int] = []
        fast_pairs: dict[int, int] = {}
        for index, char in enumerate(text):
            if char in _BY_OPENER:
                stack.append(index)
                continue
            if (closer := _BY_CLOSER.get(char)) is not None and stack:
                open_index = stack.pop()
                if _BY_OPENER[text[open_index]].kind is not closer.kind:
                    return _DelimiterPairs(MappingProxyType({}), _ScanCompleteness.AMBIGUOUS)
                fast_pairs[open_index] = index
        if stack:
            return _DelimiterPairs(MappingProxyType({}), _ScanCompleteness.UNCLOSED)
        return _DelimiterPairs(MappingProxyType(fast_pairs), _ScanCompleteness.COMPLETE)
    scan = _DelimiterScan()
    opens: list[int] = []
    pairs: dict[int, int] = {}
    for index, popped, pushed, popped_here in _special_events(text, scan):
        if scan.ambiguous:
            return _DelimiterPairs(MappingProxyType({}), _ScanCompleteness.AMBIGUOUS)
        for pop_order in range(popped):
            if not opens:
                return _DelimiterPairs(MappingProxyType({}), _ScanCompleteness.AMBIGUOUS)
            open_index = opens.pop()
            if popped > 1 and pop_order == 0:
                pairs[open_index] = index - 1
            else:
                pairs[open_index] = index if popped_here else index - 1
        if pushed:
            opens.append(index)
    finished = scan.finish()
    status = _scan_completeness(scan)
    if status is not _ScanCompleteness.COMPLETE:
        return _DelimiterPairs(MappingProxyType({}), status)
    if finished and opens:
        open_index = opens.pop()
        pairs[open_index] = len(text) - 1
    if opens or scan.stack:
        return _DelimiterPairs(MappingProxyType({}), _ScanCompleteness.UNCLOSED)
    return _DelimiterPairs(MappingProxyType(pairs), _ScanCompleteness.COMPLETE)


class _DelimiterIndex:
    __slots__ = ("pairs", "completeness", "_alive", "_head", "_next", "_prev", "_tail", "text")

    def __init__(self, text: str) -> None:
        self.text = text
        length = len(text)
        found = _delimiter_pairs(text)
        self.pairs = found.pairs
        self.completeness = found.completeness
        self._next = list(range(1, length)) + [-1] if length else []
        self._prev = [-1] + list(range(0, length - 1)) if length else []
        self._alive = [True] * length
        self._head = 0 if length else -1
        self._tail = length - 1 if length else -1

    def _unlink(self, index: int) -> None:
        previous = self._prev[index]
        following = self._next[index]
        if previous >= 0:
            self._next[previous] = following
        else:
            self._head = following
        if following >= 0:
            self._prev[following] = previous
        else:
            self._tail = previous
        self._alive[index] = False

    def trim_edges(self) -> None:
        if self.text.isascii() and self.text.isprintable():
            return
        while self._head >= 0 and _is_invisible_char(self.text[self._head]):
            self._unlink(self._head)
        while self._tail >= 0 and _is_invisible_char(self.text[self._tail]):
            self._unlink(self._tail)

    def peel_outer(self) -> bool:
        head = self._head
        if (
            self.completeness is not _ScanCompleteness.COMPLETE
            or head < 0
            or _BY_OPENER.get(self.text[head]) is None
        ):
            return False
        close = self.pairs.get(head)
        if close is None or not self._alive[close]:
            return False
        self._unlink(head)
        self._unlink(close)
        self.trim_edges()
        return True

    def render(self) -> str:
        if self._head < 0:
            return ""
        if self._head == 0 and self._tail == len(self.text) - 1:
            return self.text
        chars: list[str] = []
        index = self._head
        while index >= 0:
            chars.append(self.text[index])
            index = self._next[index]
        return "".join(chars)


def _flatten_delimiters(text: str) -> _FlattenResult:
    current = text
    for _ in range(_FLATTEN_ROUNDS):
        if not _DELIMITER_CHARS.intersection(current):
            return _FlattenResult(current, _ScanCompleteness.COMPLETE)
        pairs = _delimiter_pairs(current)
        if not pairs.complete:
            return _FlattenResult("", pairs.completeness)
        if not pairs.pairs:
            return _FlattenResult(current, _ScanCompleteness.COMPLETE)
        removed = set(pairs.pairs) | set(pairs.pairs.values())
        current = "".join(char for index, char in enumerate(current) if index not in removed)
    if _DELIMITER_CHARS.intersection(current):
        return _FlattenResult("", _ScanCompleteness.AMBIGUOUS)
    return _FlattenResult(current, _ScanCompleteness.COMPLETE)


def _normalize_and_wrap(token: str) -> _NormalizedText:
    if token.isascii() and token.isprintable() and not _DELIMITER_CHARS.intersection(token):
        return _NormalizedText(token, token, _ScanCompleteness.COMPLETE)
    index = _DelimiterIndex(token)
    if index.completeness is not _ScanCompleteness.COMPLETE:
        trimmed = _trim_invisible(token)
        return _NormalizedText(trimmed, trimmed, index.completeness)
    index.trim_edges()
    while index.peel_outer():
        pass
    wrapped = index.render()
    return _NormalizedText(wrapped, wrapped, _ScanCompleteness.COMPLETE)


def _consume_separator_run(
    text: str, index: int, length: int, scan: _DelimiterScan | None = None
) -> tuple[int, Separator]:
    has_colon = False
    while index < length and text[index] in _SEPARATOR_CHARS:
        if text[index] == ":":
            has_colon = True
        if scan is not None:
            scan.advance(text[index])
        index += 1
    return index, Separator.COLON if has_colon else Separator.EQUALS


def _separator_at_top_level(scan: _DelimiterScan, char: str) -> bool:
    if scan.ambiguous or scan.escaped:
        return False
    if scan.pending_quote is not None:
        return len(scan.stack) == 1
    return not scan.stack


def _top_level_separator_runs(text: str) -> _SeparatorRuns:
    if not _DELIMITER_CHARS.intersection(text):
        if not _SEPARATOR_CHARS.intersection(text):
            return _SeparatorRuns((), _ScanCompleteness.COMPLETE)
        runs: list[tuple[int, int, Separator]] = []
        index = 0
        length = len(text)
        while index < length:
            positions = [pos for pos in (text.find("=", index), text.find(":", index)) if pos >= 0]
            if not positions:
                break
            start = min(positions)
            index, separator = _consume_separator_run(text, start, length)
            runs.append((start, index, separator))
        return _SeparatorRuns(tuple(runs), _ScanCompleteness.COMPLETE)
    if not _NON_STACK_SPECIAL_CHARS.intersection(text):
        stack: list[Delimiter] = []
        fast_runs: list[tuple[int, int, Separator]] = []
        index = 0
        length = len(text)
        while index < length:
            char = text[index]
            if not stack and char in _SEPARATOR_CHARS:
                start = index
                index, separator = _consume_separator_run(text, index, length)
                fast_runs.append((start, index, separator))
                continue
            if (opener := _BY_OPENER.get(char)) is not None:
                stack.append(opener)
            elif (closer := _BY_CLOSER.get(char)) is not None and stack:
                if stack.pop().kind is not closer.kind:
                    return _SeparatorRuns((), _ScanCompleteness.AMBIGUOUS)
            index += 1
        if stack:
            return _SeparatorRuns((), _ScanCompleteness.UNCLOSED)
        return _SeparatorRuns(tuple(fast_runs), _ScanCompleteness.COMPLETE)
    scan = _DelimiterScan()
    runs = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in _SEPARATOR_CHARS and _separator_at_top_level(scan, char):
            start = index
            index, separator = _consume_separator_run(text, index, length, scan)
            runs.append((start, index, separator))
            continue
        if char in _SPECIAL_CHARS or scan.escaped or scan.pending_quote is not None:
            scan.advance(char)
            if scan.ambiguous:
                return _SeparatorRuns((), _ScanCompleteness.AMBIGUOUS)
        index += 1
    scan.finish()
    status = _scan_completeness(scan)
    if status is not _ScanCompleteness.COMPLETE:
        return _SeparatorRuns((), status)
    return _SeparatorRuns(tuple(runs), _ScanCompleteness.COMPLETE)
