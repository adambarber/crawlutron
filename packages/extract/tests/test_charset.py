"""Charset ladder: BOM -> Content-Type -> <meta charset> -> strict UTF-8 -> lossy.

Never raises on hostile input; reports resolved charset and quality.
"""

from __future__ import annotations

from crawlutron_extract import ExtractLimits, Quality, extract
from crawlutron_extract.charset import _detect_charset, decode_content


def test_utf8_bom_is_detected_and_stripped():
    content = b"\xef\xbb\xbfhello"
    text, charset, _flags = decode_content(content, "text/plain")
    assert text == "hello"
    assert charset == "utf-8"


def test_utf16_le_bom_is_detected_and_stripped():
    content = b"\xff\xfeh\x00e\x00l\x00l\x00o\x00"
    text, charset, _flags = decode_content(content, "text/plain")
    assert text == "hello"
    assert charset == "utf-16-le"


def test_utf16_be_bom_is_detected_and_stripped():
    content = b"\xfe\xff\x00h\x00e\x00l\x00l\x00o"
    text, charset, _flags = decode_content(content, "text/plain")
    assert text == "hello"
    assert charset == "utf-16-be"


def test_content_type_charset_is_honoured():
    # '\xe1' is 'a' acute in iso-8859-1.
    text, charset, _flags = decode_content(b"ol\xe1", "text/plain; charset=iso-8859-1")
    assert text == "ol\u00e1"
    assert charset == "iso-8859-1"


def test_content_type_charset_with_quotes():
    text, charset, _flags = decode_content(b"hello", 'text/html; charset="utf-8"')
    assert text == "hello"
    assert charset == "utf-8"


def test_content_type_charset_without_quotes():
    text, charset, _flags = decode_content(b"hello", "text/html;charset=utf-8")
    assert text == "hello"
    assert charset == "utf-8"


def test_html_meta_charset_is_detected():
    content = b'<html><head><meta charset="utf-8"></head><body>hi</body></html>'
    text, charset, _flags = decode_content(content, "text/html")
    assert charset == "utf-8"


def test_html_meta_http_equiv_charset_is_detected():
    content = (
        b'<html><head><meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1"></head></html>'
    )
    text, charset, _flags = decode_content(content, "text/html")
    assert charset == "iso-8859-1"


def test_defaults_to_utf_8_when_no_charset_declared():
    text, charset, _flags = decode_content(b"hello", "text/plain")
    assert text == "hello"
    assert charset == "utf-8"


def test_invalid_utf_8_falls_back_lossy_with_flag():
    content = b"\xff\xfeinvalid"
    text, charset, flags = decode_content(content, "text/plain")
    assert "charset_lossy" in flags
    assert isinstance(text, str)


def test_overlong_utf8_form_falls_back_lossy():
    # Overlong encoding of 'A' (0x41) as 0xE0 0x80 0x41
    content = b"\xe0\x80\x41"
    text, charset, flags = decode_content(content, "text/plain")
    assert "charset_lossy" in flags


def test_lone_surrogate_bytes_fall_back_lossy():
    content = b"\xed\xa0\x80"
    text, charset, flags = decode_content(content, "text/plain")
    assert "charset_lossy" in flags


def test_unknown_charset_falls_back_lossy():
    text, charset, flags = decode_content(b"caf\xe9", "text/plain; charset=xyzzy")
    assert flags == ["charset_lossy"]
    assert (text, charset) == ("caf\ufffd", "utf-8")


def test_a_mis_declared_utf8_body_is_recovered_as_utf8():
    """Mutation: retrying only the declared charset reds this; text turns mojibake.

    `Ё` is U+0401, whose UTF-8 bytes (`D0 81`) are not valid windows-1252, so the declared
    decode fails, the strict UTF-8 read wins losslessly, and no flag is set.
    """
    text, charset, flags = decode_content("café Ё ok".encode(), "text/html; charset=windows-1252")
    assert text == "café Ё ok"
    assert charset == "utf-8"
    assert flags == []


