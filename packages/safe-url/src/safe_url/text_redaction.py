"""The typed linear whitespace-token text redaction pass.

Masks tokens carrying credentials, preserving quiet bytes. Span-end computation
lives in ``safe_url.text_redaction_spans``.
"""

from __future__ import annotations

from safe_url import text_spans as _spans
from safe_url.redaction_outcome import redacted_marker
from safe_url.secret_name_opinion import NameSink
from safe_url.text_redaction_spans import (
    _is_url_token,
    _masked_span_end,
    _masked_token,
    _split_assignment_span,
    _wrapped_url_core,
)
from safe_url.text_spans import (
    _has_record_break,
    _Segment,
    _segments,
    parse_assignment_key,
)
from safe_url.text_tokens import _userinfo_span_ops

__all__ = ["TokenKind", "mask_text"]

_REDACTED = redacted_marker()
_URL_MARKERS = frozenset("/<>")

TokenKind: type[_spans.TokenKind] = _spans.TokenKind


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
