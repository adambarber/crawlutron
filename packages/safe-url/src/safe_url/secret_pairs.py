"""One typed pair-candidate grammar shared by every URL and text redaction door."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from types import MappingProxyType

from safe_url.secret_name_opinion import NameSink, _classify_name, _NameClass
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.text_delimiters import (
    Separator,
    _flatten_delimiters,
    _normalize_and_wrap,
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
    UNRESOLVED = auto()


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


_UNRESOLVED_CANDIDATE = PairCandidate(PairKind.UNRESOLVED, "", None, None, 0)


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
) -> list[PairCandidate]:
    """Read every candidate name before every top-level separator run in one piece."""
    flat = _flatten_delimiters(piece)
    if not flat.complete:
        return [_UNRESOLVED_CANDIDATE]
    scan_piece = flat.text
    runs_result = _top_level_separator_runs(scan_piece)
    if not runs_result.complete:
        return [_UNRESOLVED_CANDIDATE]
    runs = runs_result.runs
    span = _authority_span(scan_piece) if text_is_text_token else None
    authority_start, authority_end = span if span is not None else (0, 0)
    candidates: list[PairCandidate] = []
    previous_end = 0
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
            name = _normalize_and_wrap(raw_name).wrapped if text_is_text_token else raw_name
            if not (previous_end > 0 and "%" in raw_name):
                candidates.append(
                    PairCandidate(PairKind.SEPARATED, name, scan_piece[end:], separator, previous_end)
                )
        previous_end = end
    if runs:
        return candidates
    if policy.valueless is ValuelessRule.NONE:
        return candidates
    if policy.valueless is ValuelessRule.SHAPED and not _is_shaped(scan_piece):
        return candidates
    if not scan_piece:
        return candidates
    name = _normalize_and_wrap(scan_piece).wrapped if text_is_text_token else scan_piece
    candidates.append(PairCandidate(PairKind.VALUELESS, name, None, None, 0))
    return candidates


def pair_candidates(text: str, *, policy: PairScanPolicy) -> tuple[PairCandidate, ...]:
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
    if text_is_text_token:
        flat = _flatten_delimiters(_trim_invisible(text))
        if not flat.complete:
            return (_UNRESOLVED_CANDIDATE,)
        scan_text = flat.text
    else:
        scan_text = text
    for piece in scan_text.split(_FIELD_SEPARATOR):
        if not piece:
            continue
        found = _piece_candidates(piece, policy, text_is_text_token=text_is_text_token)
        if len(found) == 1 and found[0].kind is PairKind.UNRESOLVED:
            return (_UNRESOLVED_CANDIDATE,)
        candidates.extend(found)
    return tuple(candidates)


def first_secret_pair(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    policy: PairScanPolicy,
) -> PairCandidate | None:
    """The first candidate pair whose name is secret for ``sink``, or None."""
    for candidate in pair_candidates(text, policy=policy):
        if candidate.kind is PairKind.UNRESOLVED:
            return candidate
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
) -> bool:
    """Whether one field text carries any secret-named pair candidate for ``sink``."""
    return first_secret_pair(text, sink=sink, policy=policy) is not None


def _trailing_open_pair(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    policy: PairScanPolicy,
) -> PairCandidate | None:
    """The last candidate pair when it is secret and leaves an empty value, or None."""
    candidates = pair_candidates(text, policy=policy)
    if not candidates:
        return None
    last = candidates[-1]
    if last.kind is PairKind.UNRESOLVED or last.separator is None:
        return None
    if last.value not in (None, ""):
        return None
    if not _opinion(last.name, sink=sink):
        return None
    for earlier in candidates[:-1]:
        if (
            earlier.separator is not None
            and earlier.value not in (None, "")
            and _opinion(earlier.name, sink=sink)
        ):
            return None
    return last


def trailing_separator(text: str) -> Separator | None:
    """The separator kind of a trailing top-level separator run, or None."""
    trimmed = _trim_invisible(text, right=True)
    if not trimmed or trimmed[-1] not in "=:":
        return None
    result = _top_level_separator_runs(trimmed)
    if not result.complete or not result.runs or result.runs[-1][1] != len(trimmed):
        return None
    return result.runs[-1][2]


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
