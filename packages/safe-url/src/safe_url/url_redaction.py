"""URL redaction for log lines: the ONE chokepoint (#599).

A URL with credentials must never reach a log line; every log/serial form routes
through :func:`redact_url`. Bounded decoding masks nested encodings (#659, #2386).
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import quote, urlsplit

from safe_url import _url_redaction_scan as _scan
from safe_url import secret_name_opinion
from safe_url._url_redaction_scan import (
    _DECODE_PASSES,
    _NESTED_PAIR_CHARS,
    _SEPARATORS,
    _carries_a_nested_secret_pair,
    _carries_secret_beyond_cap,
    _decoded_for_detection,
    _decoded_states,
    _ends_a_pair_value,
    _first_secret_pair_name,
    _first_unmasked_secret_pair_name,
    _name_embeds_secret_pair,
    _name_is_secret_beyond_cap,
    _query_chunks,
    _query_secret_value_end,
    _secret_name_state,
    _secret_pair_values,
    _secret_parameter_name,
    _secret_value_end,
)
from safe_url.secret_name_opinion import NameSink

_REDACTED = "[REDACTED]"


def redacted_marker() -> str:
    """The one mask literal, as a delegation door for serializers (#660)."""
    return _REDACTED


def is_secret_name(name: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """The public door: whether this decoded name is secret vocabulary (#659).

    Log-side default; a caller-visible field passes ``sink=NameSink.CALLER_VISIBLE``.
    """
    return secret_name_opinion.is_secret_name(name.strip(), sink=sink)


def _redact_query(query: str, *, sink: NameSink, depth: int = _DECODE_PASSES) -> str:
    """The query string with every secret-named parameter's value masked.

    A secret value extends through ``?``/``;`` and entity tails after its name is known;
    a plain ``&`` starts the next pair, and only secret values are rewritten.
    """
    pieces: list[str] = []
    pos = 0
    length = len(query)
    while pos < length:
        char = query[pos]
        if char in _SEPARATORS:
            pieces.append(char)
            pos += 1
            continue
        end = pos
        while end < length and query[end] not in _SEPARATORS:
            end += 1
        chunk = query[pos:end]
        raw_name, equals, _raw_value = chunk.partition("=")
        if equals and _name_embeds_secret_pair(raw_name, sink=sink, depth=depth):
            pieces.append(_REDACTED)
            pos = end
            continue
        if equals and (
            _secret_name_state(raw_name, sink=sink, depth=depth) is not None
            or _name_is_secret_beyond_cap(raw_name, sink=sink, depth=depth)
        ):
            value_end = _query_secret_value_end(query, pos + len(raw_name) + 1)
            pieces.append(f"{raw_name}={_REDACTED}")
            pos = value_end
            continue
        pieces.append(_redacted_pair(chunk, sink=sink, depth=depth))
        pos = end
    return "".join(pieces)


def _redacted_pair(chunk: str, *, sink: NameSink, depth: int) -> str:
    """One raw ``name=value`` chunk: the value masked when its decoded name is secret.

    A name embedding a secret pair fails closed whole, never preserving the name.
    """
    raw_name, equals, raw_value = chunk.partition("=")
    if not equals:
        return _redacted_unpaired(chunk, sink=sink, depth=depth)
    nested = _masked_nested(raw_name, raw_value, sink=sink, depth=depth)
    if nested is not None:
        return nested
    if _carries_secret_beyond_cap(raw_value, sink=sink, depth=depth):
        return f"{raw_name}={_REDACTED}"
    return chunk


def _escape_nested_delimiters(text: str) -> str:
    """Re-encode fragment and whitespace delimiters decoded from a nested value (#2386)."""
    return "".join(
        quote(char, safe="") if char == "#" or char.isspace() or ord(char) < 32 or ord(char) == 127 else char
        for char in text
    )


def _redacted_unpaired(chunk: str, *, sink: NameSink, depth: int) -> str:
    """A chunk with no literal ``=``: masked only when bounded decoding reveals a pair."""
    if _NESTED_PAIR_CHARS.isdisjoint(chunk):
        return chunk
    if depth > 0:
        for state in _decoded_states(chunk, plus=False, passes=depth):
            if _first_secret_pair_name(state, sink=sink) is not None:
                masked = _redact_query(state, sink=sink, depth=depth - 1)
                return _escape_nested_delimiters(masked)
    if _carries_secret_beyond_cap(chunk, sink=sink, depth=depth):
        return _REDACTED
    return chunk


def _masked_nested(raw_name: str, raw_value: str, *, sink: NameSink, depth: int) -> str | None:
    """The pair rewritten when its bounded-decoded value holds a secret pair, else None."""
    if depth <= 0 or _NESTED_PAIR_CHARS.isdisjoint(raw_value):
        return None
    masked = _redacted_unpaired(raw_value, sink=sink, depth=depth)
    if masked == raw_value and not _carries_a_nested_secret_pair(raw_value, sink=sink, depth=depth):
        return None
    return f"{raw_name}={masked}"


def _masked_netloc(netloc: str) -> str:
    """The netloc with userinfo masked; host and port survive verbatim."""
    userinfo, _, hostport = netloc.rpartition("@")
    if not userinfo:
        return hostport
    return f"{_REDACTED}@{hostport}"


def _masked_unparseable(url: str, *, mask_path: bool, sink: NameSink) -> str:
    """A URL ``urlsplit`` refuses, masked lexically by the same rules.

    A bracketed netloc raises rather than parsing; refusing the whole span lost the host and
    made a second pass degrade a masked line, so the text is masked as text (#1995).
    """
    scheme, _, rest = url.partition("://")
    authority, slash, remainder = rest.partition("/")
    masked_authority = _mask_pairs_in_text(_masked_netloc(authority), sink=sink)
    path = _mask_pairs_in_text(remainder, sink=sink)
    if mask_path and path.strip("?/"):
        path = _REDACTED
    return f"{scheme}://{masked_authority}{('/' + path) if slash else ''}"


def redact_url(
    url: str,
    *,
    mask_path: bool = False,
    keep_fragment: bool = False,
    sink: NameSink = NameSink.LOG,
) -> str:
    """The safe form of ``url``: userinfo and secret query values masked.

    ``mask_path`` masks a path credential; a kept fragment has its own pairs masked.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return _masked_unparseable(url, mask_path=mask_path, sink=sink)
    if not parts.scheme or not url[len(parts.scheme) :].startswith("://"):
        return "<unparseable-url>"
    masked_query = _redact_query(parts.query, sink=sink)
    netloc = _masked_netloc(parts.netloc)
    path = _masked_path(parts.path, mask_path=mask_path, sink=sink)
    suffix = f"?{masked_query}" if masked_query else ""
    fragment = ""
    body = ""
    if keep_fragment and parts.fragment:
        masked_fragment = _mask_pairs_in_text("&" + parts.fragment, sink=sink)
        body = masked_fragment.removeprefix("&")
        if any(value in body for value in _secret_pair_values(url, sink=sink, marker=_REDACTED)):
            return f"{parts.scheme}://{netloc}/[REDACTED]"
        fragment = f"#{body}"
    if any(
        _scan._has_open_marker_tail(part, _REDACTED, sink=sink) for part in (netloc, path, masked_query, body)
    ):
        return f"{parts.scheme}://{netloc}/[REDACTED]"
    head = f"{parts.scheme}://{netloc}{path}{suffix}"
    marker = head.find(_REDACTED)
    if marker >= 0 and any(
        value in head[marker:] for value in _secret_pair_values(url, sink=sink, marker=_REDACTED)
    ):
        return f"{parts.scheme}://{netloc}/[REDACTED]"
    return f"{head}{fragment}"


_PAIR_MARKERS = frozenset("?&#;")  # a fragment's pairs are pairs too (`#token=x`)


def _ends_a_pair_name(char: str) -> bool:
    """True for a character that ends a pair's name: the ``=``, a marker, or a space."""
    return char == "=" or char in _PAIR_MARKERS or char.isspace()


def _scan_pairs_in_text(text: str, *, sink: NameSink, depth: int) -> str:
    """Raw one-pass pair scan: markers delimited, names and values bounded-decoded."""
    pieces: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        marker = text[pos]
        if marker not in _PAIR_MARKERS:
            pieces.append(marker)
            pos += 1
            continue
        name_start = pos + 1
        scan = name_start
        while scan < length and not _ends_a_pair_name(text[scan]):
            scan += 1
        if scan == name_start or scan >= length or text[scan] != "=":
            pieces.append(text[pos:scan])
            pos = scan
            continue
        name = text[name_start:scan]
        if _name_embeds_secret_pair(name, sink=sink, depth=depth):
            return _REDACTED
        if _secret_name_state(name, sink=sink, depth=depth) is not None or _name_is_secret_beyond_cap(
            name, sink=sink, depth=depth
        ):
            value_end = _secret_value_end(text, scan + 1)
            pieces.append(f"{marker}{name}={_REDACTED}")
            pos = value_end
            continue
        value_end = scan + 1
        while value_end < length and not _ends_a_pair_value(text[value_end]):
            value_end += 1
        raw_value = text[scan + 1 : value_end]
        nested = _masked_nested(f"{marker}{name}", raw_value, sink=sink, depth=depth)
        pieces.append(nested if nested is not None else text[pos:value_end])
        pos = value_end
    return "".join(pieces)


def _masked_pair_token(token: str, *, sink: NameSink, depth: int) -> str:
    """One whitespace-delimited token masked, failing closed on hidden encoded secrets."""
    masked = _scan_pairs_in_text(token, sink=sink, depth=depth)
    if _scan._has_open_marker_tail(masked, _REDACTED, sink=sink):
        return _REDACTED
    decoded, stable = _decoded_for_detection(masked, plus=False)
    if not stable or _scan._has_open_marker_tail(decoded, _REDACTED, sink=sink):
        return _REDACTED
    if _first_unmasked_secret_pair_name(decoded, sink=sink, skip_value=_REDACTED) is not None:
        return _REDACTED
    return masked


def _mask_pairs_in_text(text: str, *, sink: NameSink, depth: int = _DECODE_PASSES) -> str:
    """``text`` masked pair by pair, with encoded secrets failing closed per token.

    One linear scan (no backtracking regex, #1414); the leading ``&`` makes a
    fragment's first pair look delimited, so text and fragments share it.
    """
    pieces: list[str] = []
    start = 0
    index = 0
    length = len(text)
    while index < length:
        whitespace = text[index].isspace()
        while index < length and text[index].isspace() == whitespace:
            index += 1
        chunk = text[start:index]
        pieces.append(chunk if whitespace else _masked_pair_token(chunk, sink=sink, depth=depth))
        start = index
    return "".join(pieces)


def _masked_path(path: str, *, mask_path: bool, sink: NameSink) -> str:
    """The path with matrix-secret pairs masked; encoded secrets fail closed whole."""
    if mask_path and path.strip("/"):
        return f"/{_REDACTED}"
    prefix = "/" if path.startswith("/") else ""
    masked = _mask_pairs_in_text(path[len(prefix) :], sink=sink)
    if masked == _REDACTED:
        return f"{prefix or '/'}{_REDACTED}"
    return f"{prefix}{masked}"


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


def _starts_protocol_relative(text: str, index: int) -> bool:
    """True when a schemeless ``//`` run begins at ``index``: the door's other span.

    Measured, ``x//y`` re-spans and renders identically, so an up-front ``@`` test or a
    preceding-character rule would be an unkillable branch; ``redact_url`` decides (#1948).
    """
    return text.startswith("//", index)


def _span_must_stop(text: str, index: int) -> bool:
    """True when the URL span under scan ends at ``index`` (#660).

    A span ends at a character no URL carries, or where a nested ``scheme://`` starts.
    """
    if _ends_a_url_span(text[index]):
        return True
    return index > 0 and (_starts_a_nested_link(text, index) or _starts_protocol_relative(text, index))


_PROBE_SCHEME = "https:"


def _masked_relative_span(span: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> str:
    """A schemeless ``//authority`` span masked as a URL, returned still schemeless.

    The probe scheme makes the authority parseable so ``_masked_netloc`` applies; a
    span the door cannot parse comes back as its own literal marker, which leaks nothing.
    """
    masked = redact_url(f"{_PROBE_SCHEME}{span}", mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return masked.removeprefix(_PROBE_SCHEME)


def redact_urls_in_text(text: str, *, mask_path: bool = False, keep_fragment: bool = False) -> str:
    """Every URL's safe form in LOG text, with controls escaped (#660, #1995).

    One linear scan rewrites only URL spans: a ``scheme://`` run, or a schemeless
    ``//authority`` that carries userinfo; the sink is LOG by construction.
    """
    return _scan._log_safe(
        _masked_text(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=NameSink.LOG)
    )


def mask_urls_for_display(text: str, *, keep_fragment: bool = False, strict_tokens: bool = True) -> str:
    """Every URL's safe form in CALLER-VISIBLE text -- never for logs (#1995).

    Controls survive verbatim so a caller's field round-trips unchanged, and the sink is
    CALLER_VISIBLE by construction: a log line calls :func:`redact_urls_in_text` instead.
    """
    return _masked_text(
        text,
        mask_path=False,
        keep_fragment=keep_fragment,
        sink=NameSink.CALLER_VISIBLE,
        strict_tokens=strict_tokens,
    )


def _masked_text(
    text: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink, strict_tokens: bool = True
) -> str:
    """The masking scan both doors run: URL spans replaced, controls left as they are."""
    if not strict_tokens:
        return _masked_document(
            text, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink, strict=False
        )
    pieces: list[str] = []
    start = 0
    for index, char in enumerate(text):
        if not char.isspace():
            continue
        if index > start:
            pieces.append(
                _masked_document(
                    text[start:index],
                    mask_path=mask_path,
                    keep_fragment=keep_fragment,
                    sink=sink,
                    strict=True,
                )
            )
        pieces.append(char)
        start = index + 1
    if start < len(text):
        pieces.append(
            _masked_document(
                text[start:], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink, strict=True
            )
        )
    return "".join(pieces)


def _masked_document(text: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink, strict: bool) -> str:
    """One token or whole document masked; a masked secret echoed after it fails closed."""
    pieces: list[str] = []
    non_url: list[str] = []
    secret_values: list[str] = []
    trailing: list[str] = []
    seen_url = False
    pos = 0
    length = len(text)
    while pos < length:
        run_end = _scheme_run_end(text, pos)
        relative = _starts_protocol_relative(text, pos)
        if not relative and (run_end == pos or text[run_end : run_end + 3] != "://" or run_end + 3 >= length):
            non_url.append(text[pos:run_end] or text[pos])
            pos = max(run_end, pos + 1)
            continue
        if non_url:
            masked = _mask_pairs_in_text("".join(non_url), sink=sink)
            pieces.append(masked)
            if seen_url:
                trailing.append(masked)
            non_url.clear()
        end = pos + 2 if relative else run_end + 3
        while end < length and not _span_must_stop(text, end):
            end += 1
        span = text[pos:end]
        secret_values.extend(_secret_pair_values(span, sink=sink, marker=_REDACTED))
        if relative:
            pieces.append(
                _masked_relative_span(span, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
            )
        else:
            pieces.append(redact_url(span, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink))
        seen_url = True
        pos = end
    if non_url:
        masked = _mask_pairs_in_text("".join(non_url), sink=sink)
        pieces.append(masked)
        trailing.extend([masked] if seen_url else [])
    if secret_values and any(value in "".join(trailing) for value in secret_values):
        return _REDACTED
    if strict and trailing and _scan._has_open_marker_tail("".join(pieces), _REDACTED, sink=sink):
        return _REDACTED
    return "".join(pieces)


def secret_query_parameter(
    query: str,
    *,
    sink: NameSink = NameSink.LOG,
    check: Callable[[str], bool] | None = None,
) -> str | None:
    """The first secret-named raw query parameter under bounded decoding, or None.

    Returns only a parameter name, never a value; callers refuse on a truthy answer.
    """
    for chunk, _separator in _query_chunks(query):
        if not chunk:
            continue
        found = _secret_parameter_name(chunk, sink=sink, depth=_DECODE_PASSES, check=check, marker=_REDACTED)
        if found is not None:
            return found
    return None


__all__ = [
    "is_secret_name",
    "mask_urls_for_display",
    "redact_url",
    "redact_urls_in_text",
    "redacted_marker",
    "secret_query_parameter",
]
