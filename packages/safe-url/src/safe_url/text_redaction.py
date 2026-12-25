"""The typed linear whitespace-token text redaction pass.

Masks tokens carrying credentials, preserving quiet bytes. The segment model and
span-end computation live in the one ``SpanModel`` owner.
"""

from __future__ import annotations

from safe_url import text_spans as _spans
from safe_url.redaction_outcome import redacted_marker
from safe_url.secret_name_opinion import NameSink
from safe_url.text_span_model import SpanModel, _MaskSuffix, _TokenAction
from safe_url.text_spans import (
    Separator,
    TokenKind,
    _has_record_break,
    _userinfo_span_ops,
)

__all__ = ["mask_text"]

_REDACTED = redacted_marker()
_SUFFIX_TEXT = {_MaskSuffix.SENTENCE_COLON: ":", _MaskSuffix.SENTENCE_PERIOD: "."}


def _mask_step(
    model: SpanModel,
    out: list[str],
    index: int,
    at_record_start: bool,
) -> tuple[int, bool]:
    segment = model.parts[index]
    if segment.kind is _spans.SegmentKind.GAP:
        out.append(segment.text)
        return index + 1, at_record_start or _has_record_break(segment.text)
    if segment.kind is _spans.SegmentKind.WHITESPACE_TOKEN:
        out.append(segment.text)
        return index + 1, False
    token = segment.text
    decision = model.decision(token)
    assignment = model.assignment(token)
    if not decision.is_url:
        rewritten = model.rewrite_quoted_path(token, sink=model.sink)
        if rewritten is not None:
            out.append(rewritten)
            return index + 1, False
    split_end = model.split_assignment_span(index, token, assignment=assignment, decision=decision)
    if split_end is not None:
        out.append(_REDACTED)
        return split_end, False
    if decision.masked:
        suffix = _SUFFIX_TEXT.get(decision.suffix, "")
        out.append(_REDACTED + suffix)
        if decision.action is _TokenAction.MASK_AND_CONSUME_VALUE:
            return (
                model.value_span_end(index + 1, mode=decision.separator or Separator.EQUALS),
                False,
            )
        if decision.suffix is not _MaskSuffix.NONE:
            return index + 1, False
        kind = TokenKind.URL_REFERENCE if decision.is_url else TokenKind.PLAIN
        return (
            model.masked_span_end(index, token, kind, at_record_start, assignment=assignment),
            False,
        )
    out.append(token)
    return index + 1, False


def _mask_record(
    text: str,
    *,
    mask_path: bool,
    keep_fragment: bool,
    sink: NameSink,
) -> str:
    model = SpanModel(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    out: list[str] = []
    index = 0
    at_record_start = True
    while index < len(model.parts):
        index, at_record_start = _mask_step(model, out, index, at_record_start)
    return "".join(out)


def _mask_gap_before_span(
    gap: str,
    *,
    mask_path: bool,
    keep_fragment: bool,
    sink: NameSink,
) -> str:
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
        head = _mask_record(gap[:token_start], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
        return head + last
    return _mask_record(gap, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)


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
        return _mask_record(text, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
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
    pieces.append(_mask_record(text[cursor:], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink))
    return "".join(pieces)


mask_text = _mask_text
