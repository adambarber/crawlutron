"""Text redaction: thin consumer over the typed SpanModel owner.

Masks secret name/value assignments and URL-bearing tokens through both text
doors (LOG and CALLER_VISIBLE), preserving quiet bytes byte-identically.

Grammar-bearing text is owned by :class:`SpanModel` (the single typed text-span
model). This module is a thin consumer: it runs URL masking, then applies the
edits computed from :class:`SpanModel` assignments plus whole-token masking for
tokens that carry a secret pair anywhere in them.
"""

from __future__ import annotations

from safe_url._url_syntax import RefusedReference, parse_reference
from safe_url.projection import project_url
from safe_url.redaction_outcome import MaskReason
from safe_url.redaction_outcome import redacted_marker as _outcome_marker
from safe_url.secret_name_opinion import NameSink, _NameClass, classify_name, is_secret_name
from safe_url.text_delimiters import (
    _ASCII_WS,
    _BY_CLOSER,
    _BY_OPENER,
    _CONTAINER_OPENERS,
    _SEPARATOR_CHARS,
    Separator,
    _is_invisible_char,
    _pair_key_names,
    _scan_wrapper,
    _strip_outer_wrappers,
)
from safe_url.text_span_model import SpanModel
from safe_url.text_spans import TokenKind

__all__ = ["mask_text", "redacted_marker", "TokenKind"]

_REDACTED = _outcome_marker()
_QUIET_PAIR = _REDACTED + " " + _REDACTED
_URL_MARKERS = frozenset("/<>")
_FIELD_SEPARATOR = "&"


