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
        extra=[("ppt/slides/notesSlide1-notes.xml", notes)],
        main_path="ppt/slides/slide1.xml",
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
