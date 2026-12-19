"""One opinion on whether a name denotes a secret, answered per sink (#1951).

A caller-visible field asks whether a NAME SEGMENT is a marker; log text also
asks whether a name merely CONTAINS one. One roster, one segmentation, one home.
"""

from __future__ import annotations

from collections import deque
from enum import StrEnum
from functools import cache
from itertools import product
from urllib.parse import unquote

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

_BOUNDARY = "#"
_NON_ASCII_SUBSTITUTE = "\ue000"
_DEAD = "\x00"
_MAX_STATE_NODES = len(SECRET_NAME_ROSTER) * 4
_MAX_PENDING_STATES = len(SECRET_NAME_ROSTER) * 4
_WORK_BUDGET_PER_CHAR = len(SECRET_NAME_ROSTER) * 2


class _UnresolvedName(Exception):
    """A malformed-percent search exceeded its bounded work budget."""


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
    """Split a name into tokens: every non-alphanumeric ASCII character is a boundary.

    Non-ASCII characters stay inside a token, where roster matching treats them as
    wildcard letters.
    """
    humped = "".join(
        f"_{char}"
        if index
        and char.isascii()
        and char.isupper()
        and not (name[index - 1].isascii() and name[index - 1].isupper())
        else char
        for index, char in enumerate(name)
    )
    normalized = "".join("_" if char.isascii() and not char.isalnum() else char.lower() for char in humped)
    return tuple(segment for segment in normalized.split("_") if segment)


def _segments_denote_secret(segments: tuple[str, ...], sink: NameSink) -> bool:
    """Whether one segmented spelling matches the log or roster vocabulary."""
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


def _underscore_variants(word: str) -> tuple[str, ...]:
    """Spellings replacing each underscore with a real boundary or a wildcard slot."""
    positions = [index for index, char in enumerate(word) if char == "_"]
    if not positions:
        return (word,)
    variants: list[str] = []
    for choices in product((_BOUNDARY, _NON_ASCII_SUBSTITUTE), repeat=len(positions)):
        chars = list(word)
        for position, choice in zip(positions, choices, strict=True):
            chars[position] = choice
        variants.append("".join(chars))
    return tuple(variants)


def _patterns(sink: NameSink) -> tuple[str, ...]:
    """Boundary-delimited roster patterns plus log words: one vocabulary per sink."""
    roster: list[str] = []
    for entry in SECRET_NAME_ROSTER:
        roster.extend(f"{_BOUNDARY}{form}{_BOUNDARY}" for form in _underscore_variants(entry))
    if sink is NameSink.LOG:
        words: list[str] = []
        for word in _LOG_NAME_SUBSTRINGS:
            words.extend(_underscore_variants(word))
        return tuple(sorted(set(roster + words)))
    return tuple(sorted(set(roster)))


@cache
def _automaton(
    sink: NameSink,
) -> tuple[
    list[dict[str, int]],
    list[int],
    list[bool],
    tuple[str, ...],
    tuple[frozenset[int], ...],
]:
    """Aho-Corasick trie for the sink's patterns, with precomputed wildcard edges."""
    patterns = _patterns(sink)
    goto: list[dict[str, int]] = [{}]
    fail = [0]
    accept = [False]
    for pattern in patterns:
        node = 0
        for char in pattern:
            child = goto[node].get(char)
            if child is None:
                child = len(goto)
                goto[node][char] = child
                goto.append({})
                fail.append(0)
                accept.append(False)
            node = child
        accept[node] = True
    queue: deque[int] = deque(goto[0].values())
    while queue:
        node = queue.popleft()
        for char, child in goto[node].items():
            ancestor = fail[node]
            while ancestor and char not in goto[ancestor]:
                ancestor = fail[ancestor]
            fail[child] = goto[ancestor].get(char, 0)
            accept[child] = accept[child] or accept[fail[child]]
            queue.append(child)
    alphabet = tuple(sorted({char for pattern in patterns for char in pattern}))
    wildcard = tuple(char for char in alphabet if char != _BOUNDARY)
    targets = tuple(
        frozenset(_step(node, item, goto, fail) for item in wildcard) for node in range(len(goto))
    )
    return goto, fail, accept, alphabet, targets


