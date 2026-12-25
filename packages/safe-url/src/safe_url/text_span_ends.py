"""Typed span-end helpers consumed by the text redaction model."""

from __future__ import annotations

from typing import TYPE_CHECKING

from safe_url import text_spans as _spans
from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.text_delimiters import _DelimiterScan, _feed_delimiters
from safe_url.text_spans import (
    AssignmentKind,
    Separator,
    _attached_state,
    _has_record_break,
    _leading_delimiter,
    _mask_to_record_end,
    _Segment,
)

if TYPE_CHECKING:
    from safe_url.text_span_model import SpanModel, _TokenDecision

_URL_MARKERS = frozenset("/<>")


def _wrapper_tail_end(
    parts: list[_Segment],
    start: int,
    state: _DelimiterScan,
    *,
    strict_close: bool,
) -> int:
    if state.ambiguous:
        return _mask_to_record_end(parts, start)
    probe = start
    while probe < len(parts):
        segment = parts[probe]
        if segment.kind is _spans.SegmentKind.GAP:
            if _has_record_break(segment.text):
                return _mask_to_record_end(parts, start)
            state, closed = _feed_delimiters(state, segment.text)
            if state.ambiguous:
                return _mask_to_record_end(parts, start)
            if closed is not None and not state.stack:
                return probe + 1
            probe += 1
            continue
        if segment.kind is _spans.SegmentKind.WHITESPACE_TOKEN:
            probe += 1
            continue
        token = segment.text
        state, closed = _feed_delimiters(state, token)
        if state.ambiguous and closed is None:
            return _mask_to_record_end(parts, start)
        if closed is not None and not state.stack:
            if strict_close and closed != len(token) - 1:
                return _mask_to_record_end(parts, start)
            return probe + 1
        probe += 1
    return _mask_to_record_end(parts, start)


def _chain_index(parts: list[_Segment], start: int, model: SpanModel) -> int | None:
    for probe in range(start, len(parts)):
        segment = parts[probe]
        if segment.kind is _spans.SegmentKind.GAP and _has_record_break(segment.text):
            return None
        if segment.kind is _spans.SegmentKind.CONTENT:
            assignment = model.assignment(segment.text)
            if assignment.kind is not AssignmentKind.NONE and not assignment.name:
                return probe
            return None
    return None


def _colon_value_span_end(parts: list[_Segment], start: int, sink: NameSink, model: SpanModel) -> int:
    index = start
    while index < len(parts):
        segment = parts[index]
        if segment.kind is _spans.SegmentKind.GAP:
            if _has_record_break(segment.text):
                return _mask_to_record_end(parts, start)
            index += 1
            continue
        if segment.kind is _spans.SegmentKind.WHITESPACE_TOKEN:
            index += 1
            continue
        token = segment.text
        if model.assignment(token).kind is AssignmentKind.OPEN:
            index += 1
            continue
        if _leading_delimiter(token) is not None:
            state, closed = _feed_delimiters(_DelimiterScan(), token)
            if state.ambiguous and closed is None:
                return _mask_to_record_end(parts, start)
            if closed is not None:
                return index + 1
            return _wrapper_tail_end(parts, index + 1, state, strict_close=False)
        return _mask_to_record_end(parts, start)
    return _mask_to_record_end(parts, start)


def _equals_value_span_end(parts: list[_Segment], start: int, sink: NameSink, model: SpanModel) -> int:
    """Equals mode: one value token with wrapper tail and assignment chain."""
    index = start
    while index < len(parts):
        segment = parts[index]
        if segment.kind is _spans.SegmentKind.CONTENT:
            token = segment.text
            assignment = model.assignment(token)
            if assignment.kind is not AssignmentKind.OPEN:
                end = index + 1
                state = _attached_state(token)
                if state.ambiguous:
                    return _mask_to_record_end(parts, end)
                if state.stack:
                    end = _wrapper_tail_end(parts, end, state, strict_close=True)
                    return end
                if model.consumes_value(token):
                    index = end
                    continue
                feed_state, closed_at = _feed_delimiters(_DelimiterScan(), token)
                if not feed_state.stack and closed_at is not None and closed_at < len(token) - 1:
                    return _mask_to_record_end(parts, end)
                chain = _chain_index(parts, end, model)
                if chain is None:
                    return end
                index = chain
                continue
        elif segment.kind is _spans.SegmentKind.GAP and _has_record_break(segment.text):
            return _mask_to_record_end(parts, start)
        index += 1
    return _mask_to_record_end(parts, start)