def test_a_declared_charset_keeps_its_decode_when_one_byte_is_invalid():
    """Mutation: the old single ``except`` re-decoded as UTF-8 and reds this.

    ``0x81`` is undefined in windows-1252, so the declared decode raises; the
    retry must stay windows-1252 or ``0xE9`` degrades to a replacement char.
    """
    text, charset, flags = decode_content(b"caf\xe9 budget \x81 ok", "text/plain; charset=windows-1252")
    assert text == "caf\u00e9 budget \ufffd ok"
    assert charset == "windows-1252"
    assert flags == ["charset_lossy"]


def test_a_valid_body_in_a_non_utf_8_charset_stays_quiet():
    """The quiet side of the matrix: a declared decode that succeeds sets no flag."""
    text, charset, flags = decode_content(b"caf\xe9", "text/plain; charset=windows-1252")
    assert (text, charset, flags) == ("caf\u00e9", "windows-1252", [])


def test_a_dangling_multibyte_lead_byte_keeps_the_declared_charset():
    """A truncated shift_jis lead byte is replaced where it stands.

    Mutation: re-reading the whole body as UTF-8 reds this, because the valid
    ``\x82\xa0`` pair then costs two replacement chars instead of one character.
    """
    text, charset, flags = decode_content(b"\x82\xa0\x81", "text/plain; charset=shift_jis")
    assert (text, charset, flags) == ("\u3042\ufffd", "shift_jis", ["charset_lossy"])


def test_a_utf_32le_bom_is_read_as_utf_32_not_utf_16():
    """Mutation: without the UTF-32 row ``FF FE 00 00`` matches ``FF FE``.

    The UTF-16 read keeps the interleaved NULs and reports a charset the body was
    never encoded in.
    """
    text, charset, _flags = decode_content(b"\xff\xfe\x00\x00h\x00\x00\x00i\x00\x00\x00", "text/plain")
    assert (text, charset) == ("hi", "utf-32-le")


def test_a_utf_32be_bom_is_read_as_utf_32_be():
    """Mutation: deleting the UTF-32 rows falls through to a lossy UTF-8 read."""
    text, charset, _flags = decode_content(b"\x00\x00\xfe\xff\x00\x00\x00h\x00\x00\x00i", "text/plain")
    assert (text, charset) == ("hi", "utf-32-be")


def test_an_unknown_declared_charset_reports_the_charset_it_used():
    """Mutation: returning the declared name reds this; the body is decoded UTF-8.

    A name the codec registry refuses never decoded anything, so reporting it hands
    the caller a charset it cannot reproduce; `caf\xe9\xff` proves what came out.
    """
    text, charset, flags = decode_content(b"caf\xe9\xff", "text/plain; charset=xyzzy")
    assert (text, charset, flags) == ("caf\ufffd\ufffd", "utf-8", ["charset_lossy"])


def test_a_truncated_utf_16_bom_body_is_not_re_read_as_utf_8():
    """Mutation: retrying strict UTF-8 for a BOM-derived charset reds this.

    An odd-length UTF-16 body fails its declared decode, and ASCII UTF-16 is valid UTF-8
    (every high byte is 0x00), so a blind retry would label NUL-interleaved text `utf-8`.
    """
    text, charset, flags = decode_content(b"\xff\xfe" + b"h\x00e\x00l\x00l", "text/plain")
    assert charset == "utf-16-le"
    assert text.startswith("hel")
    assert flags == ["charset_lossy"]


def test_a_wide_charset_alias_is_not_re_read_as_utf_8():
    """Mutation: comparing the declared name without canonicalizing reds this.

    `UTF-16LE` is not the spelling `_WIDE_CHARSETS` holds, and ASCII UTF-16 is valid UTF-8,
    so an exact-name guard relabels NUL-interleaved text `utf-8` with no flag.
    """
    text, charset, flags = decode_content(b"h\x00e\x00l", "text/plain; charset=UTF-16LE")
    assert charset == "utf-16le"
    assert text.startswith("he")
    assert flags == ["charset_lossy"]


