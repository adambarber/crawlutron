"""A one-megabyte document extracts in one pass, and completely.

The size claim is a work bound -- parser visits and sink characters stay inside
the document's own length -- never a wall-clock one; a duration cannot prove it.
"""

from __future__ import annotations

from html import parser as html_parser

from crawlutron_extract import DEFAULT_LIMITS, extract
from crawlutron_extract.html_text import TextSink

_MIB = 1024 * 1024
_SENTENCE = "<p>The quick brown fox jumps over the lazy dog.</p>"


def _big_html(size_bytes: int) -> bytes:
    repeat = size_bytes // len(_SENTENCE.encode("utf-8")) + 1
    html = "<html><body>" + _SENTENCE * repeat + "</body></html>"
    return html.encode("utf-8")[:size_bytes]


def test_1mib_html_extract_fills_the_text_cap_in_one_pass(monkeypatch) -> None:
    """A 1 MiB document extracts to exactly the declared cap, in one pass.

    Start tags and sink characters are processed once each: work is bounded by the
    document's own length, and a re-read per node breaks both counts.
    """
    visits = 0
    chars = 0
    real_start = html_parser.HTMLParser.parse_starttag
    real_data = TextSink.handle_data

    def counting_start(self, i):
        nonlocal visits
        visits += 1
        return real_start(self, i)

    def counting_data(self, data):
        nonlocal chars
        chars += len(data)
        return real_data(self, data)

    monkeypatch.setattr(html_parser.HTMLParser, "parse_starttag", counting_start)
    monkeypatch.setattr(TextSink, "handle_data", counting_data)
    html = _big_html(_MIB)
    extraction = extract(html, "text/html")
    assert extraction.truncated is True, "a 1 MiB document must report the text cap"
    assert len(extraction.text) == DEFAULT_LIMITS.max_text_chars
    assert extraction.text.startswith("The quick brown fox jumps over the lazy dog.")
    assert visits > 1_000, f"the probe saw {visits} start tags: the bound is vacuous"
    assert visits <= len(html) // 3, f"{visits} start tags parsed for {len(html)} bytes"
    assert chars <= len(html), f"{chars} sink characters for {len(html)} bytes"
