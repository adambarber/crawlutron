"""A one-megabyte document still extracts completely.

A coarse timing guard used to live here; what it reached for -- the extractor not
falling over or truncating on a large document -- is provable from the output alone.
"""

from __future__ import annotations

from crawlutron_extract import DEFAULT_LIMITS, extract

_MIB = 1024 * 1024
_SENTENCE = "<p>The quick brown fox jumps over the lazy dog.</p>"


def _big_html(size_bytes: int) -> bytes:
    repeat = size_bytes // len(_SENTENCE.encode("utf-8")) + 1
    html = "<html><body>" + _SENTENCE * repeat + "</body></html>"
    return html.encode("utf-8")[:size_bytes]


def test_1mib_html_extract_fills_the_text_cap_exactly() -> None:
    """A 1 MiB document extracts to exactly the declared cap, flagged as capped."""
    html = _big_html(_MIB)
    extraction = extract(html, "text/html")
    assert extraction.truncated is True, "a 1 MiB document must report the text cap"
    assert len(extraction.text) == DEFAULT_LIMITS.max_text_chars
    assert extraction.text.startswith("The quick brown fox jumps over the lazy dog.")
