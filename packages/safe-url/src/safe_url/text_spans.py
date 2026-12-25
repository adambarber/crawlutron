"""Pure lexical helpers, typed assignment parsing, and record-span boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from itertools import groupby

from safe_url import text_delimiters as _delims
from safe_url._url_syntax import RefusedReference, decode_states, parse_reference
from safe_url.projection import project_url
from safe_url.redaction_outcome import redacted_marker
from safe_url.secret_name_opinion import NameSink, _classify_name, _NameClass
from safe_url.secret_pairs import _flatten_wrappers, tail_pair_name
from safe_url.text_delimiters import (
    _normalize_and_wrap,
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


def _plain_segments(text: str) -> list[_Segment]:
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


_QUOTE_KINDS = frozenset(
    {
        WrapperKind.DOUBLE_QUOTE,
        WrapperKind.SINGLE_QUOTE,
        WrapperKind.BACKTICK,
        WrapperKind.CURLY_DOUBLE,
        WrapperKind.CURLY_SINGLE,
        WrapperKind.GUILLEMET,
        WrapperKind.SINGLE_GUILLEMET,
    }
)
_CONTAINER_WRAPPERS = frozenset({WrapperKind.PAREN, WrapperKind.BRACKET, WrapperKind.BRACE})
_GAP_CHARS = frozenset("\u00a0\u2003\u3000")


def _is_key_gap_char(char: str) -> bool:
    return char in " \t\n\r\f\v" or char in _GAP_CHARS


def _quote_depth(scan: _delims._DelimiterScan) -> int:
    return sum(1 for delimiter in scan.stack if delimiter.kind in _QUOTE_KINDS)


def _find_quote_close_index(scan: _delims._DelimiterScan, text: str) -> int | None:
    """First index of the closer that pops a quote kind from ``scan.stack``."""
    for delimiter in reversed(scan.stack):
        if delimiter.kind in _QUOTE_KINDS:
            return text.find(delimiter.closer)
    return None


def _absorb_inside_quote(
    parts: list[_Segment],
    index: int,
    scan: _delims._DelimiterScan,
    acc: str,
) -> tuple[str, int, _delims._DelimiterScan, bool, tuple[int, _Segment] | None]:
    """Absorb gaps and content while a quote stays open inside ``acc``."""
    length = len(parts)
    absorbed = False
    saved: tuple[int, _Segment] | None = None
    while index < length:
        nxt = parts[index]
        if nxt.kind is SegmentKind.GAP:
            if _has_record_break(nxt.text):
                break
            if all(_is_key_gap_char(char) for char in nxt.text):
                acc += nxt.text
                index += 1
                absorbed = True
                continue
            break
        if nxt.kind is SegmentKind.CONTENT:
            before = _quote_depth(scan)
            next_scan, _closed = _delims._feed_delimiters(scan, nxt.text)
            after = _quote_depth(next_scan)
            if next_scan.ambiguous:
                break
            if after < before:
                close_index = _find_quote_close_index(scan, nxt.text)
                if close_index is not None:
                    end = close_index + 1
                    while end < len(nxt.text) and nxt.text[end] in ":=":
                        end += 1
                    acc += nxt.text[:end]
                    remaining = nxt.text[end:]
                    if remaining:
                        saved = (index, nxt)
                        parts[index] = _Segment(SegmentKind.CONTENT, remaining)
                    else:
                        index += 1
                    scan = next_scan
                    absorbed = True
                break
            acc += nxt.text
            scan = next_scan
            index += 1
            absorbed = True
            continue
        break
    return acc, index, scan, absorbed, saved


def _segments(text: str) -> list[_Segment]:
    """Split into gaps and content, keeping quoted key spans whole across gaps."""
    parts = _plain_segments(text)
    merged: list[_Segment] = []
    index = 0
    while index < len(parts):
        current = parts[index]
        if current.kind is SegmentKind.CONTENT and current.text:
            opener = _delims._BY_OPENER.get(current.text[0])
            if opener is not None and (opener.kind in _QUOTE_KINDS or opener.kind in _CONTAINER_WRAPPERS):
                scan, _closed = _delims._feed_delimiters(_delims._DelimiterScan(), current.text)
                if (
                    not scan.ambiguous
                    and _quote_depth(scan) > 0
                    and ":" not in current.text
                    and "=" not in current.text
                ):
                    acc, next_index, _scan, absorbed, saved = _absorb_inside_quote(
                        parts, index + 1, scan, current.text
                    )
                    if absorbed and (":" in acc or "=" in acc):
                        merged.append(_Segment(SegmentKind.CONTENT, acc))
                        index = next_index
                        continue
                    if saved is not None:
                        parts[saved[0]] = saved[1]
        merged.append(current)
        index += 1
    return merged


@dataclass(frozen=True, slots=True)
class _TokenSyntax:
    """One token's cached normalized text, delimiter runs, and assignment syntax."""

    token: str
    normalized: str
    wrapped: str
    pair_text: str | None
    runs: tuple[tuple[int, int, Separator], ...]
    assignment: AssignmentToken


