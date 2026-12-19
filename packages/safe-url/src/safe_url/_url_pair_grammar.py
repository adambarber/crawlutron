"""One pair grammar chokepoint: HTML entity validity, semicolon naming and markup spans (#2386)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from html.entities import html5 as _HTML5_ENTITIES
from urllib.parse import quote

from safe_url.secret_name_opinion import NameSink, is_secret_name

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")

_CLOSED_ENVELOPE_CHARS = frozenset("\"')]},.;:>")

_HTML_ENTITY_STEMS = frozenset(key.rstrip(";").lower() for key in _HTML5_ENTITIES)

_PAIR_VALUE_TERMINATORS = frozenset("\"'<|`{}\\^")


def _html_entity_end(text: str, index: int) -> int | None:
    """Index just past a real HTML5 character reference at ``index``, or None."""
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
        if cursor > start and cursor < length and text[cursor] == ";":
            return cursor + 1
        return None
    start = cursor
    while cursor < length and text[cursor].isascii() and text[cursor].isalnum():
        cursor += 1
    if cursor < length and text[cursor] == ";" and text[start : cursor + 1] in _HTML5_ENTITIES:
        return cursor + 1
    return None


def _semicolon_continues_name(text: str, index: int) -> bool:
    """True when ``;`` at ``index`` belongs to a name that reaches an ``=``."""
    cursor = index
    while cursor < len(text) and text[cursor] == ";":
        cursor += 1
    return cursor < len(text) and text[cursor] == "="


def _semicolon_separates(text: str, *, index: int, chunk_start: int, sink: NameSink = NameSink.LOG) -> bool:
    """Whether ``;`` separates well-formed pairs rather than naming one (#2386)."""
    prefix = text[chunk_start:index]
    if prefix and "=" not in prefix and is_secret_name(prefix.partition("=")[0].strip(), sink=sink):
        return False
    cursor = index + 1
    length = len(text)
    while cursor < length and text[cursor] not in "&#":
        if text[cursor] == ";" and not _semicolon_continues_name(text, cursor):
            break
        cursor += 1
    right = text[index + 1 : cursor]
    right_name, equals, _value = right.partition("=")
    return bool(equals) and bool(right_name)


def _strip_closed_suffix(text: str) -> str:
    """Strip trailing closed-envelope bytes from a continuation before checking pairs."""
    index = len(text)
    while index > 1 and text[index - 1] in _CLOSED_ENVELOPE_CHARS and text[index - 1] != "]":
        index -= 1
    return text[:index]


def _semicolon_chunks(chunk: str) -> list[str]:
    """Split a chunk at semicolons that separate well-formed pairs only."""
    pieces: list[str] = []
    start = 0
    index = 0
    while index < len(chunk):
        if chunk[index] == ";" and _semicolon_separates(chunk, index=index, chunk_start=start):
            pieces.append(chunk[start:index])
            start = index + 1
        index += 1
    pieces.append(chunk[start:])
    return pieces


_PAIR_MARKERS = frozenset("?&#;")  # a fragment's pairs are pairs too (`#token=x`)


def _ends_a_pair_name(char: str) -> bool:
    """True for a character that ends a pair's name: the ``=``, a marker, or a space."""
    return char == "=" or char in _PAIR_MARKERS or char.isspace()


def _masked_path(
    path: str, *, mask_path: bool, sink: NameSink, mask_pairs: Callable[..., str], marker: str
) -> str:
    """The path with matrix-secret pairs masked; encoded secrets fail closed whole."""
    if mask_path and path.strip("/"):
        return f"/{marker}"
    prefix = "/" if path.startswith("/") else ""
    masked = mask_pairs(path[len(prefix) :], sink=sink)
    if masked == marker:
        return f"{prefix or '/'}{marker}"
    return f"{prefix}{masked}"


def _starts_protocol_relative(text: str, index: int) -> bool:
    """True when a schemeless ``//`` run begins at ``index``: the door's other span."""
    return text.startswith("//", index)


_URL_TERMINATORS = frozenset("\"'<|`{}\\^")  # never part of a URL, so they end a span


def _continues_a_scheme(char: str) -> bool:
    """True when ``char`` is a legal scheme character (RFC 3986 3.1)."""
    return char.isascii() and (char.isalnum() or char in "+.-")


def _scheme_run_end(text: str, start: int) -> int:
    """Index just past a URL scheme's own characters at ``start`` (``start`` when none)."""
    length = len(text)
    if not (text[start].isascii() and text[start].isalpha()):
        return start
    scan = start + 1
    while scan < length and _continues_a_scheme(text[scan]):
        scan += 1
    return scan


def _ends_a_url_span(char: str) -> bool:
    """True for a character no URL carries unencoded, so a span must stop before it."""
    return char.isspace() or char in _URL_TERMINATORS or ord(char) < 32 or ord(char) == 127


def _starts_a_nested_link(text: str, index: int) -> bool:
    """True when a complete ``scheme://`` begins at ``index`` inside an existing span.

    A scheme starts at a run boundary, so the backward test keeps the scan linear.
    """
    previous = text[index - 1]
    if _continues_a_scheme(previous):
        return False
    run_end = _scheme_run_end(text, index)
    return run_end > index and text[run_end : run_end + 3] == "://" and run_end + 3 < len(text)


def _span_must_stop(text: str, index: int) -> bool:
    """True when the URL span under scan ends at ``index`` (#660).

    A span ends at a character no URL carries, or where a nested ``scheme://`` starts.
    """
    if _ends_a_url_span(text[index]):
        return True
    return index > 0 and (_starts_a_nested_link(text, index) or _starts_protocol_relative(text, index))


def _escaped(ch: str) -> str:
    """One character: C0, DEL, C1 and U+2028/U+2029 become visible escapes."""
    code = ord(ch)
    if code < 32 or code == 127 or 0x80 <= code <= 0x9F:
        return f"\\x{code:02x}"
    if code in (0x2028, 0x2029):
        return f"\\u{code:04x}"
    return ch


def _is_benign_fragment(prefix: str, rest: str) -> bool:
    """Whether ``#fragment`` after a URL mask is plain and carries no pair grammar."""
    fragment = rest[1:]
    return (
        "://" in prefix
        and bool(fragment)
        and all(char.isascii() and (char.isalnum() or char in "._~-/") for char in fragment)
    )


def _escape_nested_delimiters(text: str) -> str:
    """Re-encode fragment and whitespace delimiters decoded from a nested value (#2386)."""
    return "".join(
        quote(char, safe="") if char == "#" or char.isspace() or ord(char) < 32 or ord(char) == 127 else char
        for char in text
    )


def _masked_netloc(netloc: str, marker: str) -> str:
    """The netloc with userinfo masked; host and port survive verbatim."""
    userinfo, _, hostport = netloc.rpartition("@")
    if not userinfo:
        return hostport
    return f"{marker}@{hostport}"


def _markup_segments(text: str) -> Iterator[str]:
    """Yield tag and non-tag segments, preserving every byte in order."""
    pos = 0
    length = len(text)
    while pos < length:
        open_index = text.find("<", pos)
        if open_index < 0:
            yield text[pos:]
            return
        if open_index > pos:
            yield text[pos:open_index]
        index = open_index + 1
        quote = ""
        while index < length:
            char = text[index]
            if quote:
                if char == quote:
                    quote = ""
            elif char in "\"'":
                quote = char
            elif char == ">":
                index += 1
                break
            index += 1
        yield text[open_index:index]
        pos = index


def _ends_a_pair_value(char: str) -> bool:
    """True for a character that ends a pair's value rather than continuing it."""
    if char.isspace() or char == ">" or char in "&#;" or char in _PAIR_VALUE_TERMINATORS:
        return True
    return ord(char) < 32 or ord(char) == 127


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
    body = _strip_closed_suffix(rest)
    for segment in body.split("&")[1:]:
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
        if is_secret_name(name.strip(), sink=sink):
            if not (equals and value == marker):
                return False
    return True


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
    if head == "/":
        return prefix.endswith("://") and not rest.startswith("//")
    if head == "#":
        return _is_benign_fragment(prefix, rest)
    if head == "?" and "://" in prefix and prefix.endswith("/"):
        return _is_clean_pair_continuation("&" + rest[1:], marker=marker, sink=sink)
    if head == "&":
        return _is_clean_pair_continuation(rest, marker=marker, sink=sink)
    return _is_closed_envelope_suffix(rest)


def _open_marker_tail_in_markup(text: str, marker: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """Whether any tag, non-tag segment, or marker-adjacent markup carries an open tail."""
    start = 0
    while (found := text.find(marker, start)) >= 0:
        if text[found + len(marker) :].startswith("<"):
            return True
        start = found + len(marker)
    segments = list(_markup_segments(text))
    for index, segment in enumerate(segments):
        if marker not in segment:
            continue
        if _has_open_marker_tail(segment, marker, sink=sink):
            return True
        if not segment.startswith("<"):
            continue
        if (
            not segment.endswith(">")
            or len(segment) < 2
            or not (segment[1].isascii() and (segment[1].isalpha() or segment[1] in "/!?"))
        ):
            return True
        marker_end = segment.find(marker) + len(marker)
        if marker_end != len(segment) and segment[marker_end] not in "\"'>":
            continue
        for later in segments[index + 1 :]:
            if later.startswith("<"):
                if len(later) < 2 or not (later[1].isascii() and (later[1].isalpha() or later[1] in "/!?")):
                    return True
                if not later.endswith(">"):
                    return True
                continue
            if ">" in later:
                return True
    return False
