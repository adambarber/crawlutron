"""Focus tokenization parity tests."""

from __future__ import annotations

from crawlutron.focus import _tokens


def test_zwj_zwnj_are_token_chars_matching_old_regex_parity():
    """Regression #2408 P3: ZWJ/ZWNJ stayed inside tokens under old regex [^\\W_]+ (regex pkg)."""
    assert _tokens("foo\u200dbar") == ["foo\u200dbar"]
    assert _tokens("foo\u200cbar") == ["foo\u200cbar"]
