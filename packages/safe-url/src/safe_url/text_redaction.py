"""Text redaction: thin consumer over the typed SpanModel owner.

Masks secret name/value assignments and URL-bearing tokens through both text
doors (LOG and CALLER_VISIBLE), preserving quiet bytes byte-identically.

Grammar-bearing text is owned by :class:`SpanModel` (the single typed text-span
model). This module is a thin consumer: it runs URL masking, then applies the
edits computed by :class:`SpanModel` plus whole-token masking for tokens that
carry a secret pair anywhere in them.
"""

from __future__ import annotations

from safe_url._url_syntax import RefusedReference, parse_reference
from safe_url.projection import project_url
from safe_url.redaction_outcome import redacted_marker
from safe_url.secret_name_opinion import NameSink, _NameClass, classify_name, is_secret_name
from safe_url.text_span_model import SpanModel
from safe_url.text_spans import Separator, TokenKind
from safe_url.text_delimiters import (
    _BY_OPENER,
    _CONTAINER_KINDS,
    DELIMITERS,
    _pair_key_names,
    _strip_outer_wrappers,
    _strip_sentence_punctuation,
    _trailing_separator,
)
from safe_url.text_delimiters import DELIMITERS, WrapperKind

__all__ = ["TokenKind", "mask_text"]

_REDACTED = redacted_marker()
_QUIET_PAIR = _REDACTED + " " + _REDACTED
_CONTAINER_OPENERS = frozenset(
    delimiter.opener for delimiter in DELIMITERS if delimiter.kind in _CONTAINER_KINDS
)
_URL_MARKERS = frozenset("/<>")
_ASCII_WS = frozenset(" \t\n\r\f")
_FIELD_SEPARATOR = "&"

# ---------------------------------------------------------------------------
# URL token masking (whole-token masking for URL references)
# ---------------------------------------------------------------------------

_LOG_ESCAPES: dict[str, str] = {"\r": "\\r", "\n": "\\n", "\t": "\\t"}
for _code in range(128):
    if (_code < 32 or _code == 127) and chr(_code) not in _LOG_ESCAPES:
        _LOG_ESCAPES[chr(_code)] = f"\\x{_code:02x}"
for _code in range(0x80, 0xA0):
    _LOG_ESCAPES[chr(_code)] = f"\\x{_code:02x}"
for _code in (0x2028, 0x2029):
    _LOG_ESCAPES[chr(_code)] = f"\\u{_code:04x}"
_LOG_ESCAPE_TABLE = str.maketrans(_LOG_ESCAPES)


def _is_url_token(token: str) -> bool:
    """Whether one whitespace token is (or wraps) a URL reference."""
    parsed = parse_reference(token, allow_bare=False)
    if not isinstance(parsed, RefusedReference):
        return True
    stripped = _strip_sentence_punctuation(token)
    if stripped and stripped != token:
        inner = parse_reference(stripped, allow_bare=False)
        if not isinstance(inner, RefusedReference):
            return True
    return token.startswith(("http://", "https://", "//", "/", "?", "#", "./", "../"))


def _mask_url_tokens(text: str, *, sink: NameSink) -> str:
    """Mask whitespace tokens that are (possibly wrapped) URL references.

    A masked URL token is replaced whole with ``[REDACTED]``; a quiet URL is
    returned byte-identically. Non-URL tokens are left for the SpanModel pass.
    """
    out: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in _ASCII_WS:
            end = index
            while end < length and text[end] in _ASCII_WS:
                end += 1
            out.append(text[index:end])
            index = end
            continue
        end = index
        while end < length and text[end] not in _ASCII_WS:
            end += 1
        token = text[index:end]
        if _is_url_token(token):
            core = token
            if isinstance(parse_reference(token, allow_bare=False), RefusedReference):
                candidate = _strip_sentence_punctuation(token)
                if candidate and candidate != token:
                    core = candidate
                candidate = _strip_outer_wrappers(token)
                if candidate and candidate != token:
                    core = candidate
            projection = project_url(core, sink=sink)
            if projection.is_quiet and not projection.is_unparseable:
                out.append(token)
            else:
                out.append(_REDACTED)
        else:
            out.append(token)
        index = end
    return "".join(out)


