"""URL redaction for log lines: the ONE chokepoint (#599).

A URL with credentials must never reach a log line; every log/serial form routes
through :func:`redact_url`. Names are decoded ONCE (#659): double-encoded pass.
"""

from __future__ import annotations

from urllib.parse import unquote, unquote_plus, urlsplit

from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion_is_secret_name

_REDACTED = "[REDACTED]"

_SEPARATORS = frozenset("&;")


def redacted_marker() -> str:
    """The one mask literal, as a delegation door for serializers (#660)."""
    return _REDACTED


def is_secret_name(name: str, *, sink: NameSink = NameSink.LOG) -> bool:
    """The public door: whether this decoded name is secret vocabulary (#659).

    Log-side default; a caller-visible field passes ``sink=NameSink.CALLER_VISIBLE``.
    """
    return _opinion_is_secret_name(name.strip(), sink=sink)


def _redact_query(query: str, *, sink: NameSink) -> str:
    """The query string with every secret-named parameter's value masked.

    Only a secret value is rewritten: a caller's encoding, separators and valueless
    flags survive byte for byte, and a decoded value carrying a secret pair masks it.
    """
    pieces: list[str] = []
    start = 0
    for index, char in enumerate(query):
        if char not in _SEPARATORS or (char == ";" and not _semicolon_separates(query, index)):
            continue
        pieces.append(_redacted_pair(query[start:index], sink=sink))
        pieces.append(char)
        start = index + 1
    pieces.append(_redacted_pair(query[start:], sink=sink))
    return "".join(pieces)


def _semicolon_separates(text: str, index: int) -> bool:
    """True when the semicolon at ``index`` precedes a real ``name=value`` pair."""
    scan = index + 1
    while scan < len(text) and text[scan] not in "&;":
        if text[scan] == "=":
            return True
        scan += 1
    return False


def _wire_name_is_secret(raw_name: str, *, sink: NameSink, plus: bool) -> bool:
    """Whether a wire query name is secret raw or after its one decode."""
    decoded = unquote_plus(raw_name) if plus else unquote(raw_name)
    return is_secret_name(raw_name, sink=sink) or is_secret_name(decoded, sink=sink)


def _redacted_pair(chunk: str, *, sink: NameSink) -> str:
    """One raw ``name=value`` chunk: the value masked when its decoded name is secret.

    A name-less chunk is a flag with nothing to mask, so it stays as written.
    """
    raw_name, equals, raw_value = chunk.partition("=")
    if not equals:
        return chunk
    if _wire_name_is_secret(raw_name, sink=sink, plus=True):
        return f"{raw_name}={_REDACTED}"
    if _carries_a_nested_secret_pair(raw_value, sink=sink):
        decoded_value = _decode_percent_lenient(raw_value, plus=True)
        return f"{raw_name}={_redact_query(decoded_value, sink=sink)}"
    return chunk


def _carries_a_nested_secret_pair(value: str, *, sink: NameSink) -> bool:
    """Whether a decoded value holds a ``name=value`` pair whose name is secret.

    Punctuation alone is not a pair: a lone separator leaves a chunk with no ``=``, and a
    chunk with no ``=`` has no value to mask.
    """
    decoded = _decode_percent_lenient(value, plus=True)
    return any(is_secret_name(name, sink=sink) for name in _nested_pair_names(decoded))


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _percent_byte(text: str, scan: int) -> int | None:
    """The byte of a percent triad at ``scan``, or None for malformed hex."""
    pair = text[scan + 1 : scan + 3]
    if any(digit not in _HEX_DIGITS for digit in pair):
        return None
    return int(pair, 16)


def _utf8_run_length(first: int) -> int | None:
    """The UTF-8 run length a leading byte starts, or None when invalid."""
    if first < 0x80:
        return 1
    if 0xC2 <= first <= 0xDF:
        return 2
    if 0xE0 <= first <= 0xEF:
        return 3
    if 0xF0 <= first <= 0xF4:
        return 4
    return None


def _decode_percent_lenient(text: str, *, plus: bool) -> str:
    """Decode one UTF-8 sequence per position with <=4 byte lookahead, linearly."""
    pieces: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "+" and plus:
            pieces.append(" ")
            index += 1
            continue
        if char != "%" or index + 2 >= length:
            pieces.append(char)
            index += 1
            continue
        first = _percent_byte(text, index)
        size = None if first is None else _utf8_run_length(first)
        if first is None or size is None:
            pieces.append(char)
            index += 1
            continue
        if size == 1:
            pieces.append(chr(first))
            index += 3
            continue
        run = bytearray([first])
        scan = index + 3
        while len(run) < size and scan + 2 < length and text[scan] == "%":
            value = _percent_byte(text, scan)
            if value is None:
                break
            run.append(value)
            scan += 3
        if len(run) < size:
            pieces.append(char)
            index += 1
            continue
        try:
            decoded = bytes(run).decode("utf-8")
        except UnicodeDecodeError:
            pieces.append(char)
            index += 1
            continue
        pieces.append(decoded)
        index += size * 3
    return "".join(pieces)


