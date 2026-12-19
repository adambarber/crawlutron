"""URL redaction for log lines: the ONE chokepoint (#599).

Every log/serial form routes through :func:`redact_url`; component closing uses a
bounded decode closure and fails closed whole on instability or structure drift.
"""

from __future__ import annotations

from html import unescape as _html_unescape
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit

from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion_is_secret_name

_REDACTED = "[REDACTED]"
_UNPARSEABLE_URL = "<unparseable-url>"

_DECODE_BOUND = 4
_DECODE_STEPS = (unquote_plus, unquote, _html_unescape)
_STRUCTURE_CHARS = ("=", "&", ";", "?", "#")
_EQUALS = "="
_AMPERSAND = "&"
_SEMICOLON = ";"
_PERCENT = "%"
_QUERY_FRAGMENT_MARKERS = frozenset("?#")
_SEMICOLON_LOOKAHEAD_STOPS = frozenset("&;")
_AUTHORITY_PAIR_MARKERS = frozenset("=;&%")


def redacted_marker() -> str:
    """The one mask literal, as a delegation door for serializers (#660)."""
    return _REDACTED


def is_secret_name(name: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """Whether ``name`` is secret vocabulary for ``sink`` (#659)."""
    return _opinion_is_secret_name(name, sink=sink)


def _decode_closure(raw: str) -> tuple[tuple[str, ...], bool]:
    """The bounded decode closure of ``raw`` and whether it stabilised at the bound."""
    states = [raw]
    seen = {raw}
    frontier = [raw]
    for _ in range(_DECODE_BOUND):
        fresh: list[str] = []
        for state in frontier:
            for step in _DECODE_STEPS:
                candidate = step(state)
                if candidate not in seen:
                    seen.add(candidate)
                    fresh.append(candidate)
        if not fresh:
            return tuple(states), True
        states.extend(fresh)
        frontier = fresh
    for state in states:
        for step in _DECODE_STEPS:
            if step(state) not in seen:
                return tuple(states), False
    return tuple(states), True


def _structure_counts(text: str) -> tuple[int, ...]:
    """Occurrences of each pair-structure character, read through ``__getitem__``."""
    counts = {char: 0 for char in _STRUCTURE_CHARS}
    for index in range(len(text)):
        char = text[index]
        if char in counts:
            counts[char] += 1
    return tuple(counts[char] for char in _STRUCTURE_CHARS)


def _semicolon_separates(text: str, index: int) -> bool:
    """True when the ``;`` at ``index`` precedes a named ``=`` pair."""
    scan = index + 1
    length = len(text)
    while scan < length and text[scan] not in _SEMICOLON_LOOKAHEAD_STOPS:
        if text[scan] == _EQUALS:
            return scan > index + 1
        scan += 1
    return False


def _split_fields(text: str) -> tuple[list[str], list[str]]:
    """Split on ``&`` and named ``;`` pairs, preserving every byte."""
    fields: list[str] = []
    separators: list[str] = []
    start = 0
    for index in range(len(text)):
        char = text[index]
        if char == _AMPERSAND or (char == _SEMICOLON and _semicolon_separates(text, index)):
            fields.append(text[start:index])
            separators.append(char)
            start = index + 1
    fields.append(text[start:])
    return fields, separators


def _decoded_name(raw_name: str) -> str:
    """One field's name decoded with the parser's own query-name decoder."""
    pairs = parse_qsl(f"{raw_name}{_EQUALS}", keep_blank_values=True)
    return pairs[0][0] if pairs else ""


def _pair_names(text: str) -> tuple[str, ...]:
    """The names parse_qsl reads from ``text``, used for structure agreement."""
    return tuple(name for name, _ in parse_qsl(text, keep_blank_values=True))


def _field_signature(text: str) -> tuple[tuple[str, ...], int, tuple[str, ...]]:
    """The separator sequence, field count and decoded pair names of one state."""
    fields, separators = _split_fields(text)
    names = tuple(_decoded_name(field.split(_EQUALS, 1)[0]) for field in fields if _EQUALS in field)
    return tuple(separators), len(fields), names


def _component_report(raw: str, *, sink: NameSink) -> tuple[bool, tuple[tuple[str, bool], ...]]:
    """(fail_closed, ((raw_name, secret), ...)) for one component."""
    states, stable = _decode_closure(raw)
    if not stable:
        return True, ()
    raw_fields, _ = _split_fields(raw)
    if any(field.count(_EQUALS) > 1 for field in raw_fields):
        return True, ()
    raw_counts = _structure_counts(raw)
    raw_pairs = _pair_names(raw)
    raw_signature = _field_signature(raw)
    for state in states[1:]:
        if _structure_counts(state) != raw_counts:
            return True, ()
        if _pair_names(state) != raw_pairs:
            return True, ()
        if _field_signature(state) != raw_signature:
            return True, ()
    state_fields = [_split_fields(state)[0] for state in states]
    report: list[tuple[str, bool]] = []
    for index, raw_field in enumerate(raw_fields):
        raw_name = raw_field.split(_EQUALS, 1)[0] if _EQUALS in raw_field else raw_field
        secret = False
        for fields in state_fields:
            field = fields[index]
            name_part = field.split(_EQUALS, 1)[0] if _EQUALS in field else field
            for candidate in (name_part, _decoded_name(name_part)):
                if is_secret_name(candidate, sink=sink):
                    secret = True
                    break
            if secret:
                break
        report.append((raw_name, secret))
    return False, tuple(report)


def _redact_component(raw: str, *, sink: NameSink) -> str:
    """One query/path/fragment component: raw unchanged only when stable and quiet."""
    if not raw:
        return raw
    fail_closed, report = _component_report(raw, sink=sink)
    if fail_closed:
        return _REDACTED
    if not any(secret for _, secret in report):
        return raw
    fields, separators = _split_fields(raw)
    pieces: list[str] = []
    for index, (field, (_, secret)) in enumerate(zip(fields, report, strict=True)):
        if secret:
            pieces.append(f"{field.partition(_EQUALS)[0]}={_REDACTED}" if _EQUALS in field else _REDACTED)
        else:
            pieces.append(field)
        if index < len(separators):
            pieces.append(separators[index])
    return "".join(pieces)


def secret_query_parameter(query: str, *, sink: NameSink = NameSink.LOG) -> str | None:
    """The first secret-named query parameter or whole-mask marker, never a value."""
    fail_closed, report = _component_report(query, sink=sink)
    if fail_closed:
        return _REDACTED
    for raw_name, secret in report:
        if secret:
            return raw_name
    return None


def _masked_authority(authority: str, *, sink: NameSink) -> str:
    """Authority with userinfo masked; pair-carrying hostport runs through the door."""
    userinfo, at, hostport = authority.rpartition("@")
    prefix = f"{_REDACTED}@" if at else ""
    if not any(
        char in _AUTHORITY_PAIR_MARKERS or char.isspace() or ord(char) < 32 or ord(char) == 127
        for char in hostport
    ):
        return f"{prefix}{hostport}"
    masked = _redact_component(hostport, sink=sink)
    if masked == hostport and sink is not NameSink.LOG:
        alt = _redact_component(hostport, sink=NameSink.LOG)
        masked = alt if alt != hostport else masked
    return f"{prefix}{masked}"


def _authority_has_whitespace(url: str) -> bool:
    """True when raw authority carries whitespace/control bytes urlsplit strips."""
    start = url.find("://") + 3 if "://" in url else (2 if url.startswith("//") else -1)
    if start < 0:
        return False
    end = min((url.find(stop, start) for stop in "/?#" if url.find(stop, start) >= 0), default=len(url))
    return any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url[start:end])


