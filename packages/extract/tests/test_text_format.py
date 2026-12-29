"""Text format extraction: CSV, JSON, XML adversarial tests.

Matrix: 1M-row CSV over cap, embedded newlines, mixed line endings, deep JSON
nesting, JSONL, malformed JSON, XML with DTD (refused, not expanded).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from crawlutron_extract import ExtractLimits, Quality, extract
from crawlutron_extract.text_format import extract_text_format


def test_csv_basic():
    content = b"name,age\nAlice,30\nBob,25"
    result = extract(content, "text/csv")
    assert result.quality == Quality.MEDIUM
    assert "Alice" in result.text
    assert "Bob" in result.text
    assert result.metadata["rows"] == "3"


def test_csv_embedded_newlines():
    content = b'name,note\nAlice,"line1\nline2"\nBob,ok'
    result = extract(content, "text/csv")
    assert result.quality == Quality.MEDIUM
    assert "line1" in result.text
    assert "line2" in result.text


def test_csv_mixed_line_endings():
    content = b"a,b\r\nc,d\re,f\r\ng,h"
    result = extract(content, "text/csv")
    assert result.quality == Quality.MEDIUM
    assert result.metadata["rows"] == "4"


def test_csv_over_cap():
    limits = ExtractLimits(max_table_rows=10)
    rows = b"\n".join(b"col1,col2" for _ in range(limits.max_table_rows))
    content = b"col1,col2\n" + rows
    result = extract(content, "text/csv", limits=limits)
    assert result.metadata["rows"] == str(limits.max_table_rows)
    assert len(result.tables) <= 10
    assert result.truncated
    assert "table_rows_capped" in result.flags


def test_json_basic():
    content = b'{"name": "Alice", "age": 30}'
    result = extract(content, "application/json")
    assert result.quality == Quality.MEDIUM
    assert "Alice" in result.text


def test_json_deep_nesting():
    content = b"[" * 60 + b"]" * 60
    result = extract(content, "application/json")
    assert result.quality == Quality.FAILED
    assert "json_depth_refused" in result.flags


def _assert_text_format_refused(result, flag: str) -> None:
    assert result.get("_quality", "failed") == "failed"
    assert flag in cast(list[str], result["quality_flags"])


def _assert_text_format_admitted(result, flag: str) -> None:
    assert result.get("_quality", "failed") != "failed"
    assert flag not in cast(list[str], result["quality_flags"])


def _assert_extract_refused(content: bytes, content_type: str, flag: str) -> None:
    result = extract(content, content_type)
    assert result.quality == Quality.FAILED
    assert flag in result.flags
    assert result.text == ""


def _assert_bounded_doctype_refused(result: dict[str, object], calls: Sequence[object]) -> None:
    assert calls, "bounded deadline owner must be consulted for the DOCTYPE scan"
    assert result.get("_quality", "failed") == "failed"
    assert result["quality_flags"] == ["xml_dtd_refused"]


def test_json_2000_deep_refused_never_raises():
    payload = "[" * 2000 + "0" + "]" * 2000
    _assert_text_format_refused(
        extract_text_format(payload, "application/json", ExtractLimits()), "json_depth_refused"
    )


def test_json_depth_boundary_49_50_51():
    for n, expected in ((49, "medium"), (50, "medium"), (51, "failed")):
        payload = "[" * n + "0" + "]" * n
        result = extract_text_format(payload, "application/json", ExtractLimits())
        if expected == "failed":
            assert result.get("_quality", "failed") == "failed"
            assert "json_depth_refused" in cast(list[str], result["quality_flags"])
        else:
            assert result.get("_quality", "failed") == "medium"


def test_json_brackets_inside_string_not_refused():
    payload = '{"a": "[["}'
    result = extract_text_format(payload, "application/json", ExtractLimits())
    assert result.get("_quality", "failed") == "medium"


def test_jsonl_deep_line_refused():
    payload = '{"id": 1}\n' + "[" * 2000 + "0" + "]" * 2000
    _assert_text_format_refused(
        extract_text_format(payload, "application/jsonl", ExtractLimits()), "json_depth_refused"
    )


def test_the_text_layer_keeps_no_second_depth_or_cap_implementation():
    """One funnel per fact: the nesting bound lives in the JSON door and the text cap
    in ``limits.apply_caps``, so the text layer cannot restate either (the clone pairs)."""
    from crawlutron_extract import text_format

    for retired in ("_json_depth", "_json_text_depth", "_cap_text", "_MAX_JSON_DEPTH"):
        assert not hasattr(text_format, retired), (
            f"text_format still carries {retired}: the nesting bound belongs to json_door and "
            f"the text cap to limits.apply_caps (#1003)"
        )


def test_text_cap_routes_through_the_limits_funnel(monkeypatch):
    """The text layer's cap IS the limits funnel, proven by the call, not by a copy."""
    from crawlutron_extract import text_format

    seen: list[int] = []
    real = text_format.apply_caps

    def spy(text, limits, flags=None):
        seen.append(limits.max_text_chars)
        return real(text, limits, flags)

    monkeypatch.setattr(text_format, "apply_caps", spy)
    result = extract_text_format("a,b", "text/csv", ExtractLimits(max_text_chars=3))
    assert seen == [3]
    assert result["truncated"] is True
    assert "text_capped" in cast(list[str], result["quality_flags"])


