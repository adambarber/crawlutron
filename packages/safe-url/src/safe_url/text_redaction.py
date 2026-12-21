"""The typed linear whitespace-token text redaction pass."""

from __future__ import annotations

from safe_url import text_spans as _spans
from safe_url._url_syntax import RefusedReference, decode_states, parse_reference
from safe_url.projection import project_url
from safe_url.redaction_outcome import redacted_marker
from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.text_delimiters import (
    _attached_state,
    _DelimiterState,
    _feed_delimiters,
    _leading_delimiter,
    _strip_outer_wrappers,
    _strip_sentence_punctuation,
    _trailing_separator,
)
from safe_url.text_keys import _segments
from safe_url.text_spans import (
    AssignmentKind,
    Separator,
    _assignment_kind,
    _has_record_break,
    _mask_to_record_end,
    _Segment,
    parse_assignment_key,
)
from safe_url.text_tokens import _pair_secret, _userinfo_span_ops

__all__ = ["TokenKind", "mask_text"]

_REDACTED = redacted_marker()
_URL_MARKERS = frozenset("/<>")

TokenKind = _spans.TokenKind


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


def _project_url(token: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink):
    return project_url(token, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)


def _stripped_url_is_quiet(token: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> bool:
    stripped = _strip_sentence_punctuation(token)
    if not stripped or stripped == token:
        return False
    inner = _project_url(stripped, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return inner.is_quiet and not inner.is_unparseable


def _wrapped_url_core(token: str) -> str | None:
    core = _strip_sentence_punctuation(_strip_outer_wrappers(token))
    if core and core != token and _is_url_token(core):
        return core
    return None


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
) -> bool:
    states, converged = decode_states(token)
    if not converged:
        return True
    if is_url:
        projection = _project_url(core or token, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
        if projection.is_quiet and not projection.is_unparseable:
            return False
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
    decoded_urls = [state for state in states[1:] if _is_url_token(state)]
    if decoded_urls:
        if any(
            _state_is_masked(s, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
            for s in decoded_urls
        ):
            return True
        if not any(mark in token for mark in "=:@"):
            return False
    for state in states:
        if _pair_secret(state, sink):
            return True
    return False


def _open_pair_name(assignment: _spans.AssignmentToken) -> str | None:
    """The stripped key name of an open trailing assignment pair, or None."""
    if assignment.kind is AssignmentKind.OPEN and assignment.name:
        return assignment.name
    return None


def _open_pair_separator(token: str, assignment: _spans.AssignmentToken) -> Separator | None:
    """The separator spelling that opened this token's open pair, or None."""
    if assignment.kind is AssignmentKind.OPEN and assignment.name:
        return assignment.separator
    return _trailing_separator(_strip_outer_wrappers(token))


def _ends_open_pair(
    token: str,
    sink: NameSink,
    *,
    assignment: _spans.AssignmentToken,
    is_url: bool,
    core: str | None,
) -> bool:
    name = _open_pair_name(assignment)
    if name is not None:
        return _opinion(name, sink=sink)
    if assignment.kind is AssignmentKind.OPEN or not is_url:
        return False
    trailing = _trailing_separator(_strip_outer_wrappers(token))
    if trailing is None:
        return False
    if trailing is Separator.COLON:
        # Colon pair: only opens when the name before the colon is a secret name.
        trimmed = _strip_outer_wrappers(token)
        colon_idx = trimmed.rfind(":")
        if colon_idx < 0:
            return False
        before_colon = trimmed[:colon_idx]
        # Find the last alphanumeric word before the colon (e.g. 'token' in 'https://e.test/p?token:')
        i = len(before_colon)
        while i > 0 and before_colon[i - 1].isalnum():
            i -= 1
        name_candidate = before_colon[i:]
        if not name_candidate or not _opinion(name_candidate, sink=sink):
            return False
    projection = _project_url(core or token, mask_path=False, keep_fragment=True, sink=sink)
    return projection.masked or projection.is_unparseable


def _attached_wrapper(token: str) -> _DelimiterState:
    """The carried delimiter state left unclosed by an attached token."""
    return _attached_state(token)


def _wrapper_tail_end(
    parts: list[_Segment],
    start: int,
    state: _DelimiterState,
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


def _chain_index(parts: list[_Segment], start: int) -> int | None:
    """The index of a continuation assignment token on the same record, or None."""
    for probe in range(start, len(parts)):
        segment = parts[probe]
        if segment.kind is _spans.SegmentKind.GAP and _has_record_break(segment.text):
            return None
        if segment.kind is _spans.SegmentKind.CONTENT:
            assignment = parse_assignment_key(segment.text)
            if assignment.kind is not AssignmentKind.NONE and not assignment.name:
                return probe
            return None
    return None


def _colon_value_span_end(parts: list[_Segment], start: int, sink: NameSink) -> int:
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
        if _assignment_kind(token) is AssignmentKind.OPEN:
            index += 1
            continue
        if _leading_delimiter(token) is not None:
            state, closed = _feed_delimiters(_DelimiterState(), token)
            if state.ambiguous and closed is None:
                return _mask_to_record_end(parts, start)
            if closed is not None:
                return index + 1
            return _wrapper_tail_end(parts, index + 1, state, strict_close=False)
        return _mask_to_record_end(parts, start)
    return _mask_to_record_end(parts, start)


def _equals_value_span_end(parts: list[_Segment], start: int, sink: NameSink) -> int:
    """Equals mode: one value token with wrapper tail and assignment chain."""
    index = start
    while index < len(parts):
        segment = parts[index]
        if segment.kind is _spans.SegmentKind.CONTENT:
            token = segment.text
            assignment = parse_assignment_key(token)
            if assignment.kind is not AssignmentKind.OPEN:
                end = index + 1
                state = _attached_wrapper(token)
                if state.ambiguous:
                    return _mask_to_record_end(parts, end)
                if state.stack:
                    end = _wrapper_tail_end(parts, end, state, strict_close=True)
                    return end
                else:
                    direct = _is_url_token(token)
                    core = token if direct else _wrapped_url_core(token)
                    if _ends_open_pair(
                        token,
                        sink,
                        assignment=assignment,
                        is_url=direct or core is not None,
                        core=core,
                    ):
                        index = end
                        continue
                    feed_state, closed_at = _feed_delimiters(_DelimiterState(), token)
                    if not feed_state.stack and closed_at is not None and closed_at < len(token) - 1:
                        return _mask_to_record_end(parts, end)
                    chain = _chain_index(parts, end)
                    if chain is None:
                        return end
                    index = chain
                    continue
        elif segment.kind is _spans.SegmentKind.GAP and _has_record_break(segment.text):
            return _mask_to_record_end(parts, start)
        index += 1
    return _mask_to_record_end(parts, start)


def _value_span_end(parts: list[_Segment], start: int, sink: NameSink, *, mode: Separator) -> int:
    """Index after one secret pair's value span for the opening separator mode."""
    if mode is Separator.COLON:
        return _colon_value_span_end(parts, start, sink)
    return _equals_value_span_end(parts, start, sink)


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
) -> int | None:
    """End index for a ``name [gap] = value`` split pair, or None to scan normally."""
    if assignment.kind is not AssignmentKind.NONE:
        return None
    if is_url:
        if not _masked_token(
            token, is_url=True, core=core, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
        ):
            return None
    elif not _opinion(assignment.name, sink=sink):
        return None
    probe = index + 1
    while probe < len(parts):
        segment = parts[probe]
        if segment.kind is not _spans.SegmentKind.CONTENT:
            if segment.kind is _spans.SegmentKind.GAP and _has_record_break(segment.text):
                return None
            probe += 1
            continue
        operator = parse_assignment_key(segment.text)
        if operator.kind is AssignmentKind.NONE or operator.name:
            return None
        if operator.kind is AssignmentKind.ATTACHED:
            return probe + 1
        return _value_span_end(parts, probe + 1, sink, mode=operator.separator or Separator.EQUALS)
    return None


def _open_span_end(
    parts: list[_Segment],
    index: int,
    token: str,
    sink: NameSink,
    *,
    assignment: _spans.AssignmentToken,
    is_url: bool,
    core: str | None,
) -> int | None:
    """End index for a masked token's open pair or attached wrapper tail, or None."""
    if _ends_open_pair(token, sink, assignment=assignment, is_url=is_url, core=core):
        mode = _open_pair_separator(token, assignment) or Separator.EQUALS
        return _value_span_end(parts, index + 1, sink, mode=mode)
    state = _attached_wrapper(token)
    if state.ambiguous:
        return _mask_to_record_end(parts, index + 1)
    if state.stack:
        return _wrapper_tail_end(parts, index + 1, state, strict_close=True)
    # An attached colon pair with a secret name masks the token itself. If a
    # plain (non-delimited) value follows on the same record, fail closed and
    # consume it too, so ``Authorization:Bearer SECRET`` masks the whole value
    # instead of leaking the tail. A following container/wrapper segment is
    # masked on its own loop iteration, so its separating gap is preserved.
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
                and _assignment_kind(nxt.text) is not AssignmentKind.OPEN
            ):
                span_end = _colon_value_span_end(parts, probe, sink)
        return span_end
    return None


def _masked_span_end(
    parts: list[_Segment],
    index: int,
    token: str,
    kind: _spans.TokenKind,
    at_record_start: bool,
    sink: NameSink,
    *,
    assignment: _spans.AssignmentToken,
    is_url: bool,
    core: str | None,
) -> int:
    """End index for a masked token plus any fail-closed value span it opens."""
    span_end = _open_span_end(parts, index, token, sink, assignment=assignment, is_url=is_url, core=core)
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


def _mask_step(
    parts: list[_Segment],
    out: list[str],
    index: int,
    at_record_start: bool,
    mask_path: bool,
    keep_fragment: bool,
    sink: NameSink,
) -> tuple[int, bool]:
    segment = parts[index]
    if segment.kind is _spans.SegmentKind.GAP:
        out.append(segment.text)
        return index + 1, at_record_start or _has_record_break(segment.text)
    if segment.kind is _spans.SegmentKind.WHITESPACE_TOKEN:
        out.append(segment.text)
        return index + 1, False
    token = segment.text
    assignment = parse_assignment_key(token)
    direct_url = _is_url_token(token)
    core = token if direct_url else _wrapped_url_core(token)
    is_url = direct_url or core is not None
    split_end = _split_assignment_span(
        parts,
        index,
        token,
        assignment=assignment,
        is_url=is_url,
        core=core,
        mask_path=mask_path,
        keep_fragment=keep_fragment,
        sink=sink,
    )
    if split_end is not None:
        out.append(_REDACTED)
        return split_end, False
    if _masked_token(
        token, is_url=is_url, core=core, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
    ):
        out.append(_REDACTED)
        kind = _spans.TokenKind.URL_REFERENCE if is_url else _spans.TokenKind.PLAIN
        return (
            _masked_span_end(
                parts,
                index,
                token,
                kind,
                at_record_start,
                sink,
                assignment=assignment,
                is_url=is_url,
                core=core,
            ),
            False,
        )
    out.append(token)
    return index + 1, False


def _mask_record(parts: list[_Segment], *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> str:
    out: list[str] = []
    index = 0
    at_record_start = True
    while index < len(parts):
        index, at_record_start = _mask_step(
            parts, out, index, at_record_start, mask_path, keep_fragment, sink
        )
    return "".join(out)


def _mask_gap_before_span(gap: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> str:
    """Mask the gap while keeping a trailing bare scheme/network prefix intact."""
    token_start = len(gap)
    while token_start > 0 and not gap[token_start - 1].isspace():
        token_start -= 1
    last = gap[token_start:]
    scheme_end = last.find(":")
    pure_scheme = (
        scheme_end > 0 and last[scheme_end : scheme_end + 3] == "://" and scheme_end + 3 == len(last)
    )
    if last == "//" or pure_scheme:
        head = _mask_record(
            _segments(gap[:token_start]), mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
        )
        return head + last
    return _mask_record(_segments(gap), mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)


def _mask_text(
    text: str,
    *,
    sink: NameSink = NameSink.LOG,
    mask_path: bool = False,
    keep_fragment: bool = False,
) -> str:
    """Mask every whitespace token carrying a credential, preserving quiet bytes."""
    ops = _userinfo_span_ops(text)
    if not ops:
        return _mask_record(_segments(text), mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    pieces: list[str] = []
    cursor = 0
    for start, at in ops:
        pieces.append(
            _mask_gap_before_span(
                text[cursor:start], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
            )
        )
        pieces.append(_REDACTED + "@")
        cursor = at + 1
    pieces.append(
        _mask_record(_segments(text[cursor:]), mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    )
    return "".join(pieces)


mask_text = _mask_text
