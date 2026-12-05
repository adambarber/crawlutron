"""URL redaction for log lines: the ONE chokepoint (#599).

A URL with credentials must never reach a log line; every log/serial form routes
through :func:`redact_url`. Names are decoded ONCE (#659): double-encoded pass.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, quote, unquote, urlsplit

from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion_is_secret_name

_REDACTED = "[REDACTED]"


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

    Splits on both ``&`` and ``;``, decodes each name before the secret test,
    and re-encodes the survivors (a decoded value carrying a secret pair too).
    """
    pairs: list[str] = []
    for chunk in query.replace(";", "&").split("&"):
        for raw_name, value in parse_qsl(chunk, keep_blank_values=True):
            if is_secret_name(raw_name, sink=sink):
                pairs.append(f"{raw_name}={_REDACTED}")
            else:
                # Re-encode: decoding must never resurrect separators or
                # delimiters that canonicalization encoded away.
                if ";" in value or "&" in value:
                    encoded_value = _redact_query(value, sink=sink)
                else:
                    encoded_value = quote(value, safe="")
                pairs.append(f"{quote(raw_name, safe='')}={encoded_value}")
    return "&".join(pairs)


def _masked_netloc(netloc: str) -> str:
    """The netloc with userinfo masked; host and port survive verbatim."""
    userinfo, _, hostport = netloc.rpartition("@")
    if not userinfo:
        return hostport
    return f"{_REDACTED}@{hostport}"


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
        return "<unparseable-url>"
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
    return "".join(f"\\x{ord(ch):02x}" if ord(ch) < 32 or ord(ch) == 127 else ch for ch in flat)


_PAIR_MARKERS = frozenset("?&#")  # a fragment's pairs are pairs too (`#token=x`)

#: Characters that end a pair's value; ``,`` is absent on purpose, since a value may
#: contain one (``#session=abc,def``) and truncating it would leak the suffix.
_PAIR_VALUE_TERMINATORS = frozenset("\"'<|`{}\\^")


def _ends_a_pair_value(char: str) -> bool:
    """True for a character that ends a pair's value rather than continuing it."""
    return char in "&#" or char in _PAIR_VALUE_TERMINATORS or ord(char) < 32 or ord(char) == 127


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
        value_end = scan + 1
        while value_end < length and not _ends_a_pair_value(text[value_end]):
            value_end += 1
        if is_secret_name(unquote(name), sink=sink):
            pieces.append(f"{marker}{name}={_REDACTED}")
        else:
            pieces.append(text[pos:value_end])
        pos = value_end
    return "".join(pieces)


_URL_TERMINATORS = frozenset("\"'<>,|`{}\\^")  # never part of a URL, so they end a span


def _scheme_run_end(text: str, start: int) -> int:
    """Index just past a URL scheme's own characters at ``start`` (``start`` when none)."""
    length = len(text)
    if not (text[start].isascii() and text[start].isalpha()):
        return start
    scan = start + 1
    while scan < length and text[scan].isascii() and (text[scan].isalnum() or text[scan] in "+.-"):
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
    if previous.isascii() and (previous.isalnum() or previous in "+.-"):
        return False
    run_end = _scheme_run_end(text, index)
    return run_end > index and text[run_end : run_end + 3] == "://" and run_end + 3 < len(text)


def redact_urls_in_text(
    text: str,
    *,
    mask_path: bool = False,
    escape_controls: bool = True,
    keep_fragment: bool = False,
    sink: NameSink = NameSink.LOG,
) -> str:
    """Every URL's safe form inside free exception text (#660).

    One linear scan rewrites only ``scheme://`` spans; caller-visible fields keep the
    fragment and pass ``escape_controls=False`` with the caller-visible sink (#1951).
    """
    pieces: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        run_end = _scheme_run_end(text, pos)
        if run_end == pos or text[run_end : run_end + 3] != "://" or run_end + 3 >= length:
            pieces.append(text[pos:run_end] or text[pos])
            pos = max(run_end, pos + 1)
            continue
        end = run_end + 3
        while end < length and not _ends_a_url_span(text[end]) and not _starts_a_nested_link(text, end):
            end += 1
        pieces.append(redact_url(text[pos:end], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink))
        pos = end
    masked = _mask_pairs_in_text("".join(pieces), sink=sink)
    return _log_safe(masked) if escape_controls else masked


__all__ = [
    "is_secret_name",
    "redact_url",
    "redact_urls_in_text",
    "redacted_marker",
]
