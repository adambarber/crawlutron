"""One opinion on whether a name denotes a secret, answered per sink (#1951).

Names are bounded-decoded, folded and split on non-letter/digit characters;
any percent is ambiguous and fails closed.
"""

from __future__ import annotations

import builtins
import unicodedata
from dataclasses import dataclass
from enum import StrEnum, auto
from html import unescape

__all__ = ["NameSink", "SECRET_NAME_ROSTER", "is_secret_name", "name_segments"]

_WINDOW_SEGMENTS = 2
_NAME_DECODE_ROUNDS = 16


class NameSink(StrEnum):
    """Who reads the value: a log line escapes it, a data field never rewrites it."""

    LOG = "log"
    CALLER_VISIBLE = "caller_visible"


class _NameClass(StrEnum):
    """Whether a name before a separator is a quiet traceback class or a secret pair."""

    QUIET = "quiet"
    PAIR = "pair"


def _is_builtin_exception(name: str) -> bool:
    """True when ``name`` resolves to a builtin ``BaseException`` subclass.

    ``KeyError``, ``UnicodeDecodeError`` and friends are traceback class names,
    not credentials, so a colon after them is quiet prose, not a header.
    """
    candidate = getattr(builtins, name, None)
    return isinstance(candidate, type) and issubclass(candidate, BaseException)


def classify_name(name: str) -> _NameClass:
    """Classify one separator-adjacent name as quiet traceback class or secret pair.

    Builtin exception classes are quiet; everything else is a pair candidate and
    falls through to the shared :func:`is_secret_name` opinion.
    """
    if _is_builtin_exception(name):
        return _NameClass.QUIET
    return _NameClass.PAIR


class _NameAmbiguity(StrEnum):
    """Why a bounded name decode cannot be trusted as a literal name."""

    PERCENT = auto()
    NONCONVERGENT = auto()


@dataclass(frozen=True, slots=True)
class _NormalizedName:
    """The decoded, folded and segmented form of one candidate name."""

    decoded: str
    segments: tuple[str, ...]
    joined: str
    squashed: str
    squashed_all: str


@dataclass(frozen=True, slots=True)
class _AmbiguousName:
    """A candidate name carrying percent syntax that stays undecodable."""

    reason: _NameAmbiguity


SECRET_NAME_ROSTER = frozenset(
    "pass passwd passphrase password pwd secret token refresh_token id_token "
    "credential credentials auth authorization session cookie username key apikey api_key "
    "private_key access_key signing_key signature sig csrf xsrf jwt hmac otp mfa pin cvv cvc "
    "ssn card_number cardnumber access_token".split()
)

_LOG_NAME_SUBSTRINGS = (
    "secret token password passwd pwd apikey api_key authorization csrf xsrf jwt code hmac credentials"
).split()

_SQUASHED_ROSTER = frozenset(entry.replace("_", "") for entry in SECRET_NAME_ROSTER)
_SQUASHED_LOG_WORDS = tuple(word.replace("_", "") for word in _LOG_NAME_SUBSTRINGS)


def _by_length(entries: frozenset[str]) -> dict[int, frozenset[str]]:
    grouped: dict[int, set[str]] = {}
    for entry in entries:
        grouped.setdefault(len(entry), set()).add(entry)
    return {length: frozenset(values) for length, values in grouped.items()}


_ROSTER_BY_LEN = _by_length(SECRET_NAME_ROSTER)
_SQUASHED_BY_LEN = _by_length(_SQUASHED_ROSTER)


def _matches(window: str, grouped: dict[int, frozenset[str]]) -> bool:
    """Whether ``window`` is in ``grouped`` by length, non-ASCII matching any letter."""
    entries = grouped.get(len(window))
    if not entries:
        return False
    if window.isascii():
        return window in entries
    return any(
        all(char == known or not char.isascii() for char, known in zip(window, entry, strict=True))
        for entry in entries
    )


def _carries_log_word(text: str, word: str) -> bool:
    """Whether ``word`` occurs in ``text``, with a non-ASCII character matching any."""
    if text.isascii():
        return word in text
    span = len(word)
    return any(
        all(
            char == expected or not char.isascii()
            for char, expected in zip(text[start : start + span], word, strict=True)
        )
        for start in range(len(text) - span + 1)
    )


def _ascii_separator_table() -> dict[int, str]:
    return {code: "\x00" for code in range(128) if not chr(code).isalnum()}


_ASCII_SEPARATORS = _ascii_separator_table()


