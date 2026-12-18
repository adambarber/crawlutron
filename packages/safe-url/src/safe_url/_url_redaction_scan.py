"""Bounded-decode primitives shared by URL redaction and query admission (#2386).

Decode percent escapes a bounded number of times and fail closed when escapes
outlive the bound; the mask literal and masking sites stay in url_redaction.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from urllib.parse import unquote

from safe_url import secret_name_opinion
from safe_url.secret_name_opinion import NameSink

_Check = Callable[[str], bool] | None

_SEPARATORS = frozenset("&;#?")

_DECODE_PASSES = 3

_DETECT_PASSES = 16

_NESTED_PAIR_CHARS = frozenset("%=&;?#")

_NESTING_OVERFLOW = "\x00nested-pair-overflow"

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

_MASKED_VALUE_TAIL = frozenset("\"'<|`{}\\^>)]},.;:")


def _percent_byte(text: str, index: int) -> int | None:
    """The byte value of a ``%XX`` escape at ``index``, or None when it is not one."""
    if (
        index + 2 >= len(text)
        or text[index] != "%"
        or text[index + 1] not in _HEX_DIGITS
        or text[index + 2] not in _HEX_DIGITS
    ):
        return None
    return int(text[index + 1 : index + 3], 16)


def _escaped_utf8_char(text: str, start: int) -> tuple[str, int] | None:
    """Decode one percent-encoded UTF-8 sequence at ``start``, or None when invalid."""
    first = _percent_byte(text, start)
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
        value = _percent_byte(text, scan)
        if value is None:
            return None
        raw_bytes.append(value)
        scan += 3
    try:
        return raw_bytes.decode("utf-8"), scan - start
    except UnicodeDecodeError:
        return None


def _decode_literal_percent(text: str) -> str:
    """Decode percent escapes, leaving invalid UTF-8 sequences literal instead of replacing (#2386)."""
    pieces: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        decoded = _escaped_utf8_char(text, index) if text[index] == "%" else None
        if decoded is None:
            pieces.append(text[index])
            index += 1
            continue
        char, consumed = decoded
        pieces.append(char)
        index += consumed
    return "".join(pieces)


def _decode_once(text: str, *, plus: bool) -> str:
    """Decode one percent layer without corrupting malformed UTF-8 escapes (#2386)."""
    if plus and "+" in text:
        text = text.replace("+", " ")
    if "%" not in text:
        return text
    decoded = unquote(text)
    if "\ufffd" not in decoded:
        return decoded
    return _decode_literal_percent(text)


def _decoded_states(value: str, *, plus: bool, passes: int) -> Iterator[str]:
    """Each distinct bounded-decode state, stopping once stable."""
    state = value
    yielded = False
    for _ in range(passes):
        further = _decode_once(state, plus=plus)
        if further == state:
            if not yielded:
                yield state
            return
        yield further
        yielded = True
        state = further


def _decoded(text: str, *, plus: bool, passes: int = _DECODE_PASSES) -> str:
    """Decode percent escapes at most ``passes`` times, stopping once stable."""
    for state in _decoded_states(text, plus=plus, passes=passes):
        text = state
    return text


def _query_chunks(query: str) -> Iterator[tuple[str, str]]:
    """Yield each raw query chunk paired with the separator that follows it."""
    start = 0
    for index, char in enumerate(query):
        if char in _SEPARATORS:
            yield query[start:index], char
            start = index + 1
    yield query[start:], ""


def _decoded_for_detection(text: str, *, plus: bool) -> tuple[str, bool]:
    """Decode to stability for detection, bounded by ``_DETECT_PASSES``.

    The flag is False when escapes still change the text at the bound (fail closed).
    """
    current = text
    for _ in range(_DETECT_PASSES):
        decoded = _decode_once(current, plus=plus)
        if decoded == current:
            return current, True
        current = decoded
    return current, _decode_once(current, plus=plus) == current


def _beyond_cap_holds(text: str, *, depth: int, predicate: Callable[[str], bool]) -> bool:
    """Whether successive decodes past ``depth`` satisfy ``predicate`` or stay encoded."""
    decoded = _decoded(text, plus=True, passes=depth)
    for _ in range(_DETECT_PASSES):
        if predicate(decoded):
            return True
        further = _decode_once(decoded, plus=True)
        if further == decoded:
            return False
        decoded = further
    return True


def _secret_check(name: str, *, sink: NameSink, check: _Check) -> bool:
    """Whether ``name`` is secret, using the caller's predicate when supplied."""
    if check is not None:
        return check(name)
    return secret_name_opinion.is_secret_name(name.strip(), sink=sink)


def _name_is_secret_beyond_cap(name: str, *, sink: NameSink, depth: int, check: _Check = None) -> bool:
    """Whether decoding a name past ``depth`` makes it secret, or cannot settle it."""
    if _NESTED_PAIR_CHARS.isdisjoint(name):
        return False
    return _beyond_cap_holds(name, depth=depth, predicate=lambda d: _secret_check(d, sink=sink, check=check))


def _carries_secret_beyond_cap(value: str, *, sink: NameSink, depth: int, check: _Check = None) -> bool:
    """Whether decoding a value past ``depth`` reveals a secret pair or stays encoded."""
    if _NESTED_PAIR_CHARS.isdisjoint(value):
        return False
    return _beyond_cap_holds(
        value, depth=depth, predicate=lambda d: _carries_secret_pair(d, sink=sink, check=check)
    )


def _bounded_secret_pair_name(value: str, *, sink: NameSink, depth: int, check: _Check = None) -> str | None:
    """The first secret pair name revealed within ``depth`` decodes, or None."""
    if _NESTED_PAIR_CHARS.isdisjoint(value):
        return None
    for state in _decoded_states(value, plus=True, passes=depth):
        found = _first_secret_pair_name(state, sink=sink, check=check)
        if found is not None:
            return found
    return None


def _carries_a_nested_secret_pair(value: str, *, sink: NameSink, depth: int = _DECODE_PASSES) -> bool:
    """Whether a bounded-decoded value holds a ``name=value`` pair whose name is secret.

    Punctuation alone is not a pair: a lone separator leaves a chunk with no ``=``, and a
    chunk with no ``=`` has no value to mask.
    """
    return _bounded_secret_pair_name(value, sink=sink, depth=depth) is not None


def _carries_secret_pair(decoded: str, *, sink: NameSink, check: _Check = None) -> bool:
    """Whether a decoded value holds any ``name=value`` chunk whose name is secret."""
    return _first_secret_pair_name(decoded, sink=sink, check=check) is not None


def _first_secret_pair_name(decoded: str, *, sink: NameSink, check: _Check = None) -> str | None:
    """The first secret pair name at any nesting depth, or None."""
    if "=" not in decoded:
        return None
    for name in _nested_pair_names(decoded):
        if name == _NESTING_OVERFLOW:
            return name
        if _secret_check(name, sink=sink, check=check):
            return name
    return None


def _first_unmasked_secret_pair_name(
    decoded: str, *, sink: NameSink, skip_value: str, check: _Check = None
) -> str | None:
    """The first secret pair name whose value is not ``skip_value``, or None."""
    if "=" not in decoded:
        return None
    for name, value in _nested_pairs(decoded):
        if name == _NESTING_OVERFLOW:
            return name
        if value == skip_value:
            continue
        tail = value[len(skip_value) :]
        if value.startswith(skip_value) and tail and (tail[0].isspace() or tail[0] in _MASKED_VALUE_TAIL):
            continue
        if _secret_check(name, sink=sink, check=check):
            return name
    return None


def _nested_pairs(decoded: str) -> Iterator[tuple[str, str]]:
    """Every pair name and value at every nesting depth, bounded and failing closed."""
    stack = [(decoded, _DETECT_PASSES)]
    while stack:
        text, depth = stack.pop()
        for chunk in text.replace(";", "&").replace("?", "&").replace("#", "&").split("&"):
            name, equals, value = chunk.partition("=")
            if not equals:
                continue
            if name:
                yield name, value
            if "=" in value:
                if depth <= 1:
                    yield _NESTING_OVERFLOW, value
                else:
                    stack.append((value, depth - 1))


def _nested_pair_names(decoded: str) -> Iterator[str]:
    """Every pair name at every nesting depth, bounded and failing closed."""
    for name, _value in _nested_pairs(decoded):
        yield name
