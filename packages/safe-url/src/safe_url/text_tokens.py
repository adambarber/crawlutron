"""Userinfo span and non-URL pair-name scanning for the text redaction pass."""

from __future__ import annotations

from safe_url import text_delimiters as _delims
from safe_url.secret_name_opinion import (
    NameSink,
    _NameClass,
    classify_name,
)
from safe_url.secret_name_opinion import is_secret_name as _opinion

__all__ = []

_FIELD_SEPARATOR = "&"


def _valueless_candidate(piece: str) -> bool:
    if piece.isalnum():
        return False
    if any(not char.isascii() for char in piece):
        return True
    if any(char in "#?;&%" for char in piece):
        return True
    if "@" in piece or ":" in piece[:-1]:
        return True
    return False


def _pair_secret(text: str, sink: NameSink) -> bool:
    """One non-URL token carries a secret pair name or valueless secret name."""
    if not any(map(str.isalpha, text)):
        return False
    at = text.rfind("@")
    if at >= 0 and ":" in text[:at]:
        return True
    for piece in text.split(_FIELD_SEPARATOR):
        if not piece:
            continue
        if any(char in piece for char in "=:"):
            has_equal = "=" in piece
            for name in _delims._pair_key_names(piece):
                stripped = _delims._strip_outer_wrappers(name)
                if not has_equal and classify_name(stripped) is _NameClass.QUIET:
                    continue
                if _opinion(stripped, sink=sink):
                    return True
        elif _valueless_candidate(piece) and _opinion(piece, sink=sink):
            return True
    return False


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
