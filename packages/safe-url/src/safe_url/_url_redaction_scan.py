"""Bounded-decode primitives shared by URL redaction and query admission (#2386).

Decode percent escapes a bounded number of times and fail closed when escapes
outlive the bound; one home for the shared redaction and admission scan helpers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from html.entities import html5 as _HTML5_ENTITIES
from urllib.parse import unquote

from safe_url import secret_name_opinion
from safe_url._query_decoding import decode_literal_percent as _decode_literal_percent
from safe_url.secret_name_opinion import NameSink

_Check = Callable[[str], bool] | None

_SEPARATORS = frozenset("&;")

_DECODE_PASSES = 3

_DETECT_PASSES = 16

_NESTED_PAIR_CHARS = frozenset("%=&;?#")

_NESTING_OVERFLOW = "\x00nested-pair-overflow"

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

_PAIR_VALUE_TERMINATORS = frozenset("\"'<|`{}\\^")

_CLOSED_ENVELOPE_CHARS = frozenset("\"')]},.;:>")

_HTML_ENTITY_STEMS = frozenset(key.rstrip(";").lower() for key in _HTML5_ENTITIES)


def _ends_a_pair_value(char: str) -> bool:
    """True for a character that ends a pair's value rather than continuing it."""
    if char.isspace() or char == ">" or char in "&#;" or char in _PAIR_VALUE_TERMINATORS:
        return True
    return ord(char) < 32 or ord(char) == 127


def _html_entity_end(text: str, index: int) -> int | None:
    """Index just past an HTML character reference at ``index``, or None."""
    cursor = index + 1
    length = len(text)
    if cursor >= length:
        return None
    if text[cursor] == "#":
        cursor += 1
        start = cursor
        if cursor < length and text[cursor] in "xX":
            cursor += 1
            start = cursor
            while cursor < length and text[cursor] in _HEX_DIGITS:
                cursor += 1
        else:
            while cursor < length and text[cursor].isdigit():
                cursor += 1
    else:
        start = cursor
        while cursor < length and text[cursor].isascii() and text[cursor].isalnum():
            cursor += 1
    if cursor > start and cursor < length and text[cursor] == ";":
        return cursor + 1
    return None


def _secret_value_end(text: str, start: int) -> int:
    """End of a secret-named value after name classification (#2386).

    ``?`` and ``;`` continue a secret value; an entity ``&...;`` continues it; a plain
    ``&`` starts the next pair, and URL/envelope terminators end it.
    """
    index = start
    length = len(text)
    while index < length:
        char = text[index]
        if char == "#" or char.isspace() or char == ">" or char in _PAIR_VALUE_TERMINATORS:
            break
        if ord(char) < 32 or ord(char) == 127:
            break
        if char == "&":
            entity_end = _html_entity_end(text, index)
            if entity_end is None:
                break
            index = entity_end
            continue
        index += 1
    return index


def _query_secret_value_end(text: str, start: int) -> int:
    """End of a query secret value: through ``?``/``;``/entities until the next pair."""
    index = start
    length = len(text)
    while index < length:
        if text[index] != "&":
            index += 1
            continue
        entity_end = _html_entity_end(text, index)
        if entity_end is None:
            break
        index = entity_end
    return index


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
    index = 0
    length = len(query)
    while index < length:
        char = query[index]
        if char == "&":
            entity_end = _html_entity_end(query, index)
            if entity_end is not None:
                index = entity_end
                continue
        if char in _SEPARATORS:
            yield query[start:index], char
            start = index + 1
        index += 1
    yield query[start:], ""


def _split_query_fields(query: str) -> list[str]:
    """Split a query on plain ``&`` only, keeping entity ``&...;`` runs inside a field."""
    fields: list[str] = []
    start = 0
    index = 0
    length = len(query)
    while index < length:
        if query[index] == "&":
            entity_end = _html_entity_end(query, index)
            if entity_end is not None:
                index = entity_end
                continue
            fields.append(query[start:index])
            start = index + 1
        index += 1
    fields.append(query[start:])
    return [field for field in fields if field]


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


