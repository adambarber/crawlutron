"""One typed pair-candidate grammar shared by every URL and text redaction door."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from types import MappingProxyType

from safe_url.secret_name_opinion import NameSink, _classify_name, _NameClass
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.text_delimiters import (
    _BY_CLOSER,
    _BY_OPENER,
    _DELIMITER_CHARS,
    _QUOTE_SPECIAL_CHARS,
    Separator,
    _delimiter_pairs,
    _normalize_assignment_text,
    _strip_outer_wrappers,
    _top_level_separator_runs,
    _trim_invisible,
)

__all__ = [
    "PAIR_POLICIES",
    "PairCandidate",
    "PairContext",
    "PairKind",
    "PairScanPolicy",
    "ValuelessRule",
    "first_secret_pair",
    "has_secret_pair",
    "pair_candidates",
    "path_pair_shape",
    "tail_pair_name",
    "trailing_separator",
]

_FIELD_SEPARATOR = "&"
_SHAPED_MARKS = frozenset("#?;&%")
_PATH_SHAPE_MARKS = "&;=:"
_TAIL_FIELD_MARKS = "&;#?/"
_SCHEME_TAIL = "://"


class PairKind(StrEnum):
    """Which syntax shape a candidate pair was read from."""

    SEPARATED = auto()
    VALUELESS = auto()
    USERINFO = auto()


class PairContext(StrEnum):
    """Which redaction surface owns the text being scanned."""

    URL_FIELD = auto()
    AUTHORITY_FIELD = auto()
    TEXT_TOKEN = auto()


class ValuelessRule(StrEnum):
    """Whether a separator-free field piece may itself be a candidate name."""

    ANY = auto()
    SHAPED = auto()
    NONE = auto()


@dataclass(frozen=True, slots=True)
class PairCandidate:
    """One typed candidate read from one redaction field piece."""

    kind: PairKind
    name: str
    value: str | None
    separator: Separator | None
    offset: int


@dataclass(frozen=True, slots=True)
class PairScanPolicy:
    """How one text surface scans pair candidates and reads valueless pieces."""

    context: PairContext
    valueless: ValuelessRule


_URL_FIELD_ANY = PairScanPolicy(PairContext.URL_FIELD, ValuelessRule.ANY)
_URL_FIELD_NONE = PairScanPolicy(PairContext.URL_FIELD, ValuelessRule.NONE)
_AUTHORITY_FIELD_ANY = PairScanPolicy(PairContext.AUTHORITY_FIELD, ValuelessRule.ANY)
_TEXT_TOKEN_POLICY = PairScanPolicy(PairContext.TEXT_TOKEN, ValuelessRule.SHAPED)

PAIR_POLICIES = MappingProxyType(
    {
        PairContext.URL_FIELD: _URL_FIELD_ANY,
        PairContext.AUTHORITY_FIELD: _AUTHORITY_FIELD_ANY,
        PairContext.TEXT_TOKEN: _TEXT_TOKEN_POLICY,
    }
)


def _is_scheme_colon(text: str, index: int) -> bool:
    """Whether the colon at ``index`` ends a valid leading ``scheme://``."""
    if text[index : index + 3] != _SCHEME_TAIL or index == 0:
        return False
    first = text[0]
    if not (first.isascii() and first.isalpha()):
        return False
    return all(char.isascii() and (char.isalnum() or char in "+.-") for char in text[1:index])


def _authority_span(text: str) -> tuple[int, int] | None:
    """The leading authority slice start/end for URL-shaped text, or None."""
    if _SCHEME_TAIL not in text and not text.startswith(("//", "[")):
        return None
    scheme = text.find(_SCHEME_TAIL)
    if scheme > 0 and _is_scheme_colon(text, scheme):
        start = scheme + len(_SCHEME_TAIL)
    elif text.startswith("//"):
        start = 2
    elif text.startswith("["):
        start = 0
    else:
        return None
    end = len(text)
    for mark in "/?#":
        found = text.find(mark, start)
        if 0 <= found < end:
            end = found
    return start, end


def _userinfo_candidate(text: str) -> PairCandidate | None:
    """One authority userinfo shape: a non-scheme colon before the authority's last ``@``."""
    if "@" not in text:
        return None
    span = _authority_span(text)
    if span is None:
        start, end = 0, len(text)
    else:
        start, end = span
    at = text.rfind("@", start, end)
    if at < 0:
        return None
    for index in range(start, at):
        if text[index] != ":" or _is_scheme_colon(text, index):
            continue
        return PairCandidate(PairKind.USERINFO, text[:index], text[index + 1 : at], Separator.COLON, 0)
    return None


def _flatten_wrappers(text: str) -> str:
    """Remove every matched wrapper pair in one pass, preserving inner text order."""
    if text.isascii() and text.isprintable() and not _DELIMITER_CHARS.intersection(text):
        return text
    if not _QUOTE_SPECIAL_CHARS.intersection(text):
        stack: list[int] = []
        removed: set[int] = set()
        for index, char in enumerate(text):
            opener = _BY_OPENER.get(char)
            if opener is not None:
                stack.append(index)
                continue
            closer = _BY_CLOSER.get(char)
            if closer is None or not stack:
                continue
            open_index = stack.pop()
            top = _BY_OPENER[text[open_index]]
            if top.kind is not closer.kind or char != top.closer:
                return text
            removed.add(open_index)
            removed.add(index)
        if not removed:
            return text
        return "".join(char for index, char in enumerate(text) if index not in removed)
    pairs = _delimiter_pairs(text)
    if not pairs:
        return text
    removed = set(pairs)
    removed.update(pairs.values())
    return "".join(char for index, char in enumerate(text) if index not in removed)


