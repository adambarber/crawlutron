"""Typed lexical scanner for delimited key spans across whitespace gaps.

The default ASCII-whitespace split breaks a quoted key that contains an internal
space (``{"api key":"SECRET"}``), so the key is never seen whole and the secret
leaks. This module owns one delimiter-aware segmenter that reuses the delimiter
state machine from :mod:`safe_url.text_delimiters`. A span starts at a quote
opener, absorbs ASCII/NBSP/EM-SPACE/IDEOGRAPHIC gaps while inside the quote,
ends at the matching closer, and extends through any following separator run
(``=`` or ``:``). The original substring span is handed to the existing
:func:`safe_url.text_spans.parse_assignment_key` (no second parser).

Container wrappers (``{``, ``[``, ``(``) are not quote spans and are left as
separate segments for the existing ``_wrapper_tail_end`` machinery. A plain
unquoted key such as ``api key: SECRET`` is never guessed: without an open
quote the space still splits, so only a delimiter-delimited key span is
trusted. Record breaks (``\\n``, ``\\r``) inside a quote are never absorbed,
so an unterminated quote fails closed to the record end.
"""

from __future__ import annotations

from safe_url import text_delimiters as _delims
from safe_url.text_spans import SegmentKind, _has_record_break, _Segment
from safe_url.text_spans import _segments as _plain_segments

__all__ = []

#: Quote wrapper kinds whose interior gaps must not split a key span.
_QUOTE_KINDS = frozenset(
    {
        _delims.WrapperKind.DOUBLE_QUOTE,
        _delims.WrapperKind.SINGLE_QUOTE,
        _delims.WrapperKind.BACKTICK,
        _delims.WrapperKind.CURLY_DOUBLE,
        _delims.WrapperKind.CURLY_SINGLE,
        _delims.WrapperKind.GUILLEMET,
        _delims.WrapperKind.SINGLE_GUILLEMET,
    }
)

#: Unicode whitespace characters that act as gaps inside quoted spans beyond
#: ASCII space/tab (NBSP, EM space, ideographic space).
_GAP_CHARS = frozenset("\u00a0\u2003\u3000")


def _is_gap_char(char: str) -> bool:
    return char in " \t\n\r\f\v" or char in _GAP_CHARS


def _has_quote_on_stack(state: _delims._DelimiterState) -> bool:
    """True when the delimiter stack contains a quote (not a container)."""
    return any(d.kind in _QUOTE_KINDS for d in state.stack)


def _segments(text: str) -> list[_Segment]:
    """Split into gaps and content segments, keeping quoted key spans whole.

    The original whitespace split is produced first. A span starts at a quote
    opener, absorbs gaps while quotes stay open, ends at the matching closer
    (which is absorbed into the same segment), and extends through any
    following separator run (``=`` or ``:``). The original substring span is
    handed to ``parse_assignment_key`` whole.

    Container wrappers are not quote spans. Record breaks are never absorbed.
    """
    parts = _plain_segments(text)
    # Only do delimiter-aware merging when the text starts with a quote opener.
    # Texts starting with container delimiters ({,},[,],(,)) or non-delimiters
    # use the plain segments directly, which is much faster!
    if not text or text[0] not in _delims._BY_OPENER or _delims._BY_OPENER[text[0]].kind not in _QUOTE_KINDS:
        return parts

    merged: list[_Segment] = []
    index = 0
    length = len(parts)
    state = _delims._DelimiterState()

    while index < length:
        current = parts[index]
        if current.kind is SegmentKind.CONTENT:
            state_before = state
            state, _closed = _delims._feed_delimiters(state, current.text)
            if state.ambiguous:
                # Ambiguous delimiter state: do not merge, reset state.
                state = _delims._DelimiterState()
                merged.append(current)
                index += 1
                continue
            acc = current.text
            index += 1
            # Absorb gaps while a quote stays open. Merge following content only
            # while the quote is still open after it; a segment that closes the
            # quote is left separate for the wrapper machinery's strict-close
            # check. Record breaks are never absorbed.
            if _has_quote_on_stack(state_before) or _has_quote_on_stack(state):
                while index < length:
                    nxt = parts[index]
                    if nxt.kind is SegmentKind.GAP:
                        if _has_record_break(nxt.text):
                            break
                        if all(_is_gap_char(c) for c in nxt.text):
                            acc += nxt.text
                            index += 1
                            continue
                        break
                    if nxt.kind is SegmentKind.CONTENT:
                        next_state, _ = _delims._feed_delimiters(state, nxt.text)
                        if next_state.ambiguous:
                            break
                        if not _has_quote_on_stack(next_state):
                            # This segment closes the quote: leave it separate.
                            break
                        acc += nxt.text
                        state = next_state
                        index += 1
                        continue
                    break
            merged.append(_Segment(SegmentKind.CONTENT, acc))
        else:
            merged.append(current)
            index += 1

    return merged
