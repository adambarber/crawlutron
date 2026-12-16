"""Office text extraction: stripped output is exact, through the function and the doors.

The regex/scan bounds live beside this module; both share one counted-work instrument.
"""

from __future__ import annotations

import io
import zipfile

import pytest

import crawlutron_extract.office as office
from crawlutron_extract import Quality, extract
from tests._office_container_harnesses import EPUB_TYPE, PPTX_TYPE, _content_types_xml, _make_zip
from tests._office_cost import assert_completes

#: Stripped text is exact. Five settled shapes plus the ``<``-in-comment rows the
#: bracket class broke: the comment survives because ``[^<>]`` stops at the ``<``.
STRIP_GOLDEN: dict[str, tuple[bytes, str]] = {
    "declaration": (b'<?xml version="1.0"?>hello', "hello"),
    "processing instruction": (b"<?pi a?>hello", "hello"),
    "comment": (b"<!-- note -->hello", "hello"),
    "tag": (b"<w:br/>hello", "hello"),
    "whitespace": (b"  hello \n  world  ", "hello world"),
    "comment with an angle bracket": (b"<!-- a <2003 -->hello", "hello"),
    "processing instruction with an angle bracket": (b"<?pi a <2003 ?>hello", "hello"),
}

#: Constructs repeated in one document: one ``count=1`` substitution left the rest behind.
COMPLETE_STRIP: dict[str, tuple[bytes, str]] = {
    "two wrapper levels": (b"<body><p>Chapter 1 text</p></body></html>", "Chapter 1 text"),
    "two sibling paragraphs": (b"<p>First para</p><p>Second para</p>", "First para Second para"),
    "two comments with angle brackets": (b"<!-- a <2003 -->x<!-- b <2004 -->y", "x y"),
    "two processing instructions": (b"<?pi a <2003 ?>x<?pi b <2004 ?>y", "x y"),
}

#: Malformed: a comment cannot nest, so the first close ends it and the inner body is gone.
NESTED_COMMENT_LEAK: tuple[bytes, str] = (b"<!-- a <!-- b -->hello", "<!-- a hello")

#: Strip floods: each construct repeated with no terminator anywhere in the input.
STRIP_FLOOD: dict[str, tuple[str, int]] = {
    "_TAG_RE": ("<", 150_000),
    "_COMMENT_RE": ("<!--", 150_000),
    "_PI_RE": ("<?", 150_000),
    "_XML_DECL_RE": ("<?xml", 150_000),
}


@pytest.mark.parametrize("name", sorted(STRIP_GOLDEN))
def test_each_strip_case_matches_its_golden(name):
    """Stripped text is exact: a class that stops at ``<`` leaks the comment body."""
    sample, expected = STRIP_GOLDEN[name]
    assert office._strip_tags(sample) == expected


@pytest.mark.parametrize("name", sorted(COMPLETE_STRIP))
def test_every_repeated_construct_is_stripped_not_just_the_first(name):
    """A real document holds many tags; ``count=1`` left every later one in the text."""
    sample, expected = COMPLETE_STRIP[name]
    assert office._strip_tags(sample) == expected


def test_a_nested_comment_opener_leaves_its_opener_but_not_the_inner_body():
    """Pins the bounded fallback: nesting is malformed, so the scan ends at the first close."""
    sample, expected = NESTED_COMMENT_LEAK
    assert office._strip_tags(sample) == expected


@pytest.mark.parametrize("name", sorted(STRIP_FLOOD))
def test_stripping_every_occurrence_completes_on_an_unterminated_flood(name):
    """A ``count=0`` substitution must not rescan the tail: it must finish, not truncate."""
    unit, size = STRIP_FLOOD[name]
    flood = (unit * size).encode()
    assert_completes(lambda: office._strip_tags(flood), f"strip {name}")
    assert office._strip_tags(flood) == unit * size, f"strip {name}: the unterminated head was altered"


def _make_pptx_with_notes(notes: bytes) -> bytes:
    """A minimal PPTX whose one slide is empty and whose notes hold ``notes``."""
    slide = b"<p:sld><p:cSld><p:sp><a:t>Slide Title</a:t></p:sp></p:cSld></p:sld>"
    return _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide,
        extra=[("ppt/notesSlides/notesSlide1.xml", notes)],
        main_path="ppt/slides/slide1.xml",
    )


