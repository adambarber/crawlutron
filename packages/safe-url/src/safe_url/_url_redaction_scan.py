"""Bounded-decode primitives shared by URL redaction and query admission (#2386).

Decode percent escapes a bounded number of times and fail closed when escapes
outlive the bound; one home for the shared redaction and admission scan helpers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from urllib.parse import unquote

from safe_url import secret_name_opinion
from safe_url._query_decoding import decode_literal_percent as _decode_literal_percent
from safe_url._url_pair_grammar import (
    _PAIR_VALUE_TERMINATORS,
    _escaped,
    _html_entity_end,
    _is_closed_envelope_suffix,
    _semicolon_chunks,
    _semicolon_separates,
)
from safe_url.secret_name_opinion import NameSink

_Check = Callable[[str], bool] | None

_SEPARATORS = frozenset("&;")

_DECODE_PASSES = 3

_DETECT_PASSES = 16

_NESTED_PAIR_CHARS = frozenset("%=&;?#")

_NESTING_OVERFLOW = "\x00nested-pair-overflow"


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
        elif char == ";" and not _semicolon_separates(query, index=index, chunk_start=start):
            index += 1
            continue
        if char in _SEPARATORS:
            yield query[start:index], char
            start = index + 1
        index += 1
    yield query[start:], ""


def _field_carries_secret(text: str) -> bool:
    """Whether a query field holds a secret-named pair at any nesting depth."""
    for state in _decoded_states(text, plus=True, passes=_DECODE_PASSES):
        if _first_secret_pair_name(state, sink=NameSink.LOG) is not None:
            return True
    return False


def _split_query_fields(query: str) -> list[str]:
    """Split on ``&`` while keeping a real entity inside a secret-bearing field."""
    fields: list[str] = []
    start = 0
    index = 0
    length = len(query)
    while index < length:
        if query[index] == "&":
            entity_end = _html_entity_end(query, index)
            if entity_end is not None and _field_carries_secret(query[start:index]):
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


def _secret_collision_name(query: str, *, sink: NameSink, check: _Check, marker: str) -> str | None:
    """First secret field name behind a raw ``&`` whose field name carries a semicolon."""
    for field in query.split("&")[1:]:
        raw_name = field.partition("=")[0]
        if ";" not in raw_name or not raw_name:
            continue
        found = _secret_name_state(raw_name, sink=sink, depth=_DECODE_PASSES, check=check)
        if found is not None:
            return found
        if _name_is_secret_beyond_cap(raw_name, sink=sink, depth=_DECODE_PASSES, check=check):
            return marker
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


def _value_is_already_masked(value: str, skip_value: str) -> bool:
    """Whether a pair's own value is the mask plus at most a closed envelope."""
    if not value.startswith(skip_value):
        return False
    return _is_closed_envelope_suffix(value[len(skip_value) :])


def _pair_chunks(text: str) -> Iterator[tuple[str, str]]:
    """Yield ``(name, value)`` for each pair chunk, keeping non-pair semicolon tails."""
    pieces: list[str] = []
    for chunk in text.replace("?", "&").replace("#", "&").split("&"):
        pieces.extend(_semicolon_chunks(chunk))
    position = 0
    while position < len(pieces):
        piece = pieces[position]
        if "=" not in piece and position + 1 < len(pieces) and pieces[position + 1].startswith("="):
            yield piece, pieces[position + 1][1:]
            position += 2
            continue
        yield from _partition_pair(piece)
        position += 1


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


def _log_safe(text: str) -> str:
    """Escape controls so a redacted value can never forge a log line (#1414)."""
    flat = text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return "".join(_escaped(ch) for ch in flat)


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


def _echoes_a_secret(text: str, joined: str, *, sink: NameSink, marker: str) -> bool:
    """Whether a masked join still carries the leading token of a raw secret value."""
    return any(
        value.split()[0] in joined
        for value in _secret_pair_values(text, sink=sink, marker=marker)
        if value.split()
    )


def _secret_pair_values(text: str, *, sink: NameSink, marker: str) -> tuple[str, ...]:
    """Raw values of secret-named pairs in ``text`` for echo fail-closed checks (#2386)."""
    found: list[str] = []
    for state in _decoded_states(text, plus=True, passes=_DECODE_PASSES):
        for name, value in _nested_pairs(state):
            if name == _NESTING_OVERFLOW:
                continue
            if (
                value
                and not value.startswith(marker)
                and _secret_check(name, sink=sink, check=None)
                and value not in found
            ):
                found.append(value)
    return tuple(found)