def _mask_url_tokens(text: str, *, sink: NameSink) -> str:
    """Mask whitespace tokens that are (possibly wrapped) URL references.

    A masked URL token is replaced whole with ``[REDACTED]``; a quiet URL is
    returned byte-identically. Non-URL tokens are left for the SpanModel pass.
    When a masked URL token is followed by a separator/value chain, that chain
    is consumed too (an open pair whose name is the masked URL).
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
            kept_quiet = projection.is_quiet and not projection.is_unparseable
            if kept_quiet:
                out.append(token)
            elif projection.is_unparseable:
                # A scheme-bearing but unparseable URL: keep the scheme and mask the
                # rest (userinfo), e.g. ``https://user:pass`` -> ``https://[REDACTED]``.
                if token.startswith("https://"):
                    out.append("https://" + _REDACTED)
                elif token.startswith("http://"):
                    out.append("http://" + _REDACTED)
                else:
                    out.append(_REDACTED)
            elif projection.reason is MaskReason.USERINFO:
                # Userinfo is masked but the scheme and host are preserved.
                out.append(projection.text)
            else:
                out.append(_REDACTED)
            # Consume a trailing separator/value chain only when the masked URL
            # token ends in a separator (``?token= value``) or one follows after
            # whitespace (``?token = value``). A quiet URL is returned byte-identically
            # and must not swallow a following ``= value`` chain; a bare masked
            # path/authority token (``/token=SECRET next``) must not swallow a
            # following word either.
            if not kept_quiet:
                probe = end
                while probe < length and text[probe] in " \t":
                    probe += 1
                consume = (
                    bool(token)
                    and token[-1] in _SEPARATOR_CHARS
                    or (probe < length and text[probe] in _SEPARATOR_CHARS)
                )
                if consume:
                    index = _extend_value(text, end, length)[0]
                else:
                    index = end
            else:
                index = end
            continue
        else:
            out.append(token)
        index = end
    return "".join(out)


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


def _strip_sentence_punctuation(text: str) -> str:
    """Trim trailing sentence punctuation and unmatched delimiter closers."""
    end = len(text)
    while end > 0 and (text[end - 1] in ".,;:!?" or text[end - 1] in _BY_CLOSER):
        end -= 1
    return text[:end]


def _extend_value(text: str, pos: int, limit: int) -> tuple[int, bool]:
    """Consume the separator and value starting right after a secret name.

    ``pos`` points just after the name. The separator run (if present) and the
    value are consumed; invisible-only runs are transparent, quoted wrappers are
    absorbed whole, and consumption continues across separator chains and
    subsequent secret tokens. A token right after a separator run is consumed
    regardless (it is an attachment such as ``=x``); after a real value, a
    non-secret token stops consumption. Stops at a record break (``\\n``/
    ``\\r``) or end of text.

    Returns ``(mask_end, consumed_real)`` where ``mask_end`` is the exclusive end
    of the masked region (the separator is included when present) and
    ``consumed_real`` is whether a real (non-invisible) value token was consumed.
    When nothing real is consumed this is an open pair: ``mask_end`` is the end
    of the separator run and trailing bytes must be preserved.
    """
    index = pos
    sep_end = index
    consumed_real = False
    after_separator = False
    while True:
        while index < limit and text[index] in " \t":
            index += 1
        if index >= limit or text[index] in "\n\r":
            return (sep_end if not consumed_real else index), consumed_real
        if text[index] in _SEPARATOR_CHARS:
            while index < limit and text[index] in _SEPARATOR_CHARS:
                index += 1
            sep_end = index
            after_separator = True
            continue
        end = index
        # Angle brackets are consumed as part of a value (e.g. ``token=SECRET<``)
        # rather than stopping it, so they are not value span stoppers here.
        stoppers = (
            (frozenset(_BY_OPENER) - {"<", ">"})
            | (frozenset(_BY_CLOSER) - {">", "<"})
            | _SEPARATOR_CHARS
            | _ASCII_WS
        )
        while end < limit and text[end] not in stoppers:
            end += 1
        token = text[index:end]
        if not token:
            return (sep_end if not consumed_real else index), consumed_real
        if token[0] in _BY_OPENER:
            index = _scan_wrapper(text, index, limit, _BY_OPENER[token[0]])
            consumed_real = True
            after_separator = False
            sep_end = index
            continue
        if all(_is_invisible_char(char) for char in token):
            index = end
            continue  # invisible-only run is transparent
        if consumed_real and not after_separator and not is_secret_name(token):
            return sep_end, consumed_real
        index = end
        consumed_real = True
        after_separator = False
        sep_end = index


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


def _is_single_token(text: str, name_start: int, value_end: int | None) -> bool:
    if value_end is None:
        return False
    return not any(char in _ASCII_WS for char in text[name_start:value_end])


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
        value_end = assignment.value_end
        quiet = assignment.quiet_prefix
        # Open pair (empty / missing value): fail closed, consume to record end.
        if value_end is None:
            value_end = _record_end(text, name_end)

        if quiet is not None:
            # P1: drop the quiet exception prefix, mask through record end.
            q_start = name_start - len(quiet)
            end = _record_end(text, assignment.value_end if assignment.value_end is not None else name_end)
            edits.append((q_start, end, _QUIET_PAIR))
            continue

        end, _consumed_real = _extend_value(text, name_end, len(text))

        record_start = assignment.name_start == 0 or text[assignment.name_start - 1] in "\n\r"
        if (
            record_start
            and _is_single_token(text, name_start, assignment.value_end)
            and assignment.separator is Separator.EQUALS
            and not any(m in text[name_start:name_end] for m in _URL_MARKERS)
        ):
            if not (
                assignment.value_end is not None
                and assignment.value_end > assignment.name_end
                and text[assignment.value_end - 1] in _URL_MARKERS
            ):
                end = _record_end(text, name_end)
                while end > name_start and text[end - 1] in _ASCII_WS:
                    end -= 1

        if assignment.is_quoted:
            # P0 quoted key: collapse name + value to one marker.
            keep = _preserve_end(text, name_start, name_end)
            if keep is not None:
                edits.append((keep, value_end, _REDACTED))
            else:
                if (
                    name_start >= 2
                    and text[name_start - 2] in _CONTAINER_OPENERS
                    and text[name_start - 1] in _BY_OPENER
                ):
                    edits.append((name_start - 2, value_end, _REDACTED))
                else:
                    edits.append((name_start, value_end, _REDACTED))
                # A top-level quoted value followed by a comma collapses the rest
                # of the line (a container-quoted key keeps its siblings).
                end2 = edits[-1][1]
                if not assignment.in_container and end2 < len(text) and text[end2] == ",":
                    edits[-1] = (edits[-1][0], _record_end(text, end2), edits[-1][2])
            continue

        # Absorb leading invisible characters into the masked name span so that
        # e.g. ``prefix \xa0token= SECRET`` masks from the invisible char. A
        # record break is a boundary, never absorbed.
        start = name_start
        while start > 0 and _is_invisible_char(text[start - 1]) and text[start - 1] not in "\n\r":
            start -= 1
        edits.append((start, end, _REDACTED))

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


def _absorb_userinfo_host(text: str) -> str:
    """Absorb an optional word between a masked credential and an ``@host``
    reference, e.g. ``[REDACTED] word@host/x`` -> ``[REDACTED]@host/x`` and
    ``[REDACTED] @host`` -> ``[REDACTED]@host``. A bare address like
    ``user@example.com`` is not touched because the host is not followed by a
    path, end of text, or whitespace.
    """
    marker = _REDACTED
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        j = text.find(marker, i)
        if j == -1:
            out.append(text[i:])
            break
        out.append(text[i : j + len(marker)])
        k = j + len(marker)
        m = k
        while m < n and text[m] in " \t":
            m += 1
        while m < n and (text[m].isalnum() or text[m] == "_"):
            m += 1
        if m < n and text[m] == "@":
            p = m + 1
            q = p
            while q < n and (text[q].isalnum() or text[q] == "_"):
                q += 1
            if q > p and (q >= n or text[q] in "/ \t\r\n"):
                i = m
                continue
        i = k
    return "".join(out)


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
    return _absorb_userinfo_host("".join(out))


def redacted_marker() -> str:
    return _REDACTED
