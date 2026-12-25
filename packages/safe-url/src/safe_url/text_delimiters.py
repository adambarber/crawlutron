"""Typed delimiter roster, linear scan state and wrapper peeling for text redaction."""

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
_QUOTE_SPECIAL_CHARS = frozenset(
    char for row in DELIMITERS if row.quote_mode is not QuoteMode.STACK for char in (row.opener, row.closer)
) | {"\\"}
_CONTAINER_KINDS = frozenset({WrapperKind.PAREN, WrapperKind.BRACKET, WrapperKind.BRACE})


class _DelimiterScan:
    """Mutable bounded scan state: open stack, escape, pending quote, ambiguity."""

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

    def clone(self) -> _DelimiterScan:
        """A snapshot copy of this scan state."""
        return _DelimiterScan(self.stack.copy(), self.escaped, self.pending_quote, self.ambiguous)

    def advance(self, char: str) -> tuple[int, bool, bool]:
        """Feed one character; report pop count, push flag, and whether this char closed."""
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
        if not self.stack:
            opener = _BY_OPENER.get(char)
            if opener is not None:
                self.stack.append(opener)
                return popped, True, False
            return popped, False, False
        top = self.stack[-1]
        if top.quote_mode is not QuoteMode.STACK:
            if char == "\\":
                self.escaped = True
                return popped, False, False
            if char == top.closer:
                if top.quote_mode is QuoteMode.BACKSLASH_DOUBLE:
                    self.pending_quote = top
                    return popped, False, False
                self.stack.pop()
                return popped + 1, False, True
            return popped, False, False
        opener = _BY_OPENER.get(char)
        if opener is not None:
            self.stack.append(opener)
            return popped, True, False
        closer = _BY_CLOSER.get(char)
        if closer is not None:
            if top.kind is closer.kind and char == top.closer:
                self.stack.pop()
                return popped + 1, False, True
            self.ambiguous = True
        return popped, False, False

    def finish(self) -> bool:
        """Resolve a pending quote at a chunk boundary; report whether it closed one."""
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
    if char.isascii():
        return False
    return char.isspace() or unicodedata.category(char)[0] in {"Z", "C", "M"}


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


def _special_events(text: str, scan: _DelimiterScan) -> Iterator[tuple[int, int, bool, bool]]:
    """Yield one processed special character's index, pop count, push, and close flags."""
    for index, char in enumerate(text):
        if char not in _SPECIAL_CHARS and not scan.escaped and scan.pending_quote is None:
            continue
        popped, pushed, popped_here = scan.advance(char)
        yield index, popped, pushed, popped_here


def _feed_into(scan: _DelimiterScan, text: str) -> int | None:
    """Feed one chunk into ``scan``; report the first full-stack closure index."""
    closed_at: int | None = None
    for index, popped, _pushed, popped_here in _special_events(text, scan):
        if scan.ambiguous:
            break
        if popped and not scan.stack and closed_at is None:
            closed_at = index if popped_here else index - 1
    if not scan.ambiguous and scan.pending_quote is not None:
        if scan.finish() and not scan.stack and closed_at is None:
            closed_at = len(text) - 1
    return closed_at


def _feed_delimiters(scan: _DelimiterScan, text: str) -> tuple[_DelimiterScan, int | None]:
    """Scan one chunk from a cloned carried state; report first full-stack closure."""
    next_scan = scan.clone()
    closed_at = _feed_into(next_scan, text)
    return next_scan, closed_at


def _scan_delimiters(text: str, scan: _DelimiterScan | None = None) -> _DelimiterScan:
    """Scan a complete chunk from an optional carried state."""
    next_scan = _DelimiterScan() if scan is None else scan.clone()
    _feed_into(next_scan, text)
    return next_scan


def _delimiter_pairs(text: str) -> dict[int, int]:
    """Matched opener-to-closer indices in one linear pass; empty on ambiguity."""
    scan = _DelimiterScan()
    opens: list[int] = []
    pairs: dict[int, int] = {}
    for index, popped, pushed, popped_here in _special_events(text, scan):
        if scan.ambiguous:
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
    if scan.pending_quote is not None:
        finished = scan.finish()
    if scan.ambiguous:
        return {}
    if finished and opens:
        open_index = opens.pop()
        pairs[open_index] = len(text) - 1
    return pairs