def _name_embeds_secret_pair(name: str, *, sink: NameSink, depth: int) -> bool:
    """Whether ``name`` embeds a secret pair, failing closed beyond the cap."""
    if _NESTED_PAIR_CHARS.isdisjoint(name):
        return False
    return (
        _carries_secret_pair(name, sink=sink)
        or _carries_a_nested_secret_pair(name, sink=sink, depth=depth)
        or _carries_secret_beyond_cap(name, sink=sink, depth=depth)
    )


def _secret_name_state(
    name: str,
    *,
    sink: NameSink,
    depth: int,
    check: Callable[[str], bool] | None = None,
) -> str | None:
    """The first bounded-decoded name state that is secret, or None (#2386)."""
    for state in _decoded_states(name, plus=True, passes=depth):
        if _secret_check(state, sink=sink, check=check):
            return state
    return None


def _nested_parameter_name(
    value: str, *, sink: NameSink, depth: int, check: _Check, marker: str
) -> str | None:
    """The bounded-decoded nested pair name, failing closed on nesting overflow."""
    found = _bounded_secret_pair_name(value, sink=sink, depth=depth, check=check)
    return marker if found == _NESTING_OVERFLOW else found


def _secret_parameter_name(
    chunk: str,
    *,
    sink: NameSink,
    depth: int,
    check: _Check,
    marker: str,
) -> str | None:
    """The secret parameter a raw query chunk carries, or None when quiet."""
    raw_name, equals, raw_value = chunk.partition("=")
    if not equals:
        nested = _nested_parameter_name(chunk, sink=sink, depth=depth, check=check, marker=marker)
        if nested is not None:
            return nested
        state = _secret_name_state(chunk, sink=sink, depth=depth, check=check)
        if state is not None:
            return state
        if _beyond_cap_holds(
            chunk,
            depth=depth,
            predicate=lambda candidate: (
                _secret_check(candidate, sink=sink, check=check)
                or _bounded_secret_pair_name(candidate, sink=sink, depth=1, check=check) is not None
            ),
        ):
            return marker
        return None
    nested = _nested_parameter_name(raw_name, sink=sink, depth=depth, check=check, marker=marker)
    if nested is not None:
        return nested
    state = _secret_name_state(raw_name, sink=sink, depth=depth, check=check)
    if state is not None:
        return state
    if _name_is_secret_beyond_cap(raw_name, sink=sink, depth=depth, check=check):
        return marker
    nested = _nested_parameter_name(raw_value, sink=sink, depth=depth, check=check, marker=marker)
    if nested is not None:
        return nested
    if _carries_secret_beyond_cap(raw_value, sink=sink, depth=depth, check=check):
        return marker
    return None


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


def _is_closed_envelope_suffix(rest: str) -> bool:
    """Whether ``rest`` after the mask is only closing JSON envelope bytes."""
    if not rest:
        return True
    if not _ends_a_pair_value(rest[0]) or "=" in rest:
        return False
    tail = rest[1:]
    return not tail or all(char in _CLOSED_ENVELOPE_CHARS for char in tail)


def _is_clean_pair_continuation(rest: str, *, marker: str, sink: NameSink) -> bool:
    """Whether ``rest`` is only clean following query pairs, never an entity tail."""
    forbidden = frozenset(";#?\"'<>|`{}\\^")
    for segment in rest.split("&")[1:]:
        if not segment or any(char in forbidden or char.isspace() for char in segment):
            return False
        if ord(segment[0]) < 32 or ord(segment[-1]) < 32:
            return False
        name, equals, value = segment.partition("=")
        if not name or (equals and "=" in value):
            return False
        lowered = name.lower()
        if any(lowered[:end] in _HTML_ENTITY_STEMS for end in range(1, min(len(lowered), 40) + 1)):
            return False
        if _secret_check(name, sink=sink, check=None):
            if not (equals and value == marker):
                return False
    return True