def _pptx_with_slides(slides: list[tuple[str, str | None]]) -> bytes:
    """Build slides with optional real OPC speaker notes at ppt/notesSlides."""
    overrides = []
    extras: list[tuple[str, bytes]] = []
    main_xml = b""
    for index, (body, notes) in enumerate(slides, start=1):
        slide_path = f"ppt/slides/slide{index}.xml"
        overrides.append((b"/" + slide_path.encode(), b"slide+xml"))
        if body:
            slide_xml = f"<p:sld><p:cSld><p:sp><a:t>{body}</a:t></p:sp></p:cSld></p:sld>".encode()
        else:
            slide_xml = b"<p:sld><p:cSld/></p:sld>"
        if index == 1:
            main_xml = slide_xml
        else:
            extras.append((slide_path, slide_xml))
        if notes is not None:
            notes_xml = (
                '<?xml version="1.0"?><p:notes xmlns:a="http://schemas.openxmlformats.org/'
                f'drawingml/2006/main"><a:t>{notes}</a:t></p:notes>'
            ).encode()
            extras.append((f"ppt/notesSlides/notesSlide{index}.xml", notes_xml))
    return _make_zip(
        _content_types_xml(overrides), b"", main_xml, extra=extras, main_path="ppt/slides/slide1.xml"
    )


def test_real_layout_notes_are_attributed_to_their_slide():
    """Kills the wrong-path mutant and the mutant that attaches notes to slide 1."""
    pptx = _pptx_with_slides([("First body", None), ("Second body", "Notes on second")])
    result = extract(pptx, PPTX_TYPE)
    assert result.text == ("[Slide 1]\nFirst body\n[Slide 2]\nSecond body\n[Notes] Notes on second")


def test_a_notes_only_slide_with_an_empty_body_still_extracts_its_notes():
    """Kills the mutant that only opens the notes member when the slide has body text."""
    result = extract(_pptx_with_slides([("", "Only notes")]), PPTX_TYPE)
    assert result.text == "[Slide 1]\n[Notes] Only notes"


def test_a_slide_without_a_notes_member_emits_no_notes_marker():
    """Kills the mutant that reports the slide body itself as notes."""
    result = extract(_pptx_with_slides([("Body only", None)]), PPTX_TYPE)
    assert result.text == "[Slide 1]\nBody only"


def test_empty_notes_emit_no_notes_marker():
    """Kills the mutant that emits an empty [Notes] line."""
    result = extract(_pptx_with_slides([("Body", "")]), PPTX_TYPE)
    assert result.text == "[Slide 1]\nBody"


def test_the_old_wrong_notes_path_is_ignored():
    """Kills the mutant that keeps reading the non-existent ppt/slides/notesSlide path."""
    slide = b"<p:sld><p:cSld><p:sp><a:t>Body</a:t></p:sp></p:cSld></p:sld>"
    legacy_notes = b'<?xml version="1.0"?><p:notes><a:t>Legacy notes</a:t></p:notes>'
    pptx = _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide,
        extra=[("ppt/slides/notesSlide1-notes.xml", legacy_notes)],
        main_path="ppt/slides/slide1.xml",
    )
    result = extract(pptx, PPTX_TYPE)
    assert result.text == "[Slide 1]\nBody"


def _notes_xml(body: str) -> bytes:
    """A PowerPoint-shaped notes slide with a body placeholder and a sldNum field."""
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


def _pptx_one_slide_with_notes(notes_xml: bytes) -> bytes:
    slide = b"<p:sld><p:cSld><p:sp><a:t>Body</a:t></p:sp></p:cSld></p:sld>"
    return _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide,
        extra=[("ppt/notesSlides/notesSlide1.xml", notes_xml)],
        main_path="ppt/slides/slide1.xml",
    )


def test_a_notes_slide_with_only_the_slide_number_placeholder_emits_no_notes():
    """Kills the mutant that reports the sldNum field's digit as speaker notes."""
    result = extract(_pptx_one_slide_with_notes(_notes_xml("")), PPTX_TYPE)
    assert result.text == "[Slide 1]\nBody"