def _looks_like_url_reference(text: str) -> bool:
    """Cheap pre-check before invoking the reference parser for scheme-bearing tokens."""
    return "://" in text or text.startswith(("/", "./", "../"))


def _is_url_reference(text: str) -> bool:
    return _looks_like_url_reference(text) and not isinstance(
        parse_reference(text, allow_bare=False), RefusedReference
    )


def _token_syntax(
    token: str,
    normalized: str,
    wrapped: str,
    runs: tuple[tuple[int, int, Separator], ...],
    assignment: AssignmentToken,
) -> _TokenSyntax:
    url_shaped = "://" in token or token.startswith(("//", "["))
    pair_text = _flatten_wrappers(normalized) if "&" not in token and not url_shaped else None
    return _TokenSyntax(token, normalized, wrapped, pair_text, runs, assignment)


def _analyze_token(token: str) -> _TokenSyntax:
    """Parse one content token's assignment syntax once; all callers read this cache."""
    if not token:
        return _token_syntax(token, "", "", (), AssignmentToken(AssignmentKind.NONE, None, ""))
    if _is_url_reference(token):
        return _token_syntax(token, token, token, (), AssignmentToken(AssignmentKind.NONE, None, token))
    text, wrapped = _normalize_and_wrap(token)
    if not text:
        return _token_syntax(token, text, wrapped, (), AssignmentToken(AssignmentKind.NONE, None, ""))
    if text != token and _is_url_reference(text):
        return _token_syntax(token, text, wrapped, (), AssignmentToken(AssignmentKind.NONE, None, text))
    runs = _top_level_separator_runs(text)
    if not runs:
        return _token_syntax(token, text, wrapped, runs, AssignmentToken(AssignmentKind.NONE, None, text))
    effective_start = 0
    chosen: tuple[int, int, Separator, str] | None = None
    for start, end, separator in runs:
        name = _delims._trim_invisible(text[effective_start:start], right=True)
        if separator is Separator.COLON and _classify_name(name) is _NameClass.QUIET:
            effective_start = end
            continue
        chosen = (start, end, separator, name)
        break
    if chosen is None:
        return _token_syntax(token, text, wrapped, runs, AssignmentToken(AssignmentKind.NONE, None, text))
    start, end, separator, name = chosen
    value = _delims._trim_invisible(text[end:], right=False)
    if not value:
        assignment = AssignmentToken(AssignmentKind.OPEN, separator, name)
    elif not name:
        assignment = AssignmentToken(AssignmentKind.ATTACHED, separator, "")
    else:
        assignment = AssignmentToken(AssignmentKind.ATTACHED, separator, name)
    return _token_syntax(token, text, wrapped, runs, assignment)


def parse_assignment_key(token: str) -> AssignmentToken:
    """Parse one content token's assignment kind, separator, and stripped key name.

    A quiet exception prefix suppresses name classification only, never assignment
    structure; scanning continues past each quiet COLON prefix.
    """
    return _analyze_token(token).assignment


def _open_pair_name(assignment: AssignmentToken) -> str | None:
    """The stripped key name of an open trailing assignment pair, or None."""
    if assignment.kind is AssignmentKind.OPEN and assignment.name:
        return assignment.name
    return None


def _colon_pair_name(trimmed: str, sink: NameSink) -> str | None:
    """The secret pair name after unvalued trailing colons across decoded states."""
    states, converged = decode_states(trimmed)
    if not converged:
        return None
    result: str | None = None
    for state in states:
        result = tail_pair_name(state, sink=sink)
        if result is None:
            return None
    return result


