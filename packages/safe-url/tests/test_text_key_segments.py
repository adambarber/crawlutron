"""Delimiter-aware quoted-key segmenter rows: gaps, closers, record breaks and ambiguity."""

from __future__ import annotations

import pytest

from safe_url import text_delimiters as _delims
from safe_url import text_key_segments, text_keys
from safe_url.text_spans import SegmentKind

_preserved_rows = (
    "",
    "   ",
    "plain",
    "token=SECRET",
    "<angle value>",
    'prefix "token x":"SECRET"',
    '"token\nkey":"SECRET"',
    '"token\rkey":"SECRET"',
    '"token\txkey":"SECRET"',
    '"token\u00a0x":"SECRET"',
    '"token x" ="SECRET"',
    '"token\u2003x":"SECRET"',
    '"token\u3000x":"SECRET"',
    '"unmatched]secret next',
    '"unmatched secret next',
    '"a\u200bb c":"SECRET"',
    '"a b"',
    '"token":"SECRET"',
    '{"api key":"SECRET"}',
    '{"token":"SECRET", "page": 2}',
    "{] x",
    "\u00abtoken x]\u00bb",
    '"token \u200b x":"SECRET"',
)


@pytest.mark.parametrize("text", _preserved_rows)
def test_every_row_preserves_written_text_when_segmented(text: str) -> None:
    """Segmentation never drops or reorders bytes on gap, break, wrapper or ambiguous rows."""
    segments = text_key_segments._segments(text)
    assert "".join(segment.text for segment in segments) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ('"token x":"SECRET"', ['"token x":', '"SECRET"']),
        ('"token x":', ['"token x":']),
        ('"token\txkey":"SECRET"', ['"token\txkey":', '"SECRET"']),
        ('"a b":"SECRET"', ['"a b":', '"SECRET"']),
    ),
)
def test_quoted_key_gap_rows_merge_through_the_separator_run(text: str, expected: list[str]) -> None:
    """Gaps inside an open quote stay in the key span through a trailing ``=`` or ``:``."""
    segments = text_key_segments._segments(text)
    assert [segment.text for segment in segments] == expected
    assert all(segment.kind is SegmentKind.CONTENT for segment in segments)


def test_text_keys_reexports_the_segmenter() -> None:
    """The compatibility module still exposes the one segmenter implementation."""
    assert text_keys._segments is text_key_segments._segments


def test_find_quote_close_index_without_quote_returns_none() -> None:
    """A stack with no quote yields None instead of guessing a closer."""
    assert text_key_segments._find_quote_close_index(_delims._DelimiterState(), "text", frozenset()) is None


def test_plain_segment_kinds_round_trip_on_unquoted_text() -> None:
    """An unquoted row delegates byte-for-byte to the plain whitespace splitter."""
    segments = text_key_segments._segments("token=SECRET next")
    assert [segment.text for segment in segments] == ["token=SECRET", " ", "next"]
    assert [segment.kind for segment in segments] == [
        SegmentKind.CONTENT,
        SegmentKind.GAP,
        SegmentKind.CONTENT,
    ]