def _masked_unparseable(url: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> str:
    """A URL ``urlsplit`` refuses, masked by the shared component chokepoint (#1995)."""
    scheme, sep, rest = url.partition("://")
    if (
        not sep
        or not scheme
        or not scheme[0].isascii()
        or not scheme[0].isalpha()
        or any(not _continues_a_scheme(char) for char in scheme[1:])
    ):
        return _UNPARSEABLE_URL
    cut = min((rest.find(sep) for sep in "/?#" if rest.find(sep) >= 0), default=len(rest))
    authority, tail = rest[:cut], rest[cut:]
    head = f"{scheme}://{_masked_authority(authority, sink=sink)}"
    if not tail:
        return head
    if tail.startswith("/"):
        if mask_path and tail.strip("?/#"):
            return f"{head}/{_REDACTED}"
        path_end = min((tail.find(sep, 1) for sep in "?#" if tail.find(sep, 1) >= 0), default=len(tail))
        path = _redact_component(tail[:path_end], sink=sink)
        tail = tail[path_end:]
        head = f"{head}/{path.removeprefix('/')}"
    query = fragment = ""
    if tail.startswith("?"):
        hash_at = tail.find("#")
        raw_query = tail[1:] if hash_at < 0 else tail[1:hash_at]
        tail = "" if hash_at < 0 else tail[hash_at:]
        query = f"?{_redact_component(raw_query, sink=sink)}"
    if keep_fragment and tail.startswith("#"):
        fragment = f"#{_redact_component(tail[1:], sink=sink)}"
    return f"{head}{query}{fragment}"


def redact_url(
    url: str,
    *,
    mask_path: bool = False,
    keep_fragment: bool = False,
    sink: NameSink = NameSink.LOG,
) -> str:
    """The safe form of ``url``: authority, query, path and fragment secrets masked."""
    if _authority_has_whitespace(url):
        return _UNPARSEABLE_URL
    try:
        parts = urlsplit(url)
    except ValueError:
        if url.startswith("//"):
            masked = _masked_unparseable(
                f"{_PROBE_SCHEME}{url}", mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
            )
            return masked.removeprefix(_PROBE_SCHEME)
        return _masked_unparseable(url, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    if not parts.scheme:
        if not url.startswith("//"):
            return _masked_unparseable(url, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
        masked = redact_url(
            f"{_PROBE_SCHEME}{url}", mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
        )
        return masked.removeprefix(_PROBE_SCHEME)
    netloc = _masked_authority(parts.netloc, sink=sink)
    if mask_path and parts.path.strip("/"):
        path = f"/{_REDACTED}" if parts.path.startswith("/") else _REDACTED
    else:
        masked_path = _redact_component(parts.path, sink=sink)
        if masked_path == _REDACTED and parts.path.startswith("/"):
            path = f"/{_REDACTED}"
        else:
            path = masked_path
    query = _redact_component(parts.query, sink=sink)
    suffix = f"?{query}" if parts.query else ""
    fragment = f"#{_redact_component(parts.fragment, sink=sink)}" if keep_fragment and parts.fragment else ""
    return f"{parts.scheme}://{netloc}{path}{suffix}{fragment}"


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


def _closes_after(text: str, index: int) -> bool:
    """True when closing brackets/punctuation after a quote end terminal syntax."""
    scan = index + 1
    while scan < len(text) and text[scan] in "}])":
        scan += 1
    if scan >= len(text):
        return True
    char = text[scan]
    if char.isspace() or char in ">#&":
        return True
    if char == ";":
        return scan + 1 >= len(text) or text[scan + 1].isspace()
    if char in ",.:":
        return scan + 1 >= len(text) or text[scan + 1].isspace() or text[scan + 1] in "{[}"
    return False


def _terminator_closes(text: str, index: int) -> bool:
    """True when a terminator at ``index`` closes syntax instead of continuing a value."""
    if index + 1 >= len(text):
        return True
    following = text[index + 1]
    if following.isspace() or following == ">":
        return True
    if text[index] not in "\"'":
        return False
    if following in "}]),.;:":
        return _closes_after(text, index)
    return False


def _free_text_field_end(text: str, start: int) -> int:
    """Where a free-text query/path/fragment run beginning at ``start`` ends."""
    index = start
    while index < len(text):
        char = text[index]
        if char.isspace() or ord(char) < 32 or ord(char) == 127:
            break
        if char in "?#":
            break
        if (char == "<" and _begins_a_tag(text, index)) or (
            char in "\"'|`{}\\^" and _terminator_closes(text, index)
        ):
            break
        if char == ">" and _terminator_closes(text, index):
            break
        if char == ":" and (index + 1 == len(text) or text[index + 1].isspace()):
            break
        index += 1
    return index


def _mask_free_token(token: str, *, sink: NameSink) -> str:
    """Mask one free-text token carrying pair syntax through the component door."""
    if _EQUALS not in token and _PERCENT not in token:
        return token
    masked = _redact_component(token, sink=sink)
    return f"/{_REDACTED}" if masked == _REDACTED and token.startswith("/") else masked


def _mask_pairs_in_text(text: str, *, sink: NameSink) -> str:
    """``text`` with free-text query/path/fragment components masked by the shared door."""
    pieces: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        if text[pos] in _QUERY_FRAGMENT_MARKERS:
            marker = text[pos]
            start = pos + 1
            end = _free_text_field_end(text, start)
            raw = text[start:end]
            pieces.append(marker)
            if raw:
                pieces.append(_redact_component(raw, sink=sink))
            pos = end
            continue
        end = _free_text_field_end(text, pos)
        if end == pos:
            pieces.append(text[pos])
            pos += 1
            continue
        pieces.append(_mask_free_token(text[pos:end], sink=sink))
        pos = end
    return "".join(pieces)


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


def _begins_a_tag(text: str, index: int) -> bool:
    """True when ``text[index]`` opens or closes an HTML-like tag."""
    if index + 1 >= len(text) or text[index] != "<":
        return False
    following = text[index + 1]
    valid = following in "/!?" or (following.isascii() and following.isalpha())
    return valid and text.find(">", index + 1) >= 0


def _ends_a_url_span(text: str, index: int) -> bool:
    """True for a character that closes a URL span, including separator colons."""
    char = text[index]
    if char == "<" and _begins_a_tag(text, index):
        return True
    if char in _URL_TERMINATORS:
        return _terminator_closes(text, index)
    if char.isspace() or ord(char) < 32 or ord(char) == 127:
        return True
    return char == ":" and (index + 1 == len(text) or text[index + 1].isspace())


def _starts_a_nested_link(text: str, index: int) -> bool:
    """True when a complete ``scheme://`` begins at ``index`` inside an existing span."""
    previous = text[index - 1]
    if _continues_a_scheme(previous):
        return False
    run_end = _scheme_run_end(text, index)
    return run_end > index and text[run_end : run_end + 3] == "://" and run_end + 3 < len(text)


def _starts_protocol_relative(text: str, index: int) -> bool:
    """True when a schemeless ``//`` run begins at ``index``: the door's other span."""
    return text.startswith("//", index)


def _span_must_stop(text: str, index: int) -> bool:
    """True when the URL span under scan ends at ``index`` (#660)."""
    if _ends_a_url_span(text, index):
        return True
    return index > 0 and (_starts_a_nested_link(text, index) or _starts_protocol_relative(text, index))


_PROBE_SCHEME = "https:"


def redact_urls_in_text(
    text: str, *, mask_path: bool = False, keep_fragment: bool = False, escape_controls: bool = True
) -> str:
    """Every URL's safe form in LOG text, with controls escaped (#660, #1995)."""
    masked = _masked_text(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=NameSink.LOG)
    return _log_safe(masked) if escape_controls else masked


def mask_urls_for_display(text: str, *, keep_fragment: bool = False) -> str:
    """Every URL's safe form in CALLER-VISIBLE text -- never for logs (#1995)."""
    return _masked_text(text, mask_path=False, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)


def _masked_text(text: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> str:
    """The masking scan both doors run: URL spans replaced, controls left as they are."""
    pieces: list[str] = []
    raw: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        run_end = _scheme_run_end(text, pos)
        relative = _starts_protocol_relative(text, pos)
        if not relative and (run_end == pos or text[run_end : run_end + 3] != "://" or run_end + 3 >= length):
            next_pos = run_end if run_end > pos else pos + 1
            raw.append(text[pos:next_pos])
            pos = next_pos
            continue
        if raw:
            pieces.append(_mask_pairs_in_text("".join(raw), sink=sink))
            raw.clear()
        end = pos + 2 if relative else run_end + 3
        while end < length and not _span_must_stop(text, end):
            end += 1
        pieces.append(redact_url(text[pos:end], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink))
        pos = end
    if raw:
        pieces.append(_mask_pairs_in_text("".join(raw), sink=sink))
    return "".join(pieces)


__all__ = [
    "is_secret_name",
    "mask_urls_for_display",
    "redact_url",
    "redact_urls_in_text",
    "redacted_marker",
    "secret_query_parameter",
]