def test_json_quality_is_medium_for_any_admitted_payload():
    """Admitted JSON has no main-content element, so it caps at medium -- empty and
    full payloads alike (the retired always-medium expression pinned as behavior)."""
    for payload in ("{}", "[]", '{"a": 1}', "[1, 2]"):
        result = extract_text_format(payload, "application/json", ExtractLimits())
        assert result.get("_quality") == "medium", payload


def test_jsonl():
    content = b'{"id": 1}\n{"id": 2}\n{"id": 3}'
    result = extract(content, "application/jsonl")
    assert result.quality == Quality.MEDIUM
    assert '"id": 1' in result.text or "1" in result.text


def test_json_input_capped_refused_before_jsonl_split():
    """Oversized JSON input is refused before the JSONL line-by-line re-split,
    so a body above the byte cap cannot be admitted as many small lines."""
    limits = ExtractLimits(max_input_bytes=5)
    payload = '{"a": 1}'
    _assert_text_format_refused(extract_text_format(payload, "application/json", limits), "json_input_capped")


def test_json_input_at_exact_cap_admitted():
    """Boundary: JSON input exactly at max_input_bytes is admitted."""
    limits = ExtractLimits(max_input_bytes=5)
    result = extract_text_format("false", "application/json", limits)
    _assert_text_format_admitted(result, "json_input_capped")


def test_json_input_one_byte_over_cap_refused():
    """Boundary: JSON input one byte over max_input_bytes is refused."""
    limits = ExtractLimits(max_input_bytes=5)
    _assert_text_format_refused(
        extract_text_format('{"":0}', "application/json", limits), "json_input_capped"
    )


def test_csv_input_over_byte_cap_refused():
    """CSV input above max_input_bytes counts UTF-8 bytes and is refused."""
    limits = ExtractLimits(max_input_bytes=5)
    _assert_text_format_refused(extract_text_format("a,b,c,d,e", "text/csv", limits), "csv_input_capped")


def test_csv_input_at_exact_byte_cap_admitted():
    """Boundary: CSV input exactly at max_input_bytes is admitted."""
    limits = ExtractLimits(max_input_bytes=5)
    result = extract_text_format("a,bc\n", "text/csv", limits)
    _assert_text_format_admitted(result, "csv_input_capped")


def test_csv_input_one_byte_over_byte_cap_refused():
    """Boundary: CSV input one byte over max_input_bytes is refused."""
    limits = ExtractLimits(max_input_bytes=5)
    _assert_text_format_refused(extract_text_format("a,bcd\n", "text/csv", limits), "csv_input_capped")


