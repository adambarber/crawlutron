"""Typed segment model and span-end owner for the text redaction pass."""

from __future__ import annotations

from safe_url import text_spans as _spans
from safe_url._url_syntax import RefusedReference, decode_states, parse_reference
from safe_url.projection import project_url
from safe_url.redaction_outcome import redacted_marker
from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.secret_pairs import (
    _TEXT_TOKEN_POLICY,
    has_secret_pair,
    trailing_separator,
)
from safe_url.text_delimiters import (
    _DelimiterScan,
    _feed_delimiters,
)
from safe_url.text_spans import (
    AssignmentKind,
    Separator,
    _analyze_token,
    _attached_state,
    _colon_pair_name,
    _has_record_break,
    _leading_delimiter,
    _mask_to_record_end,
    _open_pair_name,
    _rewrite_quoted_path,
    _Segment,
    _segments,
    _strip_sentence_punctuation,
)

__all__ = ["SpanModel"]

_REDACTED = redacted_marker()
_URL_MARKERS = frozenset("/<>")


def _is_url_token(token: str) -> bool:
    parsed = parse_reference(token, allow_bare=False)
    if not isinstance(parsed, RefusedReference):
        return True
    stripped = _strip_sentence_punctuation(token)
    if stripped and stripped != token:
        inner = parse_reference(stripped, allow_bare=False)
        if not isinstance(inner, RefusedReference):
            return True
    if token.startswith(("http://", "https://", "//", "/", "?", "#", "./", "../")):
        return True
    return False


_project_url = project_url


