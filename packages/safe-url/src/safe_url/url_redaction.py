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

_DECODE_BOUND = 4
_DECODE_STEPS = (unquote_plus, unquote, _html_unescape)
_STRUCTURE_CHARS = ("=", "&", ";", "?", "#")
_EQUALS = "="
_AMPERSAND = "&"
_SEMICOLON = ";"
_PERCENT = "%"
_PAIR_MARKERS = frozenset("?&#;")
_SEMICOLON_LOOKAHEAD_STOPS = frozenset("&;")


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


def _name_is_secret(name: str, *, sink: NameSink) -> bool:
    """One name verdict through the shared predicate."""
    return is_secret_name(name, sink=sink)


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
        fields, _ = _split_fields(state)
        if any(field.count(_EQUALS) > 1 for field in fields):
            return True, ()
    state_fields: list[list[str]] = []
    for state in states:
        fields, _ = _split_fields(state)
        if len(fields) != len(raw_fields):
            return True, ()
        state_fields.append(fields)
    report: list[tuple[str, bool]] = []
    for index, raw_field in enumerate(raw_fields):
        raw_name = raw_field.split(_EQUALS, 1)[0] if _EQUALS in raw_field else raw_field
        secret = False
        for fields in state_fields:
            field = fields[index]
            name_part = field.split(_EQUALS, 1)[0] if _EQUALS in field else field
            for candidate in (name_part, _decoded_name(name_part)):
                if _name_is_secret(candidate, sink=sink):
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
    """The first secret-named query parameter under the shared closure predicate.

    Returns only a parameter name (or the whole-mask marker on fail-closed input),
    never a value; admission refuses on a truthy answer.
    """
    fail_closed, report = _component_report(query, sink=sink)
    if fail_closed:
        return _REDACTED
    for raw_name, secret in report:
        if secret:
            return raw_name
    return None


def _masked_netloc(netloc: str) -> str:
    """The netloc with userinfo masked; host and port survive verbatim."""
    userinfo, _, hostport = netloc.rpartition("@")
    if not userinfo:
        return hostport
    return f"{_REDACTED}@{hostport}"


def _masked_unparseable(url: str, *, mask_path: bool, sink: NameSink) -> str:
    """A URL ``urlsplit`` refuses, masked by the shared component chokepoint (#1995)."""
    scheme, _, rest = url.partition("://")
    cut = min((rest.find(sep) for sep in "/?#" if rest.find(sep) >= 0), default=len(rest))
    authority, tail = rest[:cut], rest[cut:]
    masked_authority = _masked_netloc(authority)
    if not tail:
        return f"{scheme}://{masked_authority}"
    if tail.startswith("/"):
        if mask_path and tail.strip("?/#"):
            return f"{scheme}://{masked_authority}/{_REDACTED}"
        path_end = min((tail.find(sep, 1) for sep in "?#" if tail.find(sep, 1) >= 0), default=len(tail))
        path = _redact_component(tail[:path_end], sink=sink)
        tail = tail[path_end:]
        head = f"{scheme}://{masked_authority}/{path.removeprefix('/')}"
    else:
        head = f"{scheme}://{masked_authority}"
    query = ""
    fragment = ""
    if tail.startswith("?"):
        hash_at = tail.find("#")
        raw_query = tail[1:] if hash_at < 0 else tail[1:hash_at]
        tail = "" if hash_at < 0 else tail[hash_at:]
        query = f"?{_redact_component(raw_query, sink=sink)}"
    if tail.startswith("#"):
        fragment = f"#{_redact_component(tail[1:], sink=sink)}"
    return f"{head}{query}{fragment}"