def _value_is_already_masked(value: str, skip_value: str) -> bool:
    """Whether a pair's own value is the mask plus at most a closed envelope."""
    if not value.startswith(skip_value):
        return False
    return _is_closed_envelope_suffix(value[len(skip_value) :])


def _pair_chunks(text: str) -> Iterator[tuple[str, str]]:
    """Yield ``(name, value)`` for each pair chunk, keeping semicolon tails attached."""
    for chunk in text.replace("?", "&").replace("#", "&").split("&"):
        parts = chunk.split(";")
        current = [parts[0]]
        for part in parts[1:]:
            if "=" in part:
                yield from _partition_pair(";".join(current))
                current = [part]
            else:
                current.append(part)
        yield from _partition_pair(";".join(current))


def _partition_pair(chunk: str) -> Iterator[tuple[str, str]]:
    """Yield the chunk's pair when it has an ``=``."""
    name, equals, value = chunk.partition("=")
    if equals:
        yield name, value


def _first_unmasked_secret_pair_name(
    decoded: str, *, sink: NameSink, skip_value: str, check: _Check = None
) -> str | None:
    """The first secret pair name whose value is not exactly masked, or None."""
    if "=" not in decoded:
        return None
    for name, value in _nested_pairs(decoded):
        if name == _NESTING_OVERFLOW:
            return name
        if _secret_check(name, sink=sink, check=check) and not _value_is_already_masked(value, skip_value):
            return name
    return None


def _has_open_marker_tail(text: str, marker: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """Whether a masked marker occurrence is followed by a non-envelope tail."""
    start = 0
    while (found := text.find(marker, start)) >= 0:
        prefix = text[:found]
        rest = text[found + len(marker) :]
        if rest and not _allowed_after_marker(prefix, rest, marker=marker, sink=sink):
            return True
        start = found + len(marker)
    return False


def _allowed_after_marker(prefix: str, rest: str, *, marker: str, sink: NameSink = NameSink.LOG) -> bool:
    """Whether bytes after a mask are a closed envelope, whitespace, or a clean next pair."""
    head = rest[0]
    if head.isspace():
        return True
    if head == "@":
        return not prefix or prefix.endswith("://") or prefix.endswith("//")
    if head == "&":
        return _is_clean_pair_continuation(rest, marker=marker, sink=sink)
    return _is_closed_envelope_suffix(rest)


def _log_safe(text: str) -> str:
    """Escape controls so a redacted value can never forge a log line (#1414)."""
    flat = text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return "".join(_escaped(ch) for ch in flat)


def _escaped(ch: str) -> str:
    """One character: C0, DEL, C1 and U+2028/U+2029 become visible escapes."""
    code = ord(ch)
    if code < 32 or code == 127 or 0x80 <= code <= 0x9F:
        return f"\\x{code:02x}"
    if code in (0x2028, 0x2029):
        return f"\\u{code:04x}"
    return ch


def _nested_pairs(decoded: str) -> Iterator[tuple[str, str]]:
    """Every pair name and value at every nesting depth, bounded and failing closed."""
    stack = [(decoded, _DETECT_PASSES)]
    while stack:
        text, depth = stack.pop()
        for name, value in _pair_chunks(text):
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


def _secret_pair_values(text: str, *, sink: NameSink, marker: str) -> tuple[str, ...]:
    """Raw values of secret-named pairs in ``text`` for echo fail-closed checks (#2386)."""
    found: list[str] = []
    for state in _decoded_states(text, plus=True, passes=_DECODE_PASSES):
        for name, value in _nested_pairs(state):
            if name == _NESTING_OVERFLOW:
                continue
            if (
                value
                and value != marker
                and _secret_check(name, sink=sink, check=None)
                and value not in found
            ):
                found.append(value)
    return tuple(found)