def test_csv_byte_cap_counts_multibyte_utf8():
    """Byte cap counts UTF-8 bytes: 3 chars = 6 bytes exceeds a 5-byte cap."""
    limits = ExtractLimits(max_input_bytes=5)
    _assert_text_format_refused(extract_text_format("é,é\n", "text/csv", limits), "csv_input_capped")


def test_xml_input_over_byte_cap_refused():
    limits = ExtractLimits(max_input_bytes=5)
    _assert_text_format_refused(
        extract_text_format("<a>hello</a>", "application/xml", limits), "xml_input_capped"
    )


def test_xml_input_at_exact_byte_cap_admitted():
    """Boundary: XML input exactly at max_input_bytes is admitted."""
    limits = ExtractLimits(max_input_bytes=5)
    result = extract_text_format("<ab/>", "application/xml", limits)
    _assert_text_format_admitted(result, "xml_input_capped")


def test_xml_input_one_byte_over_byte_cap_refused():
    limits = ExtractLimits(max_input_bytes=5)
    _assert_text_format_refused(extract_text_format("<abc/>", "application/xml", limits), "xml_input_capped")


def test_malformed_json():
    content = b"{not valid json}"
    result = extract(content, "application/json")
    assert result.quality == Quality.FAILED
    assert "json_parse_error" in result.flags


def test_xml_basic():
    content = b"<root><item>Hello</item><item>World</item></root>"
    result = extract(content, "application/xml")
    assert result.quality == Quality.MEDIUM
    assert "Hello" in result.text
    assert "World" in result.text


def test_xml_dtd_refused():
    content = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bar">]><root>&xxe;</root>'
    _assert_extract_refused(content, "application/xml", "xml_dtd_refused")


def test_xml_malformed():
    content = b"<root><unclosed>"
    result = extract(content, "application/xml")
    assert result.quality == Quality.FAILED
    assert "xml_parse_error" in result.flags


def test_xml_text_only():
    content = b"<root>Just some text</root>"
    result = extract(content, "application/xml")
    assert result.quality == Quality.MEDIUM
    assert "Just some text" in result.text


def test_unsupported_content_type():
    result = extract(b"hello", "image/png")
    assert result.quality == Quality.FAILED
    assert "format_refused" in result.flags


def test_text_format_determinism():
    content = b'{"name": "Test", "value": 42}'
    limits = ExtractLimits()
    a = extract(content, "application/json", limits=limits)
    b = extract(content, "application/json", limits=limits)
    assert a == b


def test_csv_empty():
    result = extract(b"", "text/csv")
    assert result.quality == Quality.FAILED


def test_json_empty():
    result = extract(b"", "application/json")
    assert result.quality == Quality.FAILED

def test_xml_doctype_uses_no_bounded_regex(monkeypatch):
    """Static-literal scan: reintroducing bounded regex is the mutant (#2408)."""
    import safe_url.safe_regex as safe_regex
    import crawlutron_extract.text_format as text_format

    def boom(*args, **kwargs):
        raise AssertionError("bounded regex used")

    monkeypatch.setattr(safe_regex, "match_bounded", boom)
    monkeypatch.setattr(safe_regex, "compile_bounded", boom)
    if hasattr(text_format, "match_bounded"):
        monkeypatch.setattr(text_format, "match_bounded", boom)
    if hasattr(text_format, "compile_bounded"):
        monkeypatch.setattr(text_format, "compile_bounded", boom)

    result = extract_text_format("<!DOCTYPE html><root/>", "application/xml", ExtractLimits())
    assert result.get("_quality", "failed") == "failed"
    assert "xml_dtd_refused" in cast(list[str], result["quality_flags"])

    # no-decl path must also avoid bounded regex
    result = extract_text_format('<?xml version="1.0"?><root>ok</root>', "application/xml", ExtractLimits())
    assert result.get("_quality") == "medium"
    assert "ok" in cast(str, result["text"])


def test_text_format_has_no_bounded_regex_imports():
    """The static-literal scanners own this module; no bounded-regex names remain."""
    import crawlutron_extract.text_format as text_format

    for name in ("match_bounded", "compile_bounded", "DEFAULT_MATCH_TIMEOUT_SECONDS"):
        assert not hasattr(text_format, name), name


