"""Typed token/quote/delimiter/assignment model for text redaction."""

from __future__ import annotations

from enum import StrEnum

from safe_url import text_delimiters as _delims
from safe_url.text_delimiters import (
    _BY_CLOSER,
    _BY_OPENER,
    _CONTAINER_KINDS,
    _DelimiterState,
    _feed_delimiters,
)
from safe_url.text_spans import SegmentKind

_ASCII_WS = frozenset(" \t\n\r\f")
_CONTAINER_OPENERS = frozenset(d.opener for d in _delims.DELIMITERS if d.kind in _CONTAINER_KINDS)


class SpanKind(StrEnum):
    GAP = SegmentKind.GAP
    WHITESPACE_TOKEN = SegmentKind.WHITESPACE_TOKEN
    CONTENT = SegmentKind.CONTENT


class SpanModel:
    """One linear scan of text into typed Span records."""

    def __init__(self, text: str):
        self._text = text
        self._spans: list[tuple[SpanKind, str, int, int]] = []
        self._scan()

    @property
    def spans(self) -> list[tuple[SpanKind, str, int, int]]:
        return self._spans

    def _scan(self) -> None:
        text = self._text
        length = len(text)
        index = 0
        while index < length:
            char = text[index]
            if char in _ASCII_WS:
                end = index
                while end < length and text[end] in _ASCII_WS:
                    end += 1
                self._spans.append((SpanKind.GAP, text[index:end], index, end))
                index = end
                continue
            opener = _BY_OPENER.get(char)
            if opener is not None and opener.kind in _CONTAINER_KINDS:
                end = self._scan_wrapper(index, opener)
                self._spans.append((SpanKind.CONTENT, text[index:end], index, end))
                index = end
                continue
            end = index
            while end < length and text[end] not in _ASCII_WS and text[end] not in _CONTAINER_OPENERS:
                end += 1
            self._spans.append((SpanKind.CONTENT, text[index:end], index, end))
            index = end

    def _scan_wrapper(self, index: int, opener) -> int:
        text = self._text
        length = len(text)
        state = _DelimiterState((opener,))
        index += 1
        while index < length:
            char = text[index]
            if char in _ASCII_WS:
                index += 1
                continue
            closer = _BY_CLOSER.get(char)
            if closer is not None and closer.kind is opener.kind and char == opener.closer:
                return index + 1
            state, _closed = _feed_delimiters(state, char)
            if state.ambiguous:
                return self._mask_to_record_end(index)
            index += 1
        return self._mask_to_record_end(index)

    def _mask_to_record_end(self, index: int) -> int:
        text = self._text
        length = len(text)
        while index < length:
            char = text[index]
            if char in _ASCII_WS:
                return index
            index += 1
        return length