def _stripped_url_is_quiet(token: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> bool:
    stripped = _strip_sentence_punctuation(token)
    if not stripped or stripped == token:
        return False
    scan, _closed = _feed_delimiters(_DelimiterScan(), stripped)
    if scan.ambiguous or scan.stack or scan.pending_quote is not None:
        return False
    inner = project_url(stripped, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return inner.is_quiet and not inner.is_unparseable


def _state_is_masked(state: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> bool:
    projection = _project_url(state, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return projection.masked or projection.is_unparseable


def _masked_token(
    token: str,
    *,
    is_url: bool,
    core: str | None,
    mask_path: bool,
    keep_fragment: bool,
    sink: NameSink,
    prepared: str | None = None,
) -> bool:
    states, converged = decode_states(token)
    if not converged:
        return True
    if is_url:
        projection = _project_url(core or token, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
        if not (projection.is_quiet and not projection.is_unparseable):
            if projection.text == token:
                return False
            if core is not None and core is not token:
                if projection.masked and not projection.is_unparseable:
                    return True
                if not any(mark in token for mark in "=@%"):
                    return False
            if projection.is_quiet is False and _stripped_url_is_quiet(
                token, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
            ):
                return False
            return True
    else:
        decoded_urls = [state for state in states[1:] if _is_url_token(state)]
        if decoded_urls:
            if any(
                _state_is_masked(s, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
                for s in decoded_urls
            ):
                return True
            if not any(mark in token for mark in "=:@"):
                return False
    for state_index, state in enumerate(states):
        scan_state = prepared if state_index == 0 and prepared is not None else state
        if has_secret_pair(
            scan_state,
            sink=sink,
            policy=_TEXT_TOKEN_POLICY,
            skip_nested=state_index == 0 and len(states) > 1,
        ):
            return True
    return False


def _open_pair_separator(token: str, assignment: _spans.AssignmentToken, wrapped: str) -> Separator | None:
    """The separator spelling that opened this token's open pair, or None."""
    if assignment.kind is AssignmentKind.OPEN and assignment.name:
        return assignment.separator
    return trailing_separator(wrapped)


def _ends_open_pair(
    token: str,
    sink: NameSink,
    *,
    assignment: _spans.AssignmentToken,
    is_url: bool,
    core: str | None,
    wrapped: str,
) -> bool:
    name = _open_pair_name(assignment)
    if name is not None:
        return _opinion(name, sink=sink)
    if assignment.kind is AssignmentKind.OPEN or not is_url:
        return False
    trailing = trailing_separator(wrapped)
    if trailing is None:
        return False
    if trailing is Separator.COLON and _colon_pair_name(wrapped, sink) is None:
        return False
    projection = _project_url(core or token, mask_path=False, keep_fragment=True, sink=sink)
    return projection.masked or projection.is_unparseable


def _wrapper_tail_end(
    parts: list[_Segment],
    start: int,
    state: _DelimiterScan,
    *,
    strict_close: bool,
) -> int:
    """Index after the token matching an open delimiter state, else fail closed."""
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
    """The index of a continuation assignment token on the same record, or None."""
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
    """Colon/header mode: wrappers stop at their close, plain text fails closed."""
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
                direct = _is_url_token(token)
                core = token if direct else model.wrapped_url_core(token)
                if _ends_open_pair(
                    token,
                    sink,
                    assignment=assignment,
                    is_url=direct or core is not None,
                    core=core,
                    wrapped=model.syntax(token).wrapped,
                ):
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
    """Index after one secret pair's value span for the opening separator mode."""
    if mode is Separator.COLON:
        return _colon_value_span_end(parts, start, sink, model)
    return _equals_value_span_end(parts, start, sink, model)


def _split_assignment_span(
    parts: list[_Segment],
    index: int,
    token: str,
    *,
    assignment: _spans.AssignmentToken,
    is_url: bool,
    core: str | None,
    mask_path: bool,
    keep_fragment: bool,
    sink: NameSink,
    model: SpanModel,
) -> int | None:
    """End index for a ``name [gap] = value`` split pair, or None to scan normally."""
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
    if is_url:
        if not _masked_token(
            token,
            is_url=True,
            core=core,
            mask_path=mask_path,
            keep_fragment=keep_fragment,
            sink=sink,
            prepared=model.syntax(token).pair_text,
        ):
            return None
    elif not _opinion(assignment.name, sink=sink):
        return None
    if operator.kind is AssignmentKind.ATTACHED:
        return probe + 1
    return _value_span_end(parts, probe + 1, sink, mode=operator.separator or Separator.EQUALS, model=model)


def _open_span_end(
    parts: list[_Segment],
    index: int,
    token: str,
    sink: NameSink,
    *,
    assignment: _spans.AssignmentToken,
    is_url: bool,
    core: str | None,
    model: SpanModel,
) -> int | None:
    """End index for a masked token's open pair or attached wrapper tail, or None."""
    wrapped = model.syntax(token).wrapped
    if _ends_open_pair(token, sink, assignment=assignment, is_url=is_url, core=core, wrapped=wrapped):
        mode = _open_pair_separator(token, assignment, wrapped) or Separator.EQUALS
        return _value_span_end(parts, index + 1, sink, mode=mode, model=model)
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
    is_url: bool,
    core: str | None,
    model: SpanModel,
) -> int:
    """End index for a masked token plus any fail-closed value span it opens."""
    span_end = _open_span_end(
        parts, index, token, model.sink, assignment=assignment, is_url=is_url, core=core, model=model
    )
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


class SpanModel:
    """One text's typed segments plus the single owner of masked span ends."""

    def __init__(
        self, text: str, mask_path: bool = False, keep_fragment: bool = False, sink: NameSink = NameSink.LOG
    ):
        self.text = text
        self.parts = _segments(text)
        self.mask_path = mask_path
        self.keep_fragment = keep_fragment
        self.sink = sink
        self._syntax: dict[str, _spans._TokenSyntax] = {}
        for segment in self.parts:
            if segment.kind is _spans.SegmentKind.CONTENT:
                self._syntax.setdefault(segment.text, _analyze_token(segment.text))

    is_url_token = staticmethod(_is_url_token)
    rewrite_quoted_path = staticmethod(_rewrite_quoted_path)

    def wrapped_url_core(self, token: str) -> str | None:
        core = _strip_sentence_punctuation(self.syntax(token).wrapped)
        if core and core != token and _is_url_token(core):
            return core
        return None

    def syntax(self, token: str) -> _spans._TokenSyntax:
        if token not in self._syntax:
            self._syntax[token] = _analyze_token(token)
        return self._syntax[token]

    def assignment(self, token: str) -> _spans.AssignmentToken:
        return self.syntax(token).assignment

    def masked_token(self, token: str, is_url: bool, core: str | None) -> bool:
        return _masked_token(
            token,
            is_url=is_url,
            core=core,
            mask_path=self.mask_path,
            keep_fragment=self.keep_fragment,
            sink=self.sink,
            prepared=self.syntax(token).pair_text,
        )

    def split_assignment_span(
        self, index: int, token: str, assignment: _spans.AssignmentToken, is_url: bool, core: str | None
    ) -> int | None:
        return _split_assignment_span(
            self.parts,
            index,
            token,
            assignment=assignment,
            is_url=is_url,
            core=core,
            mask_path=self.mask_path,
            keep_fragment=self.keep_fragment,
            sink=self.sink,
            model=self,
        )

    def masked_span_end(
        self,
        index: int,
        token: str,
        kind: _spans.TokenKind,
        at_record_start: bool,
        assignment: _spans.AssignmentToken,
        is_url: bool,
        core: str | None,
    ) -> int:
        return _masked_span_end(
            self.parts,
            index,
            token,
            kind,
            at_record_start,
            assignment=assignment,
            is_url=is_url,
            core=core,
            model=self,
        )
