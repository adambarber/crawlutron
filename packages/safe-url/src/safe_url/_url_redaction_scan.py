"""Bounded-decode primitives shared by URL redaction and query admission (#2386).

Decode percent escapes a bounded number of times and fail closed when escapes
outlive the bound; the mask literal and masking sites stay in url_redaction.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from urllib.parse import unquote, unquote_plus

from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion_is_secret_name

_Check = Callable[[str], bool] | None

_SEPARATORS = frozenset("&;")

_DECODE_PASSES = 3

_DETECT_PASSES = 16

_NESTED_PAIR_CHARS = frozenset("%=&;?#")

_NESTING_OVERFLOW = "\x00nested-pair-overflow"


def _decoded(text: str, *, plus: bool, passes: int = _DECODE_PASSES) -> str:
    """Decode percent escapes at most ``passes`` times, stopping once stable."""
    decode = unquote_plus if plus else unquote
    for _ in range(passes):
        decoded = decode(text)
        if decoded == text:
            return decoded
        text = decoded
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
    decode = unquote_plus if plus else unquote
    current = text
    for _ in range(_DETECT_PASSES):
        decoded = decode(current)
        if decoded == current:
            return current, True
        current = decoded
    return current, decode(current) == current


def _beyond_cap_holds(text: str, *, depth: int, predicate: Callable[[str], bool]) -> bool:
    """Whether successive decodes past ``depth`` satisfy ``predicate`` or stay encoded."""
    decoded = _decoded(text, plus=True, passes=depth)
    for _ in range(_DETECT_PASSES):
        if predicate(decoded):
            return True
        further = unquote_plus(decoded)
        if further == decoded:
            return False
        decoded = further
    return True


def _secret_check(name: str, *, sink: NameSink, check: _Check) -> bool:
    """Whether ``name`` is secret, using the caller's predicate when supplied."""
    if check is not None:
        return check(name)
    return _opinion_is_secret_name(name.strip(), sink=sink)


def _name_is_secret_beyond_cap(name: str, *, sink: NameSink, depth: int, check: _Check = None) -> bool:
    """Whether decoding a name past ``depth`` makes it secret, or cannot settle it."""
    return _beyond_cap_holds(name, depth=depth, predicate=lambda d: _secret_check(d, sink=sink, check=check))


def _carries_secret_beyond_cap(value: str, *, sink: NameSink, depth: int, check: _Check = None) -> bool:
    """Whether decoding a value past ``depth`` reveals a secret pair or stays encoded."""
    return _beyond_cap_holds(
        value, depth=depth, predicate=lambda d: _carries_secret_pair(d, sink=sink, check=check)
    )


def _bounded_secret_pair_name(value: str, *, sink: NameSink, depth: int, check: _Check = None) -> str | None:
    """The first secret pair name revealed within ``depth`` decodes, or None."""
    if _NESTED_PAIR_CHARS.isdisjoint(value):
        return None
    decoded = value
    for _ in range(depth):
        decoded = unquote_plus(decoded)
        found = _first_secret_pair_name(decoded, sink=sink, check=check)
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
    for name in _nested_pair_names(decoded):
        if name == _NESTING_OVERFLOW:
            return name
        if _secret_check(name, sink=sink, check=check):
            return name
    return None


def _nested_pair_names(decoded: str) -> Iterator[str]:
    """Every pair name at every nesting depth, bounded and failing closed."""
    stack = [(decoded, _DETECT_PASSES)]
    while stack:
        text, depth = stack.pop()
        for chunk in text.replace(";", "&").replace("?", "&").replace("#", "&").split("&"):
            name, equals, value = chunk.partition("=")
            if not equals:
                continue
            if name:
                yield name
            if "=" in value:
                if depth <= 1:
                    yield _NESTING_OVERFLOW
                else:
                    stack.append((value, depth - 1))
