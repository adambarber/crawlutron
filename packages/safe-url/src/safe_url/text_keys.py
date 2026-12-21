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

Only spans that contain a separator (``:`` or ``=``) are kept merged; a merged
value-only span (e.g. ``"hunter two"``) has no separator and would change
``parse_assignment_key`` to return ``NONE``, breaking the existing per-segment
handling. A segment that opens and closes a quote within itself (e.g.
``"token":"SECRET"``) is not merged, since there is no gap to absorb.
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


def _find_quote_close_index(state: _delims._DelimiterState, text: str, quote_kinds: frozenset) -> int | None:
    """Find the index of the first char that pops a QUOTE_KIND from the stack.

    Finds the closer character for the topmost quote on the stack and returns
    its first index in ``text``. Returns None if no quote is on the stack or
    the closer is not found.
    """
    closer_char: str | None = None
    for d in reversed(state.stack):
        if d.kind in quote_kinds:
            closer_char = d.closer
            break
    if closer_char is None:
        return None
    return text.find(closer_char)


def _segments(text: str) -> list[_Segment]:
    """Split into gaps and content segments, keeping quoted key spans whole.

    The original whitespace split is produced first. A span starts at a quote
    opener, absorbs whitespace and Unicode gaps while inside the quote, ends at
    the matching closer, and extends through any following separator run. The
    original substring span is handed to ``parse_assignment_key`` whole.

    Container wrappers are not quote spans. Record breaks are never absorbed.
    Only spans that contain a separator (``:`` or ``=``) are kept merged.
    """
    parts = _plain_segments(text)
    # Only do delimiter-aware merging when the first segment starts with a
    # quote or container opener. Texts starting with plain words (e.g.
    # ``token="VALUE ONE"``) are left as-is, since merging would change the
    # parsing path and trigger spurious fail-closed behavior.
    first = parts[0] if parts else None
    if first is None or first.kind is not SegmentKind.CONTENT or not first.text:
        return parts
    first_kind_obj = _delims._BY_OPENER.get(first.text[0])
    if first_kind_obj is None:
        return parts
    if first_kind_obj.kind not in _QUOTE_KINDS and first_kind_obj.kind not in (
        _delims.WrapperKind.PAREN,
        _delims.WrapperKind.BRACKET,
        _delims.WrapperKind.BRACE,
    ):
        return parts

    merged: list[_Segment] = []
    index = 0
    length = len(parts)
    state = _delims._DelimiterState()

    while index < length:
        current = parts[index]
        if current.kind is SegmentKind.CONTENT:
            state, _closed = _delims._feed_delimiters(state, current.text)
            if state.ambiguous:
                # Ambiguous delimiter state: do not merge, reset state.
                state = _delims._DelimiterState()
                merged.append(current)
                index += 1
                continue
            acc = current.text
            index += 1
            merge_start = index - 1
            segments_absorbed = False
            # Absorb gaps while a quote stays open. Merge following content only
            # while the quote is still open after it; a segment that closes the
            # quote is left separate for the wrapper machinery's strict-close
            # check. Record breaks are never absorbed. A segment that already
            # contains a separator (: or =) is a complete assignment and must
            # not be merged, since merging would change its parsing path.
            if _has_quote_on_stack(state) and ":" not in acc and "=" not in acc:
                while index < length:
                    nxt = parts[index]
                    if nxt.kind is SegmentKind.GAP:
                        if _has_record_break(nxt.text):
                            break
                        if all(_is_gap_char(c) for c in nxt.text):
                            acc += nxt.text
                            index += 1
                            segments_absorbed = True
                            continue
                        break
                    if nxt.kind is SegmentKind.CONTENT:
                        quote_depth_before = sum(1 for d in state.stack if d.kind in _QUOTE_KINDS)
                        next_state, _closed = _delims._feed_delimiters(state, nxt.text)
                        quote_depth_after = sum(1 for d in next_state.stack if d.kind in _QUOTE_KINDS)
                        if next_state.ambiguous:
                            break
                        if quote_depth_after < quote_depth_before:
                            # This segment closes a quote: include the closer
                            # plus any following separator run (: or =), then
                            # put back the rest for the wrapper machinery.
                            close_index = _find_quote_close_index(state, nxt.text, _QUOTE_KINDS)
                            if close_index is not None:
                                end = close_index + 1
                                while end < len(nxt.text) and nxt.text[end] in ":=":
                                    end += 1
                                acc += nxt.text[:end]
                                remaining = nxt.text[end:]
                                if remaining:
                                    parts[index] = _Segment(SegmentKind.CONTENT, remaining)
                                else:
                                    index += 1
                                state = next_state
                                segments_absorbed = True
                                break
                            break
                        acc += nxt.text
                        state = next_state
                        index += 1
                        segments_absorbed = True
                        continue
                    break
            # Only keep the merged result if segments were actually absorbed
            # (a gap or content was merged into the acc) AND the result contains
            # a separator (: or =). A segment that opens and closes a quote
            # within itself (e.g. ``"token":"SECRET"``) has no gap to absorb,
            # so segments_absorbed stays False and we re-emit the originals.
            if segments_absorbed and (":" in acc or "=" in acc):
                merged.append(_Segment(SegmentKind.CONTENT, acc))
            else:
                # Merge didn't help: re-emit the original segments instead.
                for j in range(merge_start, index):
                    merged.append(parts[j])
                continue
        else:
            merged.append(current)
            index += 1

    return merged