def _value_span_end(
    parts: list[_Segment], start: int, sink: NameSink, *, mode: Separator, model: SpanModel
) -> int:
    if mode is Separator.COLON:
        return _colon_value_span_end(parts, start, sink, model)
    return _equals_value_span_end(parts, start, sink, model)


def _split_assignment_span(
    parts: list[_Segment],
    index: int,
    token: str,
    *,
    assignment: _spans.AssignmentToken,
    decision: _TokenDecision,
    sink: NameSink,
    model: SpanModel,
) -> int | None:
    if assignment.kind is not AssignmentKind.NONE:
        return None
    probe = index + 1
    while probe < len(parts):
        segment = parts[probe]
        if segment.kind is not _spans.SegmentKind.CONTENT:
            if segment.kind is _spans.SegmentKind.GAP and _has_record_break(segment.text):
                return None
            probe += 1
            continue
        operator = model.assignment(segment.text)
        break
    else:
        return None
    if operator.kind is AssignmentKind.NONE or operator.name:
        return None
    if decision.is_url:
        if not decision.masked:
            return None
    elif not _opinion(assignment.name, sink=sink):
        return None
    if operator.kind is AssignmentKind.ATTACHED:
        return probe + 1
    return _value_span_end(parts, probe + 1, sink, mode=operator.separator or Separator.EQUALS, model=model)


def _wrapper_masked_span_end(
    parts: list[_Segment],
    index: int,
    token: str,
    sink: NameSink,
    *,
    assignment: _spans.AssignmentToken,
    model: SpanModel,
) -> int | None:
    state = _attached_state(token)
    if state.ambiguous:
        return _mask_to_record_end(parts, index + 1)
    if state.stack:
        return _wrapper_tail_end(parts, index + 1, state, strict_close=True)
    if (
        assignment.kind is _spans.AssignmentKind.ATTACHED
        and assignment.separator is Separator.COLON
        and assignment.name
        and _opinion(assignment.name, sink=sink)
    ):
        span_end = index + 1
        probe = index + 1
        while probe < len(parts):
            seg = parts[probe]
            if seg.kind is _spans.SegmentKind.CONTENT:
                break
            if seg.kind is _spans.SegmentKind.GAP and _has_record_break(seg.text):
                return span_end
            probe += 1
        if probe < len(parts):
            nxt = parts[probe]
            if (
                nxt.kind is _spans.SegmentKind.CONTENT
                and _leading_delimiter(nxt.text) is None
                and model.assignment(nxt.text).kind is not AssignmentKind.OPEN
            ):
                span_end = _colon_value_span_end(parts, probe, sink, model)
        return span_end
    return None


def _masked_span_end(
    parts: list[_Segment],
    index: int,
    token: str,
    kind: _spans.TokenKind,
    at_record_start: bool,
    *,
    assignment: _spans.AssignmentToken,
    model: SpanModel,
) -> int:
    span_end = _wrapper_masked_span_end(parts, index, token, model.sink, assignment=assignment, model=model)
    if span_end is not None:
        return span_end
    if kind is _spans.TokenKind.URL_REFERENCE:
        return index + 1
    if (
        at_record_start
        and assignment.separator is Separator.EQUALS
        and not any(mark in token for mark in _URL_MARKERS)
    ):
        return _mask_to_record_end(parts, index + 1)
    return index + 1