def _step(node: int, char: str, goto: list[dict[str, int]], fail: list[int]) -> int:
    """One Aho-Corasick transition from ``node`` on concrete ``char``."""
    while node and char not in goto[node]:
        node = fail[node]
    return goto[node].get(char, 0)


def _advance(
    nodes: frozenset[int],
    char: str,
    sink: NameSink,
    budget: list[int],
) -> frozenset[int]:
    """Every reachable pattern state after one token, charging bounded work."""
    goto, fail, _, _, targets = _automaton(sink)
    if len(nodes) > _MAX_STATE_NODES:
        raise _UnresolvedName
    budget[0] -= len(nodes)
    if budget[0] < 0:
        raise _UnresolvedName
    if char.isascii():
        return frozenset(_step(node, char, goto, fail) for node in nodes)
    found: set[int] = set()
    for node in nodes:
        found.update(targets[node])
        if len(found) > _MAX_STATE_NODES:
            raise _UnresolvedName
    return frozenset(found)


def _token(piece: str) -> str:
    """The canonical search token for one lowered character piece."""
    if not piece.isascii():
        return piece
    return piece if "a" <= piece <= "z" else _DEAD


def _feed(
    state: tuple[frozenset[int], bool, bool, bool],
    char: str,
    sink: NameSink,
    budget: list[int],
) -> tuple[tuple[frozenset[int], bool, bool, bool], bool]:
    """Emit one candidate character through camel/punctuation canonicalization."""
    nodes, started, seg_has, prev_upper = state
    _, _, accept, _, _ = _automaton(sink)
    if seg_has and char.isascii() and char.isupper() and not prev_upper:
        seg_has = False
    accepted = False
    for piece in char.lower():
        if piece.isascii() and not piece.isalnum():
            seg_has = False
            continue
        if not seg_has and started:
            nodes = _advance(nodes, _BOUNDARY, sink, budget)
            accepted = accepted or any(accept[node] for node in nodes)
        nodes = _advance(nodes, _token(piece), sink, budget)
        accepted = accepted or any(accept[node] for node in nodes)
        started = True
        seg_has = True
    return (nodes, started, seg_has, char.isascii() and char.isupper()), accepted


def _path_matches(text: str, sink: NameSink) -> bool:
    """Whether any percent-artifact deletion path through ``text`` matches."""
    _, _, accept, _, _ = _automaton(sink)
    budget = [_WORK_BUDGET_PER_CHAR * (len(text) + 1)]
    try:
        nodes = _advance(frozenset({0}), _BOUNDARY, sink, budget)
        initial = (nodes, False, False, False)
        pending: dict[int, set[tuple[frozenset[int], bool, bool, bool]]] = {0: {initial}}
        length = len(text)
        for index in range(length):
            current = pending.pop(index, set())
            char = text[index]
            if char == "%":
                for skip in (0, 1, 2):
                    target = min(index + 1 + skip, length)
                    target_states = pending.setdefault(target, set())
                    target_states.update(current)
                    if len(target_states) > _MAX_PENDING_STATES:
                        raise _UnresolvedName
                continue
            next_states = pending.setdefault(index + 1, set())
            for state in current:
                new_state, matched = _feed(state, char, sink, budget)
                if matched:
                    return True
                next_states.add(new_state)
                if len(next_states) > _MAX_PENDING_STATES:
                    raise _UnresolvedName
        for state in pending.get(length, set()):
            nodes = _advance(state[0], _BOUNDARY, sink, budget)
            if any(accept[node] for node in nodes):
                return True
        return False
    except _UnresolvedName:
        return True


def _malformed_matches(name: str, sink: NameSink) -> bool:
    """Match raw and once-decoded spellings as deletion paths, without caps."""
    if _path_matches(name, sink):
        return True
    decoded = unquote(name)
    return decoded != name and _path_matches(decoded, sink)


def is_secret_name(name: str, *, sink: NameSink) -> bool:
    """Whether ``name`` denotes a secret when read by ``sink``.

    Segment-exact for data; malformed percent artifacts are matched fail-closed linearly.
    """
    if "%" not in name:
        return _segments_denote_secret(name_segments(name), sink)
    return _malformed_matches(name, sink)