# ---------------------------------------------------------------------------
# Whole-token secret-pair detection
# ---------------------------------------------------------------------------

def _valueless_candidate(piece: str) -> bool:
    if piece.isalnum():
        return False
    if any(not char.isascii() for char in piece):
        return True
    if any(char in "#?;&%" for char in piece):
        return True
    if "@" in piece or ":" in piece[:-1]:
        return True
    return False


def _pair_secret(text: str, *, sink: NameSink) -> bool:
    """Whether one non-URL token carries a secret pair name or valueless secret name."""
    if not any(map(str.isalpha, text)):
        return False
    at = text.rfind("@")
    if at >= 0 and ":" in text[:at]:
        return True
    for piece in text.split(_FIELD_SEPARATOR):
        if not piece:
            continue
        if any(char in piece for char in "=:"):
            has_equal = "=" in piece
            for name in _pair_key_names(piece):
                stripped = _strip_outer_wrappers(name)
                if not has_equal and classify_name(stripped) is _NameClass.QUIET:
                    continue
                if is_secret_name(stripped, sink=sink):
                    return True
        elif _valueless_candidate(piece) and is_secret_name(piece, sink=sink):
            return True
    return False


# ---------------------------------------------------------------------------
# SpanModel-driven edit computation
# ---------------------------------------------------------------------------

def _record_end(text: str, start: int) -> int:
    end = start
    length = len(text)
    while end < length and text[end] not in "\n\r":
        end += 1
    return end


def _preserve_end(text: str, name_start: int, name_end: int) -> int | None:
    """End of the preservable prefix of a secret name (first real segment plus
    trailing whitespace), or None when there is nothing preservable."""
    name_text = text[name_start:name_end]
    segments = [seg for seg in name_text.split() if len(seg) > 1]
    if len(segments) < 2:
        return None
    first = segments[0]
    seg_end = len(first)
    while seg_end < len(name_text) and name_text[seg_end] in _ASCII_WS:
        seg_end += 1
    return name_start + seg_end


def _token_end(text: str, pos: int, length: int) -> int:
    if pos < length and text[pos] in _ASCII_WS:
        return pos
    end = pos
    while end < length and text[end] not in _ASCII_WS:
        end += 1
    return end


def _consume_chain(text: str, pos: int, length: int) -> int:
    """Consume continuation assignments ``=x`` / ``:x`` with no name."""
    while pos < length:
        n = pos
        while n < length and text[n] in _ASCII_WS:
            n += 1
        if n >= length:
            break
        end = n
        while end < length and text[end] not in _ASCII_WS:
            end += 1
        token = text[n:end]
        parsed = parse_assignment_key(token)
        if parsed.kind is None or parsed.name or parsed.separator is None:
            break
        pos = end
    return pos


