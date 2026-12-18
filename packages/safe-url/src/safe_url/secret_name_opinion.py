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


def _malformed_percent_variants(name: str) -> tuple[str, ...]:
    """Spellings of malformed percent escapes in ``name``: separator, whole-drop, percent-drop."""
    if "%" not in name:
        return ()
    separated: list[str] = []
    dropped: list[str] = []
    percent_dropped: list[str] = []
    found = False
    index = 0
    while index < len(name):
        if name[index] != "%":
            separated.append(name[index])
            dropped.append(name[index])
            percent_dropped.append(name[index])
            index += 1
            continue
        decoded = escaped_utf8_char(name, index)
        if decoded is not None:
            token = name[index : index + decoded[1]]
            separated.append(token)
            dropped.append(token)
            percent_dropped.append(token)
            index += decoded[1]
            continue
        found = True
        span = 3 if percent_byte(name, index) is not None else 1
        token = name[index : index + span]
        separated.append("_")
        percent_dropped.append(token[1:])
        index += span
    if not found:
        return ()
    return ("".join(separated), "".join(dropped), "".join(percent_dropped))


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


def _contains_roster_word(text: str) -> bool:
    """Whether a malformed-escape spelling conservatively contains a roster name."""
    joined = "_".join(name_segments(text))
    return any(entry in joined for entry in SECRET_NAME_ROSTER)


def is_secret_name(name: str, *, sink: NameSink) -> bool:
    """Whether ``name`` denotes a secret when read by ``sink``.

    Segment-exact for data; the substring vocabulary widens the answer for logs.
    """
    variants = _malformed_percent_variants(name)
    if any(_is_secret_text(candidate, sink=sink) for candidate in (name, *variants)):
        return True
    return any(_contains_roster_word(candidate) for candidate in variants)