def _first_visible(text: str, start: int) -> int:
    if text.isascii() and text.isprintable():
        return min(start, len(text))
    index = start
    while index < len(text) and _delims._is_invisible_char(text[index]):
        index += 1
    return index


def _attached_state(token: str) -> _delims._DelimiterScan:
    """Carried delimiter state left open by a leading wrapper or value suffix wrapper."""
    trimmed = _delims._trim_invisible(token, right=True)
    first = _first_visible(trimmed, 0)
    if first < len(trimmed) and _delims._BY_OPENER.get(trimmed[first]) is not None:
        return _delims._scan_delimiters(trimmed)
    runs = _delims._top_level_separator_runs(trimmed)
    if not runs:
        return _delims._DelimiterScan()
    suffix = trimmed[runs[-1][1] :]
    suffix_first = _first_visible(suffix, 0)
    if suffix_first >= len(suffix) or _delims._BY_OPENER.get(suffix[suffix_first]) is None:
        return _delims._DelimiterScan()
    return _delims._scan_delimiters(suffix)


def _leading_delimiter(token: str) -> _delims.Delimiter | None:
    """The delimiter opened by the first visible character of a token."""
    start = _first_visible(token, 0)
    if start >= len(token):
        return None
    return _delims._BY_OPENER.get(token[start])


def _strip_sentence_punctuation(text: str) -> str:
    """Trim trailing sentence punctuation and unmatched delimiter closers."""
    end = len(text)
    while end > 0 and (text[end - 1] in _delims._SENTENCE_MARKS or text[end - 1] in _delims._BY_CLOSER):
        end -= 1
    return text[:end]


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


_FIELD_SEPARATOR = "&"


def _userinfo_span_ops(text: str) -> list[tuple[int, int]]:
    """One linear scan for authority userinfo spans split by whitespace before ``@``."""
    if "@" not in text:
        return []
    ops: list[tuple[int, int]] = []
    pos = 0
    span = 0
    spaces: list[int] = []
    colons: list[tuple[int, int]] = []
    fed = 0
    length = len(text)
    while True:
        at = text.find("@", pos)
        end = length if at < 0 else at
        for index in range(pos, end):
            char = text[index]
            if char in "/?#":
                span, colons, fed = index + 1, [], 0
            elif char.isspace():
                spaces.append(index)
            elif char == ":":
                fed = len(colons)
                if text.startswith("//", index + 1):
                    span, colons, fed = index + 3, [], 0
                else:
                    colons.append((index, spaces[-1] + 1 if spaces else 0))
            else:
                fed = len(colons)
        if at < 0:
            break
        if fed:
            candidate = max(colons[fed - 1][1], span)
            if spaces and spaces[-1] >= candidate:
                while ops and ops[-1][0] >= candidate:
                    ops.pop()
                ops.append((candidate, at))
                while colons and colons[-1][0] >= candidate:
                    colons.pop()
                while spaces and spaces[-1] >= candidate:
                    spaces.pop()
        fed = len(colons)
        pos = at + 1
    return ops


def _rewrite_quoted_path(token: str, *, sink: NameSink) -> str | None:
    """Mask embedded URLs inside a quoted dotted field path; otherwise return None."""
    if len(token) < 4 or token[0] not in "'\"" or not token.endswith(":"):
        return None
    if not any((quote + "." + quote) in token for quote in ("'", '"')):
        return None
    pieces: list[str] = []
    cursor = 0
    length = len(token)
    while True:
        scheme_end = token.find("://", cursor)
        if scheme_end < 0:
            pieces.append(token[cursor:])
            break
        start = scheme_end
        while start > cursor and (token[start - 1].isalnum() or token[start - 1] in "+.-_"):
            start -= 1
        if start == scheme_end or not token[start].isalpha() or not token[start].isascii():
            pieces.append(token[cursor : scheme_end + 3])
            cursor = scheme_end + 3
            continue
        end = scheme_end + 3
        while end < length and token[end] not in "'\" \t\r\n":
            end += 1
        span = token[start:end]
        projection = project_url(span, sink=sink)
        if projection.is_quiet and not projection.is_unparseable:
            replacement = span
        elif projection.is_unparseable:
            replacement = redacted_marker()
        else:
            replacement = projection.text
        pieces.append(token[cursor:start])
        pieces.append(replacement)
        cursor = end
    return "".join(pieces)