def test_xml_doctype_refusal_case_and_whitespace_variants():
    """DOCTYPE scan is case-insensitive and requires trailing whitespace (#2408)."""
    for payload in (
        "<!DOCTYPE html><root/>",
        "<!doctype html><root/>",
        "<!DoCtYpE\thtml><root/>",
        "<!doctype\nhtml><root/>",
        "  <!DOCTYPE html><root/>",
        '<?xml version="1.0"?><!DOCTYPE foo><root/>',
    ):
        result = extract_text_format(payload, "application/xml", ExtractLimits())
        assert result.get("_quality", "failed") == "failed", payload
        assert "xml_dtd_refused" in cast(list[str], result["quality_flags"]), payload


def test_xml_doctype_false_positives_not_refused():
    """No trailing whitespace / different token is not a DOCTYPE declaration."""
    for payload in (
        "<!DOCTYPES html><root>ok</root>",
        "<!DOCTYPE><root>ok</root>",
        "<root>ok</root>",
    ):
        result = extract_text_format(payload, "application/xml", ExtractLimits())
        assert result.get("_quality") != "failed", payload
        assert "xml_dtd_refused" not in cast(list[str], result["quality_flags"]), payload


def test_xml_decl_stripping_variants():
    """Leading XML declaration is stripped linearly; semantics preserved (#2408)."""
    cases = [
        ('<?xml version="1.0"?><root>ok</root>', "ok"),
        ("<?XML version='1.0'?><root>ok</root>", "ok"),
        ('  \n\t<?xml version="1.0" encoding="UTF-8"?>\n<root>ok</root>', "ok"),
        ('<?xml?><root>ok</root>', "ok"),
        ('<root>ok</root>', "ok"),
    ]
    for payload, expected in cases:
        result = extract_text_format(payload, "application/xml", ExtractLimits())
        assert result.get("_quality") == "medium", payload
        assert expected in cast(str, result["text"]), payload
        assert "xml_parse_error" not in cast(list[str], result["quality_flags"]), payload


def test_xml_decl_malformed_not_stripped_but_parse_behaves():
    """Malformed decl (no closing ?>) is not stripped; parse outcome preserved."""
    payload = '<?xml version="1.0"><root>ok</root>'
    result = extract_text_format(payload, "application/xml", ExtractLimits())
    # missing closing ?> means scanner won't strip; lxml parse outcome is preserved.
    assert result.get("_quality", "failed") in {"medium", "failed"}
    assert isinstance(result.get("text"), str)


def test_xml_doctype_large_input_no_timeout():
    """Large input with no DOCTYPE is scanned linearly (no timeout path) (#2408)."""
    body = "<root>" + ("a" * 200_000) + "</root>"
    result = extract_text_format(body, "application/xml", ExtractLimits(max_input_bytes=1_000_000, max_text_chars=300_000))
    assert result.get("_quality") == "medium"
    assert "xml_dtd_refused" not in cast(list[str], result["quality_flags"])
    assert "a" in cast(str, result["text"])


def test_xml_decl_large_input_no_timeout():
    """Large input with leading XML decl is stripped linearly (#2408)."""
    body = '<?xml version="1.0"?>' + "<root>" + ("b" * 200_000) + "</root>"
    result = extract_text_format(body, "application/xml", ExtractLimits(max_input_bytes=1_000_000, max_text_chars=300_000))
    assert result.get("_quality") == "medium"
    assert "b" in cast(str, result["text"])


def test_pdf_binary_container_quality_low():
    """Binary container (PDF) below the quality floor: empty text, partial
    encoding flag, quality=low."""
    result = extract(b"%PDF-1.4 fake pdf content", "application/pdf")
    assert result.quality == Quality.LOW
    assert result.text == ""
    assert result.markdown == ""
    assert "pdf_encoding_partial" in result.flags


def test_docx_binary_container_quality_low():
    """Binary container (DOCX) with corrupt content: empty text, corrupt flag, quality=failed."""
    ct = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    result = extract(b"fake docx content", ct)
    assert result.quality == Quality.FAILED
    assert result.text == ""
    assert result.markdown == ""
    assert "corrupt_container" in result.flags