def test_a_declared_wide_charset_that_fails_is_not_re_read_as_utf_8():
    """Mutation: deleting ``or canonical in _WIDE_CHARSETS`` reds this.

    No BOM names the encoding here, so only the wide-set guard keeps the declared decode;
    its quiet side is the same declaration over a body that decodes cleanly.
    """
    text, charset, flags = decode_content("hello".encode("utf-16-le") + b"\x00", "text/plain; charset=utf-16")
    assert charset == "utf-16"
    assert text.startswith("hello")
    assert flags == ["charset_lossy"]
    quiet = decode_content("hello".encode("utf-16-le"), "text/plain; charset=utf-16")
    assert quiet == ("hello", "utf-16", [])


def test_a_binary_codec_name_is_not_a_charset():
    """Mutation: dropping the ``LookupError`` guard raises out of here.

    ``hex`` and ``base64`` are registered codecs but not text ones: the registry
    refuses both at lookup, so no decoder of either ever runs.
    """
    assert decode_content(b"616263", "text/plain; charset=hex") == ("616263", "utf-8", [])
    assert decode_content(b"hello", "text/plain; charset=base64") == ("hello", "utf-8", [])


def test_a_codec_that_refuses_to_decode_falls_back_to_utf8():
    """Mutation: dropping ``ValueError`` from the decode guard raises out of here.

    ``undefined`` is a registered codec that raises a bare ``UnicodeError`` (a
    ``ValueError``) instead of decoding, so the name is replaced rather than escaping.
    """
    assert decode_content(b"\xff", "text/html; charset=undefined") == ("\ufffd", "utf-8", ["charset_lossy"])


def test_lying_charset_header_does_not_raise():
    # Declares iso-8859-1 but content is valid UTF-8 with multi-byte chars.
    content = "ol\u00e1".encode("utf-8")
    text, charset, _flags = decode_content(content, "text/plain; charset=iso-8859-1")
    assert isinstance(text, str)
    assert charset == "iso-8859-1"


def test_empty_content_decodes_to_empty():
    text, charset, _flags = decode_content(b"", "text/plain")
    assert text == ""
    assert charset == "utf-8"


def test_extract_reports_charset_in_metadata():
    result = extract(b"\xef\xbb\xbfhello", "text/plain; charset=utf-8")
    assert result.metadata["charset"] == "utf-8"
    assert result.text == "hello"


def test_extract_reports_the_charset_it_decoded_with():
    """Mutation: the old fallback reds this, reporting windows-1252 over UTF-8 text."""
    result = extract(b"caf\xe9 budget \x81 ok", "text/html; charset=windows-1252")
    assert result.metadata["charset"] == "windows-1252"
    assert "caf\u00e9" in result.text


def test_extract_charset_field_matches_resolved():
    result = extract(b"hello", "text/plain")
    assert result.charset == "utf-8"


def test_clean_decode_sets_quality_low():
    """No extractor has run yet, so a clean non-refused decode is LOW."""
    result = extract(b"hello", "text/plain")
    assert result.quality == Quality.LOW
    assert result.flags == []


def test_lossy_decode_still_quality_low():
    """Lossy decode is also LOW; decode facts live in flags, not quality."""
    content = b"\xff\xfeinvalid"
    result = extract(content, "text/plain")
    assert result.quality == Quality.LOW
    assert "charset_lossy" in result.flags


def test_every_byte_value_decodes_without_raising():
    """Totality proof: every single byte value 0x00-0xFF decodes without
    exception. Non-UTF-8 bytes carry the charset_lossy flag."""
    body = bytes(range(256))
    text, charset, flags = decode_content(body, "text/plain")
    assert isinstance(text, str)
    assert charset == "utf-8"
    # Bytes above 0x7F are not valid standalone UTF-8, so they are lossy.
    assert "charset_lossy" in flags


def test_input_above_cap_refused_before_decode():
    limits = ExtractLimits(max_input_bytes=3)
    result = extract(b"hello", "text/plain", limits=limits)
    assert result.quality == Quality.FAILED
    assert "input_refused" in result.flags
    assert result.text == ""


def test_input_at_exact_cap_not_refused():
    limits = ExtractLimits(max_input_bytes=5)
    result = extract(b"hello", "text/plain", limits=limits)
    assert result.quality != Quality.FAILED or "input_refused" not in result.flags