def _is_shaped(piece: str) -> bool:
    """Whether a separator-free text piece is pair-shaped rather than a bare word."""
    if piece.isalnum():
        return False
    if any(not char.isascii() for char in piece):
        return True
    if any(char in _SHAPED_MARKS for char in piece.rstrip("?")):
        return True
    return "@" in piece or ":" in piece[:-1]


def _piece_candidates(
    piece: str,
    policy: PairScanPolicy,
    *,
    text_is_text_token: bool,
    skip_nested: bool = False,
) -> list[PairCandidate]:
    """Read every candidate name before every top-level separator run in one piece."""
    if text_is_text_token:
        scan_piece = piece
    else:
        scan_piece = _flatten_wrappers(piece)
    runs = _top_level_separator_runs(scan_piece)
    span = _authority_span(scan_piece) if text_is_text_token else None
    authority_start, authority_end = span if span is not None else (0, 0)
    candidates: list[PairCandidate] = []
    previous_end = 0
    emitted = False
    for start, end, separator in runs:
        if span is not None and separator is Separator.COLON and start < authority_end:
            previous_end = end
            continue
        if span is not None and start >= authority_end and previous_end < authority_end:
            previous_end = authority_end
        if span is not None and separator is not Separator.COLON and start < authority_end:
            field_break = scan_piece.rfind(";", authority_start, start)
            if field_break >= 0 and field_break + 1 > previous_end:
                previous_end = field_break + 1
        if start > previous_end:
            raw_name = scan_piece[previous_end:start]
            name = _strip_outer_wrappers(raw_name) if text_is_text_token else raw_name
            if not (skip_nested and emitted):
                candidates.append(
                    PairCandidate(PairKind.SEPARATED, name, scan_piece[end:], separator, previous_end)
                )
            emitted = True
        previous_end = end
    if runs:
        return candidates
    if skip_nested and emitted:
        return candidates
    if policy.valueless is ValuelessRule.NONE:
        return candidates
    if policy.valueless is ValuelessRule.SHAPED and not _is_shaped(scan_piece):
        return candidates
    if not scan_piece:
        return candidates
    name = _strip_outer_wrappers(scan_piece) if text_is_text_token else scan_piece
    candidates.append(PairCandidate(PairKind.VALUELESS, name, None, None, 0))
    return candidates


def pair_candidates(
    text: str, *, policy: PairScanPolicy, skip_nested: bool = False
) -> tuple[PairCandidate, ...]:
    """Every pair candidate in one field text, in written order, one scan per piece."""
    if not text:
        return ()
    text_is_text_token = policy.context is PairContext.TEXT_TOKEN
    if text_is_text_token and not any(char.isalpha() for char in text):
        return ()
    candidates: list[PairCandidate] = []
    userinfo = _userinfo_candidate(text)
    if userinfo is not None:
        candidates.append(userinfo)
    scan_text = _flatten_wrappers(_normalize_assignment_text(text)) if text_is_text_token else text
    for piece in scan_text.split(_FIELD_SEPARATOR):
        if not piece:
            continue
        candidates.extend(
            _piece_candidates(piece, policy, text_is_text_token=text_is_text_token, skip_nested=skip_nested)
        )
    return tuple(candidates)


def first_secret_pair(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    policy: PairScanPolicy,
    skip_nested: bool = False,
) -> PairCandidate | None:
    """The first candidate pair whose name is secret for ``sink``, or None."""
    for candidate in pair_candidates(text, policy=policy, skip_nested=skip_nested):
        if candidate.kind is PairKind.USERINFO:
            return candidate
        if (
            policy.context is PairContext.TEXT_TOKEN
            and candidate.kind is PairKind.SEPARATED
            and candidate.separator is Separator.COLON
            and _classify_name(candidate.name) is _NameClass.QUIET
        ):
            continue
        if _opinion(candidate.name, sink=sink):
            return candidate
    return None


def has_secret_pair(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    policy: PairScanPolicy,
    skip_nested: bool = False,
) -> bool:
    """Whether one field text carries any secret-named pair candidate for ``sink``."""
    return first_secret_pair(text, sink=sink, policy=policy, skip_nested=skip_nested) is not None


def trailing_separator(text: str) -> Separator | None:
    """The separator kind of a trailing top-level separator run, or None."""
    trimmed = _trim_invisible(text, right=True)
    if not trimmed or trimmed[-1] not in "=:":
        return None
    runs = _top_level_separator_runs(trimmed)
    if not runs or runs[-1][1] != len(trimmed):
        return None
    return runs[-1][2]


def tail_pair_name(text: str, *, sink: NameSink = NameSink.LOG) -> str | None:
    """The secret pair name in the last field before a trailing colon, or None."""
    if not text.endswith(":"):
        return None
    body = text[:-1]
    boundary = -1
    for mark in _TAIL_FIELD_MARKS:
        found = body.rfind(mark)
        if found > boundary:
            boundary = found
    field = body[boundary + 1 :]
    if "=" in field:
        return None
    end = len(field)
    while end > 0 and not field[end - 1].isalnum():
        end -= 1
    start = end
    while start > 0 and field[start - 1].isalnum():
        start -= 1
    if not field[start:end]:
        return None
    candidate = field[start:end]
    if not _opinion(candidate, sink=sink):
        return None
    return candidate


def path_pair_shape(path: str) -> bool:
    """Whether one path carries any pair-shaped component or matrix marker."""
    return any(mark in path for mark in _PATH_SHAPE_MARKS)