def test_image_png_refused():
    """Truly unsupported type (image/png): FAILED with format_refused."""
    result = extract(b"fake png", "image/png")
    assert result.quality == Quality.FAILED
    assert "format_refused" in result.flags
    assert result.text == ""


def test_xml_gt_in_quoted_attribute_extracts():
    content = b'<root><item id="a>b"/>Hello</root>'
    result = extract(content, "application/xml")
    assert result.quality == Quality.MEDIUM
    assert "Hello" in result.text


def test_xml_cdata_with_markup_extracts():
    content = b"<root><![CDATA[<b>unclosed]]></root>"
    result = extract(content, "application/xml")
    assert result.quality == Quality.MEDIUM
    assert "<b>unclosed" in result.text


def test_xml_equal_count_mismatched_nesting_refused():
    content = b"<a><b></a></b>"
    result = extract(content, "application/xml")
    assert result.quality == Quality.FAILED
    assert "xml_parse_error" in result.flags


def test_xml_valid_document_still_extracts():
    content = b'<?xml version="1.0"?><catalog><book><title>Hello</title></book></catalog>'
    result = extract(content, "application/xml")
    assert result.quality == Quality.MEDIUM
    assert "Hello" in result.text
    assert result.metadata["root"] == "catalog"


def test_xml_external_dtd_refused_before_parse():
    content = b'<!DOCTYPE root SYSTEM "http://example.invalid/evil.dtd"><root>ok</root>'
    _assert_extract_refused(content, "application/xml", "xml_dtd_refused")


def test_xml_doctype_scan_routes_through_bounded_deadline_owner(monkeypatch):
    """DOCTYPE probe routes through match_bounded, not raw search.
    Named mutant: revert to DOCTYPE_RE.search(); call and args assertions fail."""
    from crawlutron_extract import text_format

    calls: list[tuple[object, ...]] = []
    real = text_format.match_bounded

    def _spy(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(text_format, "match_bounded", _spy)
    result = extract_text_format("<!DOCTYPE root><root>ok</root>", "application/xml", ExtractLimits())
    assert calls, "DOCTYPE scan must route through match_bounded (bounded deadline owner)"
    assert calls[0][0] is text_format.DOCTYPE_RE
    assert calls[0][1] == "<!DOCTYPE root><root>ok</root>"
    assert result["quality_flags"] == ["xml_dtd_refused"]


def test_xml_doctype_scan_timeout_is_bounded_refusal_not_raise(monkeypatch):
    """DOCTYPE scan past the deadline is refused (fail-closed), never raised.
    Named mutant: revert to raw search or drop RegexTimeout handler; call/propagation fails."""
    from crawlutron_extract import text_format
    from safe_url.safe_regex import RegexTimeout

    calls: list[object] = []

    def boom(*args, **kwargs):
        calls.append(args)
        raise RegexTimeout("doctype deadline exceeded")

    monkeypatch.setattr(text_format, "match_bounded", boom)
    result = extract_text_format("<!DOCTYPE root><root>ok</root>", "application/xml", ExtractLimits())
    _assert_bounded_doctype_refused(result, calls)


def test_xml_huge_unclosed_doctype_cannot_block_beyond_deadline_owner(monkeypatch):
    """Huge unclosed DOCTYPE is bounded by the deadline owner (no hang).
    Named mutant: revert to DOCTYPE_RE.search(); bounded-owner call assertion fails."""
    from crawlutron_extract import text_format
    from safe_url.safe_regex import RegexTimeout

    huge_unclosed = "<!DOCTYPE " + "x" * 200_000  # no closing '>'

    calls: list[object] = []

    def deadline_hit(*args, **kwargs):
        calls.append(args)
        raise RegexTimeout("deadline")

    monkeypatch.setattr(text_format, "match_bounded", deadline_hit)
    result = extract_text_format(huge_unclosed, "application/xml", ExtractLimits())
    _assert_bounded_doctype_refused(result, calls)
