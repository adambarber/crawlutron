"""One opinion on whether a name denotes a secret, answered per sink (#1951).

A caller-visible field asks whether a NAME SEGMENT is a marker; log text also
asks whether a name merely CONTAINS one. One roster, one segmentation, one home.
"""

from __future__ import annotations

from enum import StrEnum

from safe_url._query_decoding import escaped_utf8_char, percent_byte

__all__ = ["NameSink", "SECRET_NAME_ROSTER", "is_secret_name", "name_segments"]


class NameSink(StrEnum):
    """Who reads the value: a log line escapes it, a data field never rewrites it."""

    LOG = "log"
    CALLER_VISIBLE = "caller_visible"


#: A name is secret when its whole joined form, or a window of its segments, is here.
#: Matched exactly, never as a substring: "code" must not condemn "zipcode" (#1951).
SECRET_NAME_ROSTER = frozenset(
    {
        "pass",
        "passwd",
        "passphrase",
        "password",
        "pwd",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "credential",
        "credentials",
        "auth",
        "authorization",
        "session",
        "cookie",
        "username",
        "key",
        "apikey",
        "api_key",
        "private_key",
        "access_key",
        "signing_key",
        "signature",
        "sig",
        "csrf",
        "xsrf",
        "jwt",
        "hmac",
        "otp",
        "mfa",
        "pin",
        "cvv",
        "cvc",
        "ssn",
        "card_number",
        "cardnumber",
    }
)

#: Log text only: a name CONTAINING one of these carries a secret by name (#660).
_LOG_NAME_SUBSTRINGS = (
    "secret",
    "token",
    "password",
    "passwd",
    "pwd",
    "apikey",
    "api_key",
    "authorization",
    "csrf",
    "xsrf",
    "jwt",
    "code",
    "hmac",
    "credentials",
)

#: The longest roster entry spans two segments, so two windows cover every row.
_WINDOW_SEGMENTS = 2


def _matches_roster(window: str) -> bool:
    """Whether ``window`` is a roster row, a non-ASCII character matching any letter.

    A true homoglyph has no fold and cannot be tabled, so a near-miss spelling masks
    rather than slips: over-masking a lookalike name is the fail-closed direction.
    """
    if window.isascii():
        return window in SECRET_NAME_ROSTER
    return any(
        len(entry) == len(window)
        and all(char == known or not char.isascii() for char, known in zip(window, entry, strict=True))
        for entry in SECRET_NAME_ROSTER
    )


def _carries_log_word(text: str, word: str) -> bool:
    """Whether ``word`` occurs in ``text``, with a non-ASCII character matching any."""
    span = len(word)
    windows = (text[start : start + span] for start in range(len(text) - span + 1))
    return any(
        all(char == expected or not char.isascii() for char, expected in zip(window, word, strict=True))
        for window in windows
    )


def name_segments(name: str) -> tuple[str, ...]:
    """Split a name into lower-case segments at every non-alphanumeric character and camel hump."""
    humped = "".join(
        f"_{char}" if index and char.isupper() and not name[index - 1].isupper() else char
        for index, char in enumerate(name)
    )
    normalized = "".join(char if char.isalnum() else "_" for char in humped.lower())
    return tuple(segment for segment in normalized.split("_") if segment)


def _malformed_percent_spellings(name: str) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """Malformed percent spellings paired with raw indices where an escape was cut."""
    if "%" not in name:
        return ()
    separated: list[str] = []
    dropped: list[str] = []
    percent_dropped: list[str] = []
    separated_cuts: list[int] = []
    dropped_cuts: list[int] = []
    percent_dropped_cuts: list[int] = []
    found = False
    index = 0
    while index < len(name):
        if name[index] != "%":
            for target in (separated, dropped, percent_dropped):
                target.append(name[index])
            index += 1
            continue
        decoded = escaped_utf8_char(name, index)
        if decoded is not None:
            token = name[index : index + decoded[1]]
            for target in (separated, dropped, percent_dropped):
                target.append(token)
            index += decoded[1]
            continue
        found = True
        span = 3 if percent_byte(name, index) is not None else 1
        token = name[index : index + span]
        separated.append("_")
        separated_cuts.append(len(separated))
        dropped_cuts.append(len(dropped))
        percent_dropped_cuts.append(len(percent_dropped))
        percent_dropped.append(token[1:])
        index += span
    if not found:
        return ()
    return (
        ("".join(separated), tuple(separated_cuts)),
        ("".join(dropped), tuple(dropped_cuts)),
        ("".join(percent_dropped), tuple(percent_dropped_cuts)),
    )


def _joined_spellings(text: str, cuts: tuple[int, ...]) -> tuple[str, tuple[int, ...]]:
    """Join segments like ``name_segments`` while mapping raw cut indices to joined offsets."""
    raw_chars: list[str] = []
    raw_owner: list[int] = []
    for index, char in enumerate(text):
        if index and char.isupper() and not text[index - 1].isupper():
            raw_chars.append("_")
            raw_owner.append(index)
        raw_chars.append(char.lower() if char.isalnum() else "_")
        raw_owner.append(index)
    joined_chars: list[str] = []
    joined_owner: list[int] = []
    for char, owner in zip(raw_chars, raw_owner, strict=True):
        if char == "_":
            if joined_chars and joined_chars[-1] != "_":
                joined_chars.append("_")
                joined_owner.append(owner)
        else:
            joined_chars.append(char)
            joined_owner.append(owner)
    while joined_chars and joined_chars[-1] == "_":
        joined_chars.pop()
        joined_owner.pop()
    boundaries: list[int] = []
    for cut in cuts:
        boundary = 0
        while boundary < len(joined_owner) and joined_owner[boundary] < cut:
            boundary += 1
        boundaries.append(boundary)
    return "".join(joined_chars), tuple(boundaries)


def _is_secret_text(name: str, *, sink: NameSink) -> bool:
    """Whether one decoded spelling of ``name`` denotes a secret."""
    segments = name_segments(name)
    if not segments:
        return False
    if sink is NameSink.LOG and any(
        _carries_log_word("_".join(segments), word) for word in _LOG_NAME_SUBSTRINGS
    ):
        return True
    for size in range(1, _WINDOW_SEGMENTS + 1):
        for start in range(len(segments) - size + 1):
            if _matches_roster("_".join(segments[start : start + size])):
                return True
    return False


def _contains_roster_word_across(text: str, cuts: tuple[int, ...]) -> bool:
    """Whether a malformed-escape join exposes a roster name across that join."""
    joined, boundaries = _joined_spellings(text, cuts)
    if not joined or not boundaries:
        return False
    for entry in SECRET_NAME_ROSTER:
        start = joined.find(entry)
        while start >= 0:
            end = start + len(entry)
            if any(start <= boundary < end for boundary in boundaries):
                return True
            if start == 1 and any(end == boundary for boundary in boundaries):
                return True
            start = joined.find(entry, start + 1)
    return False


def is_secret_name(name: str, *, sink: NameSink) -> bool:
    """Whether ``name`` denotes a secret when read by ``sink``.

    Segment-exact for data; the substring vocabulary widens the answer for logs.
    """
    spellings = _malformed_percent_spellings(name)
    if any(
        _is_secret_text(candidate, sink=sink) for candidate in (name, *(variant for variant, _ in spellings))
    ):
        return True
    return any(_contains_roster_word_across(variant, cuts) for variant, cuts in spellings)
