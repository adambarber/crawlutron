"""Typed segment model and span-end owner for the text redaction pass."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto

from safe_url import text_spans as _spans
from safe_url._url_syntax import RefusedReference, decode_states, parse_reference
from safe_url.projection import project_url
from safe_url.secret_name_opinion import NameSink
from safe_url.secret_name_opinion import is_secret_name as _opinion
from safe_url.secret_pairs import (
    _TEXT_TOKEN_POLICY,
    PairKind,
    first_secret_pair,
    pair_candidates,
    trailing_separator,
)
from safe_url.text_delimiters import (
    _DELIMITER_CHARS,
    _NON_STACK_SPECIAL_CHARS,
    _DelimiterScan,
    _feed_delimiters,
    _scan_completeness,
    _ScanCompleteness,
    _trim_invisible,
)
from safe_url.text_span_ends import _masked_span_end, _split_assignment_span, _value_span_end
from safe_url.text_spans import (
    Separator,
    _analyze_token,
    _leading_delimiter,
    _open_pair_name,
    _rewrite_quoted_path,
    _segments,
    _strip_sentence_punctuation,
)

__all__ = ["SpanModel"]


class _TokenAction(StrEnum):
    """What a masked text token does to the tokens that follow it."""

    QUIET = auto()
    MASK_ONLY = auto()
    MASK_AND_CONSUME_VALUE = auto()


class _MaskSuffix(StrEnum):
    """Punctuation that stays outside a masked token."""

    NONE = auto()
    SENTENCE_COLON = auto()
    SENTENCE_PERIOD = auto()


@dataclass(frozen=True, slots=True)
class _TokenDecision:
    """The one typed mask decision for one text token."""

    masked: bool
    action: _TokenAction
    separator: Separator | None
    suffix: _MaskSuffix
    is_url: bool
    core: str | None


def _is_url_token(token: str) -> bool:
    parsed = parse_reference(token, allow_bare=False)
    if not isinstance(parsed, RefusedReference):
        return True
    stripped = _strip_sentence_punctuation(token)
    if stripped and stripped != token:
        inner = parse_reference(stripped, allow_bare=False)
        if not isinstance(inner, RefusedReference):
            return True
    return token.startswith(("http://", "https://", "//", "/", "?", "#", "./", "../"))


_project_url = project_url


def _stripped_url_is_quiet(token: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> bool:
    stripped = _strip_sentence_punctuation(token)
    if not stripped or stripped == token:
        return False
    scan, _closed = _feed_delimiters(_DelimiterScan(), stripped)
    if _scan_completeness(scan) is not _ScanCompleteness.COMPLETE:
        return False
    if trailing_separator(stripped) is not None:
        return False
    inner = project_url(stripped, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return inner.is_quiet and not inner.is_unparseable


def _state_is_masked(state: str, *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> bool:
    projection = _project_url(state, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    return projection.masked or projection.is_unparseable


def _wrapped_url_core(token: str, syntax: _spans._TokenSyntax) -> str | None:
    core = _strip_sentence_punctuation(syntax.wrapped)
    if core and core != token and _is_url_token(core):
        return core
    return None


def _delimiter_stripped(state: str) -> str:
    return "".join(char for char in state if char not in _DELIMITER_CHARS)


def _unresolved_masks(state: str, sink: NameSink) -> bool:
    stripped = _delimiter_stripped(state)
    if not stripped:
        return True
    if first_secret_pair(stripped, sink=sink, policy=_TEXT_TOKEN_POLICY) is not None:
        return True
    if _is_url_token(stripped):
        return True
    if state.lstrip().startswith(("{", "[")):
        return False
    return bool(_NON_STACK_SPECIAL_CHARS.intersection(state))


def _state_pair_masks(state: str, sink: NameSink) -> bool:
    candidates = pair_candidates(state, policy=_TEXT_TOKEN_POLICY)
    if not candidates:
        return False
    if candidates[0].kind is PairKind.UNRESOLVED:
        return _unresolved_masks(state, sink)
    return first_secret_pair(state, sink=sink, policy=_TEXT_TOKEN_POLICY) is not None


def _pair_masks(states: list[str], sink: NameSink) -> bool:
    return any(_state_pair_masks(state, sink) for state in states)


def _sentence_suffix(token: str, syntax: _spans._TokenSyntax, is_url: bool) -> _MaskSuffix:
    wrapped = syntax.wrapped != token or syntax.normalized != token
    leading = _leading_delimiter(token) is not None and (
        token[0] not in "{[" or _is_url_token(_delimiter_stripped(token))
    )
    if token.endswith(":") and (is_url or wrapped or leading):
        return _MaskSuffix.SENTENCE_COLON
    if token.endswith(".") and (wrapped or leading):
        return _MaskSuffix.SENTENCE_PERIOD
    return _MaskSuffix.NONE


def _projection_source(token: str, direct_url: bool, core: str | None, syntax: _spans._TokenSyntax) -> str:
    source = core if core is not None and core is not token else token
    if (
        direct_url
        and source == token
        and syntax.wrapped != token
        and _trim_invisible(token) == syntax.wrapped
    ):
        return syntax.wrapped
    return source


def _url_projection_masks(
    token: str,
    core: str | None,
    projection,
    *,
    mask_path: bool,
    keep_fragment: bool,
    sink: NameSink,
) -> bool:
    if projection.text == token:
        return False
    if projection.is_quiet and not projection.is_unparseable:
        return False
    if core is not None and core is not token:
        return True
    if token.endswith(":") and not _state_is_masked(
        token[:-1], mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
    ):
        return False
    if not projection.is_quiet and _stripped_url_is_quiet(
        token, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
    ):
        return False
    return True


def _non_url_masks(states: list[str], *, mask_path: bool, keep_fragment: bool, sink: NameSink) -> bool:
    decoded_urls = [state for state in states[1:] if _is_url_token(state)]
    if decoded_urls and any(
        _state_is_masked(state, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
        for state in decoded_urls
    ):
        return True
    return _pair_masks(states, sink)


def _typed_open_separator(assignment: _spans.AssignmentToken, projection, sink: NameSink) -> Separator | None:
    name = _open_pair_name(assignment)
    if name is not None and _opinion(name, sink=sink):
        return assignment.separator
    if projection is not None and projection.open_pair is not None:
        return projection.open_pair
    return None


def _masked_decision(
    token: str,
    syntax: _spans._TokenSyntax,
    projection,
    is_url: bool,
    core: str | None,
    sink: NameSink,
) -> _TokenDecision:
    open_separator = _typed_open_separator(syntax.assignment, projection, sink)
    if open_separator is not None:
        return _TokenDecision(
            True, _TokenAction.MASK_AND_CONSUME_VALUE, open_separator, _MaskSuffix.NONE, is_url, core
        )
    suffix = _sentence_suffix(token, syntax, is_url)
    return _TokenDecision(True, _TokenAction.MASK_ONLY, None, suffix, is_url, core)


def _decide_token(
    token: str,
    mask_path: bool = False,
    keep_fragment: bool = False,
    sink: NameSink = NameSink.LOG,
    *,
    syntax: _spans._TokenSyntax | None = None,
) -> _TokenDecision:
    """Decide mask, action, separator and suffix for one text token."""
    syntax = _analyze_token(token) if syntax is None else syntax
    direct_url = _is_url_token(token)
    core = token if direct_url else _wrapped_url_core(token, syntax)
    is_url = direct_url or core is not None
    states, converged = decode_states(token)
    projection = None
    if not converged:
        masked = True
    elif is_url:
        source = _projection_source(token, direct_url, core, syntax)
        projection = _project_url(source, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
        masked = _url_projection_masks(
            token, core, projection, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink
        ) or _pair_masks(states, sink)
    else:
        masked = _non_url_masks(states, mask_path=mask_path, keep_fragment=keep_fragment, sink=sink)
    if not masked:
        return _TokenDecision(False, _TokenAction.QUIET, None, _MaskSuffix.NONE, is_url, core)
    return _masked_decision(token, syntax, projection, is_url, core, sink)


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
        self._decisions: dict[str, _TokenDecision] = {}
        for segment in self.parts:
            if segment.kind is _spans.SegmentKind.CONTENT:
                self._syntax.setdefault(segment.text, _analyze_token(segment.text))

    is_url_token = staticmethod(_is_url_token)
    rewrite_quoted_path = staticmethod(_rewrite_quoted_path)

    def syntax(self, token: str) -> _spans._TokenSyntax:
        if token not in self._syntax:
            self._syntax[token] = _analyze_token(token)
        return self._syntax[token]

    def assignment(self, token: str) -> _spans.AssignmentToken:
        return self.syntax(token).assignment

    def decision(self, token: str) -> _TokenDecision:
        if token not in self._decisions:
            self._decisions[token] = _decide_token(
                token,
                mask_path=self.mask_path,
                keep_fragment=self.keep_fragment,
                sink=self.sink,
                syntax=self.syntax(token),
            )
        return self._decisions[token]

    def consumes_value(self, token: str) -> bool:
        return self.decision(token).action is _TokenAction.MASK_AND_CONSUME_VALUE

    def value_span_end(self, start: int, *, mode: Separator) -> int:
        return _value_span_end(self.parts, start, self.sink, mode=mode, model=self)

    def split_assignment_span(
        self, index: int, token: str, assignment: _spans.AssignmentToken, decision: _TokenDecision
    ) -> int | None:
        return _split_assignment_span(
            self.parts,
            index,
            token,
            assignment=assignment,
            decision=decision,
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
    ) -> int:
        return _masked_span_end(
            self.parts,
            index,
            token,
            kind,
            at_record_start,
            assignment=assignment,
            model=self,
        )