def test_a_real_notes_body_extracts_while_the_slide_number_is_dropped():
    """Kills the mutant that drops the whole notes shape instead of only sldNum."""
    result = extract(_pptx_one_slide_with_notes(_notes_xml("Real note")), PPTX_TYPE)
    assert result.text == "[Slide 1]\nBody\n[Notes] Real note"


def test_notes_are_attributed_through_the_slide_opc_relationship():
    """Kills the stem-matching mutant on a deck whose notes are reordered."""
    slide1 = b"<p:sld><p:cSld><p:sp><a:t>First body</a:t></p:sp></p:cSld></p:sld>"
    slide2 = b"<p:sld><p:cSld><p:sp><a:t>Second body</a:t></p:sp></p:cSld></p:sld>"

    def rels(notes_index: int) -> bytes:
        return (
            '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
            'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" '
            f'Target="../notesSlides/notesSlide{notes_index}.xml"/></Relationships>'
        ).encode()

    notes1 = b'<?xml version="1.0"?><p:notes><a:t>Notes for second</a:t></p:notes>'
    notes2 = b'<?xml version="1.0"?><p:notes><a:t>Notes for first</a:t></p:notes>'
    pptx = _make_zip(
        _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")]),
        b"",
        slide1,
        extra=[
            ("ppt/slides/slide2.xml", slide2),
            ("ppt/slides/_rels/slide1.xml.rels", rels(2)),
            ("ppt/slides/_rels/slide2.xml.rels", rels(1)),
            ("ppt/notesSlides/notesSlide1.xml", notes1),
            ("ppt/notesSlides/notesSlide2.xml", notes2),
        ],
        main_path="ppt/slides/slide1.xml",
    )
    result = extract(pptx, PPTX_TYPE)
    assert result.text == (
        "[Slide 1]\nFirst body\n[Notes] Notes for first\n[Slide 2]\nSecond body\n[Notes] Notes for second"
    )


@pytest.mark.parametrize("name", sorted(STRIP_GOLDEN))
def test_each_strip_golden_reaches_the_notes_door(name):
    """The product door, not just the pattern: the note text must match the golden."""
    notes, expected = STRIP_GOLDEN[name]
    result = extract(_make_pptx_with_notes(notes), PPTX_TYPE)
    assert f"[Notes] {expected}" in result.text


@pytest.mark.parametrize("name", sorted(COMPLETE_STRIP))
def test_every_repeated_construct_reaches_the_notes_door(name):
    """The notes door must strip all of a construct, not only the first occurrence."""
    notes, expected = COMPLETE_STRIP[name]
    result = extract(_make_pptx_with_notes(notes), PPTX_TYPE)
    assert result.text.endswith(f"[Notes] {expected}")


def test_a_namespaced_rootfile_still_names_the_opf_package():
    """The container namespace prefix is legal; anchoring on ``<`` broke this input."""
    result = extract(_make_namespaced_epub(), EPUB_TYPE)
    assert result.quality != Quality.FAILED
    assert "Chapter 1 text" in result.text


def test_an_epub_chapter_with_two_wrapper_levels_is_stripped_completely():
    """Both ``_strip_tags`` callers need every tag gone, not only the first."""
    result = extract(_make_namespaced_epub(b"<body><p>Chapter 1 text</p></body></html>"), EPUB_TYPE)
    assert result.text == "Chapter 1 text"


def _make_namespaced_epub(chapter: bytes = b"<body><p>Chapter 1 text</p></body></html>") -> bytes:
    """An EPUB whose container.xml declares its rootfile with an ``opf:`` prefix."""
    container = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
        b' xmlns:opf="http://www.idpf.org/2007/opf"><rootfiles>'
        b'<opf:rootfile full-path="OEBPS/content.opf"'
        b' media-type="application/oebps-package+xml"/></rootfiles></container>'
    )
    opf = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><manifest>'
        b'<item id="chap1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>'
        b'</manifest><spine><itemref idref="chap1"/></spine></package>'
    )
    chapter_doc = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml">' + chapter + b"</html>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", b"application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        archive.writestr("OEBPS/chapter1.xhtml", chapter_doc)
    return buffer.getvalue()