def _nested_pair_names(decoded: str) -> list[str]:
    """The names of the pairs a decoded value holds, skipping empty and valueless chunks."""
    names: list[str] = []
    for chunk in decoded.replace(";", "&").split("&"):
        if chunk == "" or "=" not in chunk:
            continue
        names.append(chunk.partition("=")[0])
    return names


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
    if "/" not in rest:
        cut = min((rest.find(sep) for sep in "?#" if rest.find(sep) >= 0), default=len(rest))
        authority, tail = rest[:cut], rest[cut:]
        return f"{scheme}://{_masked_netloc(authority)}{_mask_pairs_in_text(tail, sink=sink)}"
    authority, _, remainder = rest.partition("/")
    path = _mask_pairs_in_text(remainder, sink=sink)
    if mask_path and path.strip("?/"):
        path = _REDACTED
    return f"{scheme}://{_masked_netloc(authority)}/{path}"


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
    if not parts.scheme:
        return "<unparseable-url>"
    masked_query = _redact_query(parts.query, sink=sink)
    netloc = _masked_netloc(parts.netloc)
    path = f"/{_REDACTED}" if mask_path and parts.path.strip("/") else parts.path
    suffix = f"?{masked_query}" if masked_query else ""
    fragment = ""
    if keep_fragment and parts.fragment:
        fragment = f"#{_mask_pairs_in_text('&' + parts.fragment, sink=sink)[1:]}"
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


_PAIR_MARKERS = frozenset("?&#;")  # fragment pairs and semicolon pairs are pairs too

#: A value may contain ``,`` (``#session=abc,def``), so it never ends one; a space does.
_PAIR_VALUE_TERMINATORS = frozenset("\"'<|`{}\\^")


def _ends_a_pair_value(char: str) -> bool:
    """True for a character that ends a pair's value rather than continuing it."""
    if char.isspace() or char == ">" or char in "&#;" or char in _PAIR_VALUE_TERMINATORS:
        return True
    return ord(char) < 32 or ord(char) == 127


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


def _secret_value_end(text: str, start: int) -> int:
    """Where a secret pair's value ends, consuming embedded terminator tails."""
    end = start
    while end < len(text):
        char = text[end]
        if char.isspace() or char in "&#" or ord(char) < 32 or ord(char) == 127:
            break
        if char == ";":
            if _semicolon_separates(text, end):
                break
            end += 1
            continue
        if char == ":" and (end + 1 == len(text) or text[end + 1].isspace()):
            break
        if char in _PAIR_VALUE_TERMINATORS or char == ">":
            if _terminator_closes(text, end):
                break
            end += 1
            continue
        end += 1
    return end


def _ends_a_pair_name(char: str) -> bool:
    """True for a character that ends a pair's name: the ``=``, a marker, or a space."""
    return char == "=" or char in _PAIR_MARKERS or char.isspace()


def _mask_pairs_in_text(text: str, *, sink: NameSink) -> str:
    """``text`` with every ``?``/``&``/``#``-delimited secret-named pair's value masked.

    One linear scan (no backtracking regex, #1414); the leading ``&`` makes a
    fragment's first pair look delimited, so text and fragments share it.
    """
    pieces: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        marker = text[pos]
        if marker not in _PAIR_MARKERS or (marker == ";" and not _semicolon_separates(text, pos)):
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
        value_end = scan + 1
        while value_end < length and not _ends_a_pair_value(text[value_end]):
            value_end += 1
        if _wire_name_is_secret(name, sink=sink, plus=False):
            pieces.append(f"{marker}{name}={_REDACTED}")
            pos = _secret_value_end(text, scan + 1)
        else:
            pieces.append(text[pos:value_end])
            pos = value_end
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
    """True when a schemeless ``//`` run begins at ``index``: the door's other span.

    Measured, ``x//y`` re-spans and renders identically, so an up-front ``@`` test or a
    preceding-character rule would be an unkillable branch; ``redact_url`` decides (#1948).
    """
    return text.startswith("//", index)


def _span_must_stop(text: str, index: int) -> bool:
    """True when the URL span under scan ends at ``index`` (#660).

    A span ends at a character no URL carries, or where a nested ``scheme://`` starts.
    """
    if _ends_a_url_span(text, index):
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


def redact_urls_in_text(
    text: str, *, mask_path: bool = False, keep_fragment: bool = False, escape_controls: bool = True
) -> str:
    """Every URL's safe form in LOG text, with controls escaped (#660, #1995).

    One linear scan rewrites only URL spans; ``escape_controls=False`` keeps caller
    echo bytes while the LOG vocabulary still masks code/zipcode deliberately.
    """
    masked = _masked_text(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=NameSink.LOG)
    return _log_safe(masked) if escape_controls else masked


def mask_urls_for_display(text: str, *, keep_fragment: bool = False) -> str:
    """Every URL's safe form in CALLER-VISIBLE text -- never for logs (#1995).

    Controls survive verbatim so a caller's field round-trips unchanged, and the sink is
    CALLER_VISIBLE by construction: a log line calls :func:`redact_urls_in_text` instead.
    """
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
]
