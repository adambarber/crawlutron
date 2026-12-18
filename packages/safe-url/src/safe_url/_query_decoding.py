"""Literal percent decoding shared by URL redaction and query canonicalization (#2386).

Invalid UTF-8 percent escapes stay literal rather than becoming U+FFFD, so a
secret-looking query name keeps its spelling through admission and redaction.
"""

from __future__ import annotations

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def percent_byte(text: str, index: int) -> int | None:
    """The byte value of a ``%XX`` escape at ``index``, or None when it is not one."""
    if (
        index + 2 >= len(text)
        or text[index] != "%"
        or text[index + 1] not in _HEX_DIGITS
        or text[index + 2] not in _HEX_DIGITS
    ):
        return None
    return int(text[index + 1 : index + 3], 16)


def escaped_utf8_char(text: str, start: int) -> tuple[str, int] | None:
    """Decode one percent-encoded UTF-8 sequence at ``start``, or None when invalid."""
    first = percent_byte(text, start)
    if first is None:
        return None
    if first < 0x80:
        return chr(first), 3
    if 0xC2 <= first <= 0xDF:
        need = 2
    elif 0xE0 <= first <= 0xEF:
        need = 3
    elif 0xF0 <= first <= 0xF4:
        need = 4
    else:
        return None
    raw_bytes = bytearray([first])
    scan = start + 3
    for _ in range(need - 1):
        value = percent_byte(text, scan)
        if value is None:
            return None
        raw_bytes.append(value)
        scan += 3
    try:
        return raw_bytes.decode("utf-8"), scan - start
    except UnicodeDecodeError:
        return None


def decode_literal_percent(text: str) -> str:
    """Decode percent escapes, leaving invalid UTF-8 sequences literal instead of replacing."""
    pieces: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        decoded = escaped_utf8_char(text, index) if text[index] == "%" else None
        if decoded is None:
            pieces.append(text[index])
            index += 1
            continue
        char, consumed = decoded
        pieces.append(char)
        index += consumed
    return "".join(pieces)


def decode_query_component(text: str) -> str:
    """Decode one query name or value: ``+`` is space, then literal percent escapes."""
    return decode_literal_percent(text.replace("+", " "))


def has_malformed_percent(text: str) -> bool:
    """Whether ``text`` holds a ``%`` that is not a valid UTF-8 percent escape."""
    index = 0
    length = len(text)
    while index < length:
        if text[index] != "%":
            index += 1
            continue
        decoded = escaped_utf8_char(text, index)
        if decoded is None:
            return True
        index += decoded[1]
    return False
