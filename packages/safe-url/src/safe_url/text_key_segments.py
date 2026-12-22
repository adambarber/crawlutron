"""Delimiter-aware segmenter for quoted key spans across whitespace gaps.

Absorbs gaps inside quotes, ends at the closer, extends through ``=``/``:``.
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


def _find_quote_close_index(state: _delims._DelimiterState, text: str, quote_kinds: frozenset) -> int | None:
    """First index of the closer that pops a QUOTE_KIND from the stack.

    Returns None if no quote is on the stack or the closer is not found.
    """
    closer_char: str | None = None
    for d in reversed(state.stack):
        if d.kind in quote_kinds:
            closer_char = d.closer
            break
    if closer_char is None:
        return None
    return text.find(closer_char)


def _has_quote_on_stack(state: _delims._DelimiterState) -> bool:
    """True when the delimiter stack contains a quote (not a container)."""
    return any(d.kind in _QUOTE_KINDS for d in state.stack)


def _absorb_inside_quote(
    parts: list[_Segment],
    index: int,
    state: _delims._DelimiterState,
    acc: str,
    *,
    quote_kinds: frozenset,
) -> tuple[str, int, _delims._DelimiterState, bool]:
    """Absorb gaps/content while a quote stays open inside ``acc``. Record breaks stop
    absorption; ``:``/``=`` stops absorption (complete assignment).
    """
    length = len(parts)
    segments_absorbed = False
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
            quote_depth_before = sum(1 for d in state.stack if d.kind in quote_kinds)
            next_state, _closed = _delims._feed_delimiters(state, nxt.text)
            quote_depth_after = sum(1 for d in next_state.stack if d.kind in quote_kinds)
            if next_state.ambiguous:
                break
            if quote_depth_after < quote_depth_before:
                # This segment closes a quote: include the closer plus any
                # following separator run (: or =), then put back the rest.
                close_index = _find_quote_close_index(state, nxt.text, quote_kinds)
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
            acc += nxt.text
            state = next_state
            index += 1
            segments_absorbed = True
            continue
        break
    return acc, index, state, segments_absorbed


def _segments(text: str) -> list[_Segment]:
    """Split into gaps and content segments, keeping quoted key spans whole; spans start at
    quote openers, absorb gaps inside quotes, end at closers, extend through ``=``/``:``.
    """
    parts = _plain_segments(text)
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
                state = _delims._DelimiterState()
                merged.append(current)
                index += 1
                continue
            acc = current.text
            index += 1
            merge_start = index - 1
            segments_absorbed = False
            if _has_quote_on_stack(state) and ":" not in acc and "=" not in acc:
                acc, index, state, segments_absorbed = _absorb_inside_quote(
                    parts, index, state, acc, quote_kinds=_QUOTE_KINDS
                )
            if segments_absorbed and (":" in acc or "=" in acc):
                merged.append(_Segment(SegmentKind.CONTENT, acc))
            else:
                for j in range(merge_start, index):
                    merged.append(parts[j])
                continue
        else:
            merged.append(current)
            index += 1

    return merged
