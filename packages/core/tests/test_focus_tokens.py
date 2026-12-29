"""Focus tokenization parity tests."""

from __future__ import annotations

from crawlutron.focus import _tokens


def test_zwj_is_not_a_token_char_matches_old_regex_parity():
    """Regression #2408 P3: ZWJ/ZWNJ were not matched by old [^\\W_]+ regex."""
    assert _tokens("foo\u200dbar") == ["foo", "bar"]
    assert _tokens("foo\u200cbar") == ["foo", "bar"]