def redact_url(
    url: str,
    *,
    mask_path: bool = False,
    keep_fragment: bool = False,
    sink: NameSink = NameSink.LOG,
) -> str:
    """The safe form of ``url``: userinfo and secret query/path/fragment values masked.

    ``mask_path`` masks a path credential; a kept fragment has its own pairs masked.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return _masked_unparseable(url, mask_path=mask_path, sink=sink)
    if not parts.scheme:
        return "<unparseable-url>"
    netloc = _masked_netloc(parts.netloc)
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
        if char in "\"'<|`{}\\^":
            if _terminator_closes(text, index):
                break
        elif char == ">" and _terminator_closes(text, index):
            break
        elif char == ":" and (index + 1 == len(text) or text[index + 1].isspace()):
            break
        index += 1
    return index


def _decode_introduces_pairs(raw: str) -> bool:
    """Whether decoding ``raw`` introduces query-string pair syntax."""
    if _PERCENT not in raw:
        return False
    states, _ = _decode_closure(raw)
    for state in states[1:]:
        fields, separators = _split_fields(state)
        if separators or len(fields) > 1 or any(_EQUALS in field for field in fields):
            return True
    return False


def _mask_prose_run(run: str, *, sink: NameSink) -> str:
    """Mask prose tokens whose decodes introduce pair structure."""
    pieces: list[str] = []
    pos = 0
    while pos < len(run):
        end = _free_text_field_end(run, pos)
        if end == pos:
            pieces.append(run[pos])
            pos += 1
            continue
        token = run[pos:end]
        if _decode_introduces_pairs(token):
            masked = _redact_component(token, sink=sink)
            pieces.append(f"/{_REDACTED}" if masked == _REDACTED and token.startswith("/") else masked)
        else:
            pieces.append(token)
        pos = end
    return "".join(pieces)


def _mask_pairs_in_text(text: str, *, sink: NameSink) -> str:
    """``text`` with free-text pair components masked by the shared component door."""
    pieces: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        marker = text[pos]
        if marker not in _PAIR_MARKERS:
            start = pos
            while pos < length and text[pos] not in _PAIR_MARKERS:
                pos += 1
            pieces.append(_mask_prose_run(text[start:pos], sink=sink))
            continue
        start = pos + 1
        end = _free_text_field_end(text, start)
        raw = text[start:end]
        pieces.append(marker)
        if raw:
            pieces.append(_redact_component(raw, sink=sink))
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


def _ends_a_url_span(text: str, index: int) -> bool:
    """True for a character that closes a URL span, including separator colons."""
    char = text[index]
    if char in _URL_TERMINATORS:
        return _terminator_closes(text, index)
    if char.isspace() or ord(char) < 32 or ord(char) == 127:
        return True
    return char == ":" and (index + 1 == len(text) or text[index + 1].isspace())


def _starts_a_nested_link(text: str, index: int) -> bool:
    """True when a complete ``scheme://`` begins at ``index`` inside an existing span.

    A scheme starts at a run boundary, so the backward test keeps the scan linear.
    """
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


def _masked_relative_span(span: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> str:
    """A schemeless ``//authority`` span masked as a URL, returned still schemeless."""
    masked = redact_url(f"{_PROBE_SCHEME}{span}", mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return masked.removeprefix(_PROBE_SCHEME)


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
    pos = 0
    length = len(text)
    while pos < length:
        run_end = _scheme_run_end(text, pos)
        relative = _starts_protocol_relative(text, pos)
        if not relative and (run_end == pos or text[run_end : run_end + 3] != "://" or run_end + 3 >= length):
            pieces.append(text[pos:run_end] or text[pos])
            pos = max(run_end, pos + 1)
            continue
        end = pos + 2 if relative else run_end + 3
        while end < length and not _span_must_stop(text, end):
            end += 1
        span = text[pos:end]
        if relative:
            pieces.append(
                _masked_relative_span(span, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
            )
        else:
            pieces.append(redact_url(span, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink))
        pos = end
    return _mask_pairs_in_text("".join(pieces), sink=sink)


__all__ = [
    "is_secret_name",
    "mask_urls_for_display",
    "redact_url",
    "redact_urls_in_text",
    "redacted_marker",
    "secret_query_parameter",
]