def test_detect_charset_priority_bom_over_content_type():
    # UTF-8 BOM present; Content-Type declares iso-8859-1. BOM wins.
    content = b"\xef\xbb\xbf" + "ol\u00e1".encode("utf-8")
    charset = _detect_charset(content, "text/plain; charset=iso-8859-1")
    assert charset == "utf-8"


def test_charset_scans_do_not_use_bounded_regex(monkeypatch):
    """Mutation: reintroducing a bounded-regex scan calls match_bounded/compile_bounded."""
    import crawlutron_extract.charset as charset_mod

    calls: list[str] = []

    def boom(*_args, **_kwargs):
        calls.append("called")
        raise AssertionError("bounded regex used")

    monkeypatch.setattr(charset_mod, "match_bounded", boom, raising=False)
    monkeypatch.setattr(charset_mod, "compile_bounded", boom, raising=False)

    assert charset_mod._parse_content_type_charset("text/html; charset=UTF-8") == "utf-8"
    assert charset_mod._parse_content_type_charset("text/plain;charset = \"iso-8859-1\"") == "iso-8859-1"
    assert charset_mod._parse_content_type_charset("text/plain; CHARSET=\"Windows-1252\"") == "windows-1252"
    assert charset_mod._parse_content_type_charset("text/plain") is None

    meta = b'<html><head><meta charset="iso-8859-1"></head></html>'
    assert charset_mod._scan_meta_charset(meta) == "iso-8859-1"
    meta2 = b"<meta http-equiv='Content-Type' content='text/html; charset=windows-1252'>"
    assert charset_mod._scan_meta_charset(meta2) == "windows-1252"
    meta3 = b"<META CHARSET = \"UTF-8\" >"
    assert charset_mod._scan_meta_charset(meta3) == "utf-8"
    meta4 = b"<meta http-equiv=Content-Type content=text/html; charset=Shift_JIS>"
    assert charset_mod._scan_meta_charset(meta4) == "shift_jis"
    assert charset_mod._scan_meta_charset(b"<html><head><title>x</title></head></html>") is None

    text, charset, flags = charset_mod.decode_content(b'<meta charset="utf-8">ok', "text/html")
    assert (text, charset, flags) == ('<meta charset="utf-8">ok', "utf-8", [])
    assert calls == []


def test_meta_charset_parity_forms():
    assert _detect_charset(b'<meta charset="UTF-8">', "text/html") == "utf-8"
    assert _detect_charset(b"<meta charset='latin-1'>", "text/html") == "latin-1"
    assert _detect_charset(b"<meta charset = ISO-8859-1>", "text/html") == "iso-8859-1"
    assert _detect_charset(b"<META CHARSET=UTF-16LE>", "text/html") == "utf-16le"


def test_http_equiv_content_type_meta_parity_forms():
    html = b'<meta http-equiv="Content-Type" content="text/html; charset=KOI8-R">'
    assert _detect_charset(html, "text/html") == "koi8-r"
    html2 = b"<meta http-equiv=content-type content='text/html; charset = \"windows-1251\"'>"
    assert _detect_charset(html2, "text/html") == "windows-1251"
    # charset token appears inside content attr value; old meta-charset scan matches this too
    html3 = b"<meta content=\"text/html; charset=gbk\" http-equiv=\"Content-Type\">"
    assert _detect_charset(html3, "text/html") == "gbk"


def test_charset_scan_false_positives_and_large_input():
    # not a meta tag / missing charset value
    assert _detect_charset(b"<div charset=utf-8>", "text/html") == "utf-8"
    assert _detect_charset(b"<meta content='text/html'>", "text/html") == "utf-8"
    # charset appears after scan window: only first 8KiB scanned
    prefix = b"<html><head>" + (b" " * 9000)
    assert _detect_charset(prefix + b'<meta charset="iso-8859-1">', "text/html") == "utf-8"

    large = b"A" * 20000 + b"; charset=utf-8"
    from crawlutron_extract.charset import _parse_content_type_charset
    assert _parse_content_type_charset(large.decode("ascii")) == "utf-8"
    # large html head without charset should not raise/hang and should default
    big_html = b"<html><head>" + (b"x" * 20000) + b"</head></html>"
    text, charset, flags = decode_content(big_html, "text/html")
    assert charset == "utf-8"
    assert flags == []