class _DelimiterIndex:
    """One linear delimiter index whose ordered wrapper peeling stays O(1) per layer."""

    __slots__ = ("pairs", "_alive", "_head", "_next", "_prev", "_tail", "text")

    def __init__(self, text: str) -> None:
        self.text = text
        length = len(text)
        self.pairs = _delimiter_pairs(text)
        if length:
            self._next = list(range(1, length)) + [-1]
            self._prev = [-1] + list(range(0, length - 1))
        else:
            self._next = []
            self._prev = []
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
        """Remove invisible characters at the linked list's visible edges."""
        if self.text.isascii() and self.text.isprintable():
            return
        while self._head >= 0 and _is_invisible_char(self.text[self._head]):
            self._unlink(self._head)
        while self._tail >= 0 and _is_invisible_char(self.text[self._tail]):
            self._unlink(self._tail)

    def peel_outer(self) -> bool:
        """Remove the first visible matched wrapper pair, if one remains."""
        head = self._head
        if head < 0 or _BY_OPENER.get(self.text[head]) is None:
            return False
        close = self.pairs.get(head)
        if close is None or not self._alive[close]:
            return False
        self._unlink(head)
        self._unlink(close)
        self.trim_edges()
        return True

    def strip_leading_container(self) -> bool:
        """Remove one unmatched leading JSON/repr container opener, if present."""
        head = self._head
        if head < 0:
            return False
        delimiter = _BY_OPENER.get(self.text[head])
        if delimiter is None or delimiter.kind not in _CONTAINER_KINDS:
            return False
        self._unlink(head)
        self.trim_edges()
        return True

    def render(self) -> str:
        """The surviving characters in original order."""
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


def _strip_outer_wrappers(text: str) -> str:
    """Remove repeated matched outer delimiter wrappers, preserving trailing text."""
    if text.isascii() and text.isprintable() and not _DELIMITER_CHARS.intersection(text):
        return text
    index = _DelimiterIndex(text)
    index.trim_edges()
    while index.peel_outer():
        pass
    return index.render()


def _normalize_and_wrap(token: str) -> tuple[str, str]:
    """One index pass returning normalized assignment text and outer-wrapper-stripped text."""
    if token.isascii() and token.isprintable() and not _DELIMITER_CHARS.intersection(token):
        return token, token
    index = _DelimiterIndex(token)
    index.trim_edges()
    while index.peel_outer():
        pass
    wrapped = index.render()
    while True:
        while index.peel_outer():
            pass
        if not index.strip_leading_container():
            break
    return index.render(), wrapped


def _normalize_assignment_text(token: str) -> str:
    """Trim invisible edges, then strip matched wrappers and unmatched container openers."""
    return _normalize_and_wrap(token)[0]


def _separator_at_top_level(scan: _DelimiterScan, char: str) -> bool:
    """Whether a separator character sits outside every open quote or wrapper span."""
    if scan.ambiguous or scan.escaped:
        return False
    if scan.pending_quote is not None:
        if char == scan.pending_quote.closer:
            return False
        return len(scan.stack) == 1
    return not scan.stack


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


def _consume_separator_run(
    text: str, index: int, length: int, scan: _DelimiterScan | None = None
) -> tuple[int, Separator]:
    """Consume one contiguous separator run and report its end and typed kind."""
    has_colon = False
    while index < length and text[index] in _SEPARATOR_CHARS:
        if text[index] == ":":
            has_colon = True
        if scan is not None:
            scan.advance(text[index])
        index += 1
    return index, Separator.COLON if has_colon else Separator.EQUALS


def _top_level_separator_runs(text: str) -> tuple[tuple[int, int, Separator], ...]:
    """Top-level separator runs outside quote and wrapper spans, in written order."""
    if not _SEPARATOR_CHARS.intersection(text):
        return ()
    if not _DELIMITER_CHARS.intersection(text):
        return _plain_separator_runs(text)
    scan = _DelimiterScan()
    runs: list[tuple[int, int, Separator]] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char not in _TOP_SPECIAL_CHARS and not scan.escaped and scan.pending_quote is None:
            index += 1
            continue
        if char in _SEPARATOR_CHARS and _separator_at_top_level(scan, char):
            start = index
            index, separator = _consume_separator_run(text, index, length, scan)
            runs.append((start, index, separator))
            continue
        scan.advance(char)
        if scan.ambiguous:
            return tuple(runs)
        index += 1
    return tuple(runs)