def _split_camel(word: str) -> list[str]:
    if word.islower() or word.isupper():
        return [word]
    pieces: list[str] = []
    start = 0
    for index in range(1, len(word)):
        char = word[index]
        if char.isupper() and word[index - 1].islower():
            pieces.append(word[start:index])
            start = index
    pieces.append(word[start:])
    return pieces


def name_segments(name: str) -> tuple[str, ...]:
    """Split a name into lower-case segments at non-letter/digit and camel humps."""
    if name.isascii():
        pieces: list[str] = []
        for word in name.translate(_ASCII_SEPARATORS).split("\x00"):
            if not word:
                continue
            for part in _split_camel(word):
                pieces.append(part.lower())
        return tuple(piece for piece in pieces if piece)
    pieces = []
    start = 0
    for index, char in enumerate(name):
        separator = unicodedata.category(char)[0] not in ("L", "N")
        hump = (
            index > 0
            and char.isascii()
            and char.isupper()
            and name[index - 1].isascii()
            and not name[index - 1].isupper()
        )
        if separator or hump:
            if index > start:
                pieces.append(name[start:index].lower())
            start = index + 1 if separator else index
    if start < len(name):
        pieces.append(name[start:].lower())
    return tuple(piece for piece in pieces if piece)


def _strip_marks(text: str) -> str:
    """Drop Unicode C*/M* format and combining marks."""
    if text.isascii():
        return text
    return "".join(char for char in text if unicodedata.category(char)[0] not in ("C", "M"))


def _normalize_name(name: str) -> _NormalizedName | _AmbiguousName:
    """Bounded decode, NFKC, strip marks, casefold, split on non-L/N, squash alnum."""
    if "%" in name:
        return _AmbiguousName(_NameAmbiguity.PERCENT)
    decoded = name
    if "&" in name or "+" in name:
        converged = False
        for _ in range(_NAME_DECODE_ROUNDS):
            current = unescape(decoded.replace("+", " "))
            if current == decoded:
                converged = True
                break
            decoded = current
        if not converged:
            return _AmbiguousName(_NameAmbiguity.NONCONVERGENT)
    if "%" in decoded:
        return _AmbiguousName(_NameAmbiguity.PERCENT)
    folded = _strip_marks(unicodedata.normalize("NFKC", decoded))
    if "%" in folded:
        return _AmbiguousName(_NameAmbiguity.PERCENT)
    segments = name_segments(folded)
    joined = "_".join(segments)
    if folded.isascii():
        squashed = "".join(segments).replace("_", "")
        squashed_all = squashed
    else:
        squashed = joined.encode("ascii", "ignore").decode().replace("_", "")
        squashed_all = joined.replace("_", "")
    return _NormalizedName(decoded, segments, joined, squashed, squashed_all)


def is_secret_name(name: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """Whether ``name`` denotes a secret for ``sink``; any percent is ambiguous secret."""
    if not name:
        return False
    normalized = _normalize_name(name)
    if isinstance(normalized, _AmbiguousName):
        return True
    segments = normalized.segments
    joined = normalized.joined
    if sink is NameSink.LOG:
        if joined.isascii():
            if any(map(joined.__contains__, _LOG_NAME_SUBSTRINGS)):
                return True
            if normalized.squashed != joined and any(
                map(normalized.squashed.__contains__, _SQUASHED_LOG_WORDS)
            ):
                return True
        else:
            if any(_carries_log_word(joined, word) for word in _LOG_NAME_SUBSTRINGS):
                return True
            if normalized.squashed != joined and any(
                _carries_log_word(normalized.squashed, word) for word in _SQUASHED_LOG_WORDS
            ):
                return True
    for size in range(1, _WINDOW_SEGMENTS + 1):
        for start in range(len(segments) - size + 1):
            window = "_".join(segments[start : start + size])
            if _matches(window, _ROSTER_BY_LEN):
                return True
            if window.isascii():
                ascii_window = window.replace("_", "")
            else:
                ascii_window = window.encode("ascii", "ignore").decode().replace("_", "")
            if ascii_window and ascii_window in _SQUASHED_ROSTER:
                return True
            if _matches(ascii_window, _SQUASHED_BY_LEN):
                return True
    if normalized.squashed and normalized.squashed in _SQUASHED_ROSTER:
        return True
    if normalized.squashed_all and _matches(normalized.squashed_all, _SQUASHED_BY_LEN):
        return True
    return False