def _compute_edits(text: str, model: SpanModel, *, sink: NameSink) -> list[tuple[int, int, str]]:
    """Compute the masking edits for one line of text.

    Returns a list of (start, end, replacement) tuples, sorted by start, that
    do not overlap. SpanModel assignments take precedence over whole-token
    secret-pair hits.
    """
    assignments = sorted(model.assignments, key=lambda assignment: assignment.name_start)
    edits: list[tuple[int, int, str]] = []
    for assignment in assignments:
        if edits and assignment.name_start < edits[-1][1]:
            continue  # consumed by an earlier edit
        name_start = assignment.name_start
        name_end = assignment.name_end
        value_start = assignment.value_start
        value_end = assignment.value_end
        quiet = assignment.quiet_prefix

        # Open pair (empty / missing value): fail closed, consume to record end.
        if value_start is None or value_end is None or value_end <= value_start:
            value_end = _record_end(text, name_end)
            value_start = value_end

        if quiet is not None:
            # P1: drop the quiet exception prefix, split into two markers.
            q_start = name_start - len(quiet)
            edits.append((q_start, _record_end(text, value_end), _QUIET_PAIR))
            continue

        if assignment.is_quoted:
            # P0 quoted key: collapse name + value to one marker.
            keep = _preserve_end(text, name_start, name_end)
            if keep is not None:
                edits.append((keep, value_end, _REDACTED))
            else:
                # One real segment: mask from the container opener (glued) or
                # quote opener (spaced) through the value end.
                if (
                    name_start >= 2
                    and text[name_start - 2] in _CONTAINER_OPENERS
                    and text[name_start - 1] in _BY_OPENER
                ):
                    edits.append((name_start - 2, value_end, _REDACTED))
                else:
                    edits.append((name_start - 1, value_end, _REDACTED))
                # A wholly-collapsed single-field container consumes a trailing
                # comma or container closer; a brace-preserving P0 edit keeps them.
                end = edits[-1][1]
                if end < len(text) and text[end] in ",}":
                    edits[-1] = (edits[-1][0], end + 1, edits[-1][2])
            continue

        # Unquoted key, no quiet prefix: collapse to one marker.
        end = value_end
        single_token = not any(c in _ASCII_WS for c in text[name_start:value_end])
        record_start = name_start == 0 or text[name_start - 1] in "\n\r"
        if (
            single_token
            and record_start
            and assignment.separator is Separator.EQUALS
            and not any(m in text[name_start:name_end] for m in _URL_MARKERS)
        ):
            end = _record_end(text, name_end)
        else:
            end = _consume_chain(text, value_end, len(text))
            end = _token_end(text, end, len(text))
        edits.append((name_start, end, _REDACTED))

    # Whole-token masking for tokens that carry a secret pair anywhere, unless a
    # SpanModel assignment already owns the region.
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in _ASCII_WS:
            index += 1
            continue
        end = index
        while end < length and text[end] not in _ASCII_WS:
            end += 1
        token = text[index:end]
        if _pair_secret(token, sink=sink) and not _is_url_token(token):
            overlapped = any(
                assignment.name_start < end and index < (assignment.value_end or assignment.name_end)
                for assignment in assignments
            )
            if not overlapped:
                edits.append((index, end, _REDACTED))
        index = end

    edits.sort(key=lambda edit: edit[0])
    return edits


def mask_text(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    mask_path: bool = False,
    keep_fragment: bool = False,
) -> str:
    """Mask every secret assignment and URL in ``text``, preserving quiet bytes."""
    text = _mask_url_tokens(text, sink=sink)
    model = SpanModel(text)
    edits = _compute_edits(text, model, sink=sink)
    out: list[str] = []
    cursor = 0
    for start, end, replacement in edits:
        if start < cursor:
            continue
        out.append(text[cursor:start])
        out.append(replacement)
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


def mask_urls_for_display(text: str, *, keep_fragment: bool = False) -> str:
    """Every whitespace token's safe form in CALLER-VISIBLE text -- never for logs (#1995)."""
    return mask_text(text, mask_path=False, keep_fragment=keep_fragment, sink=NameSink.CALLER_VISIBLE)


def redact_urls_in_text(
    text: str, *, mask_path: bool = False, keep_fragment: bool = False, escape_controls: bool = True
) -> str:
    """Every whitespace token's safe form in LOG text, with controls escaped (#660)."""
    masked = mask_text(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=NameSink.LOG)
    if not escape_controls:
        return masked
    return masked.translate(_LOG_ESCAPE_TABLE)


def redacted_marker() -> str:
    return _REDACTED


def credential_finding(value: str, *, sink: NameSink = NameSink.LOG):
    return None
