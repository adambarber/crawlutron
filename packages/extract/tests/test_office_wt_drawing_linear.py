"""S4b-part2 (#2408): WT/drawing/pstyle/sldNum scans are linear, no regex.

The four static-literal scans (w:t text, w:pStyle val, a:t text, sldNum
placeholder) must not go through safe_url.safe_regex match_bounded/compile_bounded.
A mutant that reintroduces the bounded-regex scan calls those doors.
"""

from __future__ import annotations

import crawlutron_extract.office as office
from crawlutron_extract import extract
from tests._office_container_harnesses import DOCX_TYPE, PPTX_TYPE, _content_types_xml, _make_docx, _make_zip


def _pptx_one_slide_with_notes(notes_xml: bytes) -> bytes:
    slide = b"<p:sld><p:cSld><p:sp><a:t>Body</a:t></p:sp></p:cSld></p:sld>"
    return _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide,
        extra=[("ppt/notesSlides/notesSlide1.xml", notes_xml)],
        main_path="ppt/slides/slide1.xml",
    )


def _notes_xml(body: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:cSld><p:spTree>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr>'
        '<a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/>'
        "</p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>"
        f"<a:t>{body}</a:t></a:r></a:p></p:txBody></p:sp>"
        '<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr><p:spPr/>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{GUID}" type="slidenum">'
        "<a:t>1</a:t></a:fld></a:p></p:txBody></p:sp>"
        "</p:spTree></p:cSld></p:notes>"
    ).encode()


def test_wt_drawing_pstyle_sldnum_paths_do_not_call_bounded_regex(monkeypatch):
    """Guard: these 4 scans must be linear; reintroducing regex calls fails here."""
    forbidden = ("<w:t", 'w:pStyle w:val="', "<a:t", 'type="sldNum"')
    real_match = office.match_bounded
    real_compile = office.compile_bounded

    def guarded_match(*args, **kwargs):
        pat = args[0]
        text = getattr(pat, "pattern", pat)
        if isinstance(text, (str, bytes)):
            s = text.decode() if isinstance(text, bytes) else text
            if any(token in s for token in forbidden):
                raise AssertionError(f"bounded regex used for {s!r}")
        return real_match(*args, **kwargs)

    def guarded_compile(*args, **kwargs):
        pattern = args[0]
        s = pattern.decode() if isinstance(pattern, bytes) else pattern
        if any(token in s for token in forbidden):
            raise AssertionError(f"bounded regex compiled for {s!r}")
        return real_compile(*args, **kwargs)

    monkeypatch.setattr(office, "match_bounded", guarded_match)
    monkeypatch.setattr(office, "compile_bounded", guarded_compile)

    # DOCX exercises w:t findall + w:pStyle search.
    docx = _make_docx()
    docx_result = extract(docx, DOCX_TYPE)
    assert "Hello World" in docx_result.text
    assert "Heading One" in docx_result.text

    # PPTX exercises a:t findall + sldNum placeholder detection.
    pptx = _pptx_one_slide_with_notes(_notes_xml("Real note"))
    pptx_result = extract(pptx, PPTX_TYPE)
    assert "Body" in pptx_result.text
    assert "Real note" in pptx_result.text
    assert "1" not in pptx_result.text.split("Real note")[-1]


def test_wt_text_extracts_across_attrs_and_multiple_runs():
    body = (
        b'<w:p><w:r><w:t xml:space="preserve">Hello </w:t></w:r>'
        b"<w:r><w:t>World</w:t></w:r></w:p>"
        b"<w:p><w:r><w:t></w:t></w:r></w:p>"
        b"<w:p><w:r><w:t>After empty</w:t></w:r></w:p>"
    )
    result = extract(_make_docx(body), DOCX_TYPE)
    assert "Hello  World" in result.text
    assert "After empty" in result.text


def test_wt_pstyle_heading_prefixes_and_non_heading():
    body = (
        b'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>H1</w:t></w:r></w:p>'
        b'<w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>H2</w:t></w:r></w:p>'
        b'<w:p><w:pPr><w:pStyle w:val="Heading3"/></w:pPr><w:r><w:t>H3</w:t></w:r></w:p>'
        b'<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr><w:r><w:t>Body</w:t></w:r></w:p>'
        b"<w:p><w:r><w:t>No style</w:t></w:r></w:p>"
    )
    result = extract(_make_docx(body), DOCX_TYPE)
    assert "# H1" in result.text
    assert "## H2" in result.text
    assert "### H3" in result.text
    assert "\nBody" in result.text or result.text.startswith("Body")
    assert "No style" in result.text


def test_drawing_text_extracts_multiple_runs_and_attrs():
    slide = (
        b"<p:sld><p:cSld><p:sp><p:txBody>"
        b'<a:p><a:r><a:t>Slide </a:t></a:r><a:r><a:t xml:space="preserve">Title</a:t></a:r></a:p>'
        b"<a:p><a:r><a:t>Second line</a:t></a:r></a:p>"
        b"</p:txBody></p:sp></p:cSld></p:sld>"
    )
    pptx = _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide,
        extra=[],
        main_path="ppt/slides/slide1.xml",
    )
    result = extract(pptx, PPTX_TYPE)
    assert "Slide  Title" in result.text
    assert "Second line" in result.text


def test_sldnum_placeholder_detected_with_attrs_and_not_false_positive():
    # sldNum where type appears before other quoted attrs (matches existing regex semantics).
    notes = (
        b"<p:notes><p:cSld><p:spTree>"
        b'<p:sp><p:nvSpPr><p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>'
        b"<p:txBody><a:p><a:t>9</a:t></a:p></p:txBody></p:sp>"
        b"</p:spTree></p:cSld></p:notes>"
    )
    result = extract(_pptx_one_slide_with_notes(notes), PPTX_TYPE)
    assert "[Notes]" not in result.text

    # A quoted attr before type means the existing pattern cannot cross the quote;
    # preserve that behavior (no false-positive drop).
    quoted_before = (
        b"<p:notes><p:cSld><p:spTree>"
        b'<p:sp><p:nvSpPr><p:nvPr><p:ph sz="quarter" type="sldNum" idx="10"/></p:nvPr></p:nvSpPr>'
        b"<p:txBody><a:p><a:t>9</a:t></a:p></p:txBody></p:sp>"
        b"</p:spTree></p:cSld></p:notes>"
    )
    result_q = extract(_pptx_one_slide_with_notes(quoted_before), PPTX_TYPE)
    assert "[Notes] 9" in result_q.text

    # not sldNum (body placeholder) must not be dropped
    notes_body = (
        b"<p:notes><p:cSld><p:spTree>"
        b'<p:sp><p:nvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        b"<p:txBody><a:p><a:t>Keep me</a:t></a:p></p:txBody></p:sp>"
        b"</p:spTree></p:cSld></p:notes>"
    )
    result2 = extract(_pptx_one_slide_with_notes(notes_body), PPTX_TYPE)
    assert "Keep me" in result2.text
