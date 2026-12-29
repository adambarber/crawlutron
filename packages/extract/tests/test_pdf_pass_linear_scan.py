"""#2408: pdf_pass static-literal scans must be linear (no safe_regex compile/match_bounded).

Guard: the pdf_pass extraction path must not call safe_url.safe_regex.match_bounded or
compile_bounded. Mutant: reintroduce a bounded-regex scan => the door is called.

Parity: stream extraction, Tj/TJ/'/" operators, TJ arrays with paren/hex/number tokens
and kerning spacing, escaped strings, and a large-input row that completes.
"""

from __future__ import annotations

import zlib

import crawlutron_extract.pdf_pass as pdf_pass
import safe_url.safe_regex as safe_regex
from crawlutron_extract import ExtractLimits, Quality, extract


def _stream(body: str) -> bytes:
    return b"stream\r\n" + zlib.compress(body.encode("utf-8")) + b"\rendstream"


def _make_pdf(*streams: str) -> bytes:
    parts = [b"%PDF-1.4\n"]
    for index, body in enumerate(streams, start=1):
        data = _stream(body)
        parts.append(b"%d 0 obj\n<< /Length %d >>\n" % (index, len(data)) + data + b"endobj\n")
    parts.append(b"%%EOF\n")
    return b"".join(parts)


def _bounded_door_calls(monkeypatch):
    calls: list[tuple[object, ...]] = []
    real_match = safe_regex.match_bounded
    real_compile = safe_regex.compile_bounded

    def record_match(compiled, *args, **kwargs):
        calls.append(("match_bounded", kwargs.get("op", "search")))
        return real_match(compiled, *args, **kwargs)

    def record_compile(pattern, *, flags=0):
        calls.append(("compile_bounded",))
        return real_compile(pattern, flags=flags)

    monkeypatch.setattr(safe_regex, "match_bounded", record_match)
    monkeypatch.setattr(safe_regex, "compile_bounded", record_compile)
    # also patch names bound in pdf_pass if a mutant reintroduces them
    if hasattr(pdf_pass, "match_bounded"):
        monkeypatch.setattr(pdf_pass, "match_bounded", record_match)
    if hasattr(pdf_pass, "compile_bounded"):
        monkeypatch.setattr(pdf_pass, "compile_bounded", record_compile)
    return calls


def test_pdf_pass_does_not_call_bounded_regex_door(monkeypatch):
    """Guard: pdf_pass must not use compile_bounded/match_bounded (linear scan only)."""
    calls = _bounded_door_calls(monkeypatch)
    pdf = _make_pdf(
        "(Hello) Tj [(A)-120(B)] TJ <48656c6c6f> Tj (line) ' (next) \"",
    )
    result = extract(pdf, "application/pdf")
    assert result.quality in (Quality.MEDIUM, Quality.HIGH)
    assert "Hello" in result.text
    assert calls == [], f"pdf_pass called bounded regex door: {calls!r}"


def test_stream_extraction_parity_uncompressed_and_compressed():
    compressed = _make_pdf("(Hello world) Tj")
    result = extract(compressed, "application/pdf")
    assert result.quality == Quality.MEDIUM
    assert result.text == "Hello world"

    uncompressed = b"%PDF-1.4\nstream\nBT (Hello) Tj ET\nendstream\n%%EOF"
    result = extract(uncompressed, "application/pdf")
    assert result.quality == Quality.MEDIUM
    assert result.text == "Hello"


def test_tj_tj_quote_operators_and_hex_parity():
    result = extract(_make_pdf("<48656c6c6f> Tj (world) Tj"), "application/pdf")
    assert "Hello" in result.text
    assert "world" in result.text

    # ' and " operators emit a newline before showing the string (same as existing test)
    result = extract(_make_pdf("(a) '(b) '(c)"), "application/pdf")
    assert "\na\nb" in result.text


def test_tj_array_paren_hex_number_kerning_spacing():
    # numbers between strings add spacing; adjacent strings also get spacing
    result = extract(_make_pdf("[(A)(B)] TJ"), "application/pdf")
    assert "A B" in result.text

    # hex strings inside TJ array with kerning number
    result = extract(_make_pdf("[<41>-120<42>] TJ"), "application/pdf")
    assert "A" in result.text
    assert "B" in result.text
    assert "A B" in result.text


def test_escaped_paren_string_parity():
    result = extract(_make_pdf("(Line \\(with\\) parens) Tj"), "application/pdf")
    assert result.quality == Quality.MEDIUM
    assert "Line (with) parens" in result.text


def test_large_input_linear_scan_completes():
    # Large-ish stream body with many operators; must complete and return a result.
    # No time assertion (banned); correctness + completion is the signal.
    body = " ".join(["(hello) Tj"] * 2000)
    pdf = _make_pdf(body)
    result = extract(pdf, "application/pdf", limits=ExtractLimits(max_text_chars=5000))
    assert isinstance(result.text, str)
    assert len(result.text) <= 5000


def test_unclosed_stream_merged_blob_matches_old_lazy_regex_parity():
    """Regression #2408 P2: old lazy regex merged to first endstream (no clean recovery)."""
    # First stream has no endstream before second stream marker; old regex finditer
    # matched one blob from first stream body to the single endstream.
    data = b"stream\n(garbled" + b"stream\n(BT (ok) Tj ET)\nendstream"
    bodies = list(pdf_pass._iter_stream_bodies(data))
    assert bodies == [b"(garbledstream\n(BT (ok) Tj ET)\n"]


def test_literal_stream_marker_inside_body_does_not_drop_prefix():
    """Regression #2408 P2: literal `stream\n` bytes inside a body must not be treated as nested."""
    data = b"stream\nBT (hello) Tj stream\n still inside ET\nendstream"
    bodies = list(pdf_pass._iter_stream_bodies(data))
    assert bodies == [b"BT (hello) Tj stream\n still inside ET\n"]


def test_missing_endstream_at_eof_does_not_abort_prior_valid_streams():
    """Regression #2408 P2: missing endstream returns no body but does not crash."""
    data = b"stream\n(BT (ok) Tj ET)\nendstreamstream\n(truncated"
    bodies = list(pdf_pass._iter_stream_bodies(data))
    assert bodies == [b"(BT (ok) Tj ET)\n"]
