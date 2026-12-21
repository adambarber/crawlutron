"""Office extraction honors ExtractLimits.deadline across every reader loop."""

from __future__ import annotations

import io
import zipfile

import pytest

import crawlutron_extract.office as office
import crawlutron_extract.office_notes as office_notes
from crawlutron_extract import ExtractLimits, Quality, deadline, extract
from tests._clocks import arrange_clock, stepped_clock
from tests._office_container_harnesses import (
    DOCX_TYPE,
    EPUB_TYPE,
    PPTX_TYPE,
    XLSX_TYPE,
    _content_types_xml,
    _corrupt_member,
    _make_docx,
    _make_epub,
    _make_pptx,
    _make_xlsx,
    _make_zip,
)

FAMILIES = [
    (_make_docx(), DOCX_TYPE, "docx"),
    (_make_pptx(), PPTX_TYPE, "pptx"),
    (_make_xlsx(), XLSX_TYPE, "xlsx"),
    (_make_epub(), EPUB_TYPE, "epub"),
]

_TABLE_BODY = (
    b"<w:p><w:t>Intro</w:t></w:p>"
    b"<w:tbl><w:tr><w:tc><w:t>A1</w:t></w:tc><w:tc><w:t>B1</w:t></w:tc></w:tr>"
    b"<w:tr><w:tc><w:t>A2</w:t></w:tc></w:tr></w:tbl>"
    b"<w:tbl><w:tr><w:tc><w:t>T2</w:t></w:tc></w:tr></w:tbl>"
)


def _zip_members(members: list[tuple[str, bytes]]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in members:
            archive.writestr(name, content)
    return stream.getvalue()


def _pptx_two_slides() -> bytes:
    template = b"<p:sld><p:cSld><p:sp><a:t>{}</a:t></p:sp></p:cSld></p:sld>"
    members = [
        ("ppt/slides/slide1.xml", template.replace(b"{}", b"First")),
        ("ppt/slides/slide2.xml", template.replace(b"{}", b"Second")),
        ("ppt/notesSlides/notesSlide2.xml", b"<p:notes><a:t>Second notes</a:t></p:notes>"),
    ]
    overrides = [(b"/" + key.encode(), b"slide+xml") for key, _value in members]
    return _zip_members([("[Content_Types].xml", _content_types_xml(overrides)), *members])


def _pptx_with_two_notes_shapes() -> bytes:
    notes = (
        b"<p:notes><p:sp><p:txBody><a:t>Note one</a:t></p:txBody></p:sp>"
        b"<p:sp><p:txBody><a:t>Note two</a:t></p:txBody></p:sp></p:notes>"
    )
    slide = b"<p:sld><p:cSld><p:sp><a:t>Body</a:t></p:sp></p:cSld></p:sld>"
    return _zip_members(
        [
            ("[Content_Types].xml", _content_types_xml([(b"/ppt/slides/slide1.xml", b"slide+xml")])),
            ("ppt/slides/slide1.xml", slide),
            ("ppt/notesSlides/notesSlide1.xml", notes),
        ]
    )


def _xlsx_two_sheets() -> bytes:
    workbook = (
        b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b"<sheets><sheet name='S1' sheetId='1'/></sheets></workbook>"
    )

    def sheet(text: bytes) -> bytes:
        return (
            b'<worksheet><sheetData><row r="1"><c r="A1"><t>'
            + text
            + b"</t></c></row></sheetData></worksheet>"
        )

    overrides = [
        (b"/xl/workbook.xml", b"workbook+xml"),
        (b"/xl/worksheets/sheet1.xml", b"sheet+xml"),
        (b"/xl/worksheets/sheet2.xml", b"sheet+xml"),
    ]
    return _make_zip(
        _content_types_xml(overrides),
        b"",
        workbook,
        extra=[("xl/worksheets/sheet1.xml", sheet(b"One")), ("xl/worksheets/sheet2.xml", sheet(b"Two"))],
        main_path="xl/workbook.xml",
    )


def _epub_two_chapters(first: bytes = b"First chapter", second: bytes = b"Second chapter") -> bytes:
    container = b'<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
    opf = (
        b'<package><manifest><item id="c1" href="c1.xhtml"/>'
        b'<item id="c2" href="c2.xhtml"/></manifest>'
        b'<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>'
    )

    def chapter(text: bytes) -> bytes:
        return b"<html><body><p>" + text + b"</p></body></html>"

    return _zip_members(
        [
            ("mimetype", b"application/epub+zip"),
            ("META-INF/container.xml", container),
            ("OEBPS/content.opf", opf),
            ("OEBPS/c1.xhtml", chapter(first)),
            ("OEBPS/c2.xhtml", chapter(second)),
        ]
    )


def _extract_with_deadline(monkeypatch, payload, content_type, delta: float):
    state, clock = arrange_clock()
    monkeypatch.setattr(office, "_now", clock)
    return extract(payload, content_type, limits=ExtractLimits(deadline=state["now"] + delta))


def _assert_deadline_result(result, text: str) -> None:
    assert result.flags == ["office_deadline_exceeded"]
    assert result.text == text
    assert result.truncated is True
    assert result.quality == Quality.LOW


@pytest.mark.parametrize(("payload", "content_type", "container"), FAMILIES)
def test_an_expired_deadline_flags_each_office_family(payload, content_type, container, monkeypatch):
    result = _extract_with_deadline(monkeypatch, payload, content_type, -1.0)
    assert result.flags == ["office_deadline_exceeded"], container
    assert result.quality == Quality.LOW
    assert result.truncated is True
    assert result.metadata["container"] == container


@pytest.mark.parametrize(("payload", "content_type", "container"), FAMILIES)
def test_no_deadline_is_quiet_for_each_office_family(payload, content_type, container):
    result = extract(payload, content_type)
    assert result.flags == [], container
    assert result.truncated is False
    assert result.quality == Quality.MEDIUM


@pytest.mark.parametrize(("payload", "content_type", "container"), FAMILIES)
def test_a_future_deadline_is_quiet_for_each_office_family(payload, content_type, container, monkeypatch):
    result = _extract_with_deadline(monkeypatch, payload, content_type, 100.0)
    assert result.flags == [], container
    assert result.truncated is False


def test_a_deadline_never_reads_the_clock_when_none(monkeypatch):
    def explode() -> float:
        raise AssertionError("the clock was read with no deadline set")

    monkeypatch.setattr(office, "_now", explode)
    for payload, content_type, _container in FAMILIES:
        result = extract(payload, content_type)
        assert result.flags == []


def test_a_corrupt_member_is_never_masked_by_a_deadline(monkeypatch):
    payload = _corrupt_member(_make_docx(), "word/document.xml", "crc")
    result = _extract_with_deadline(monkeypatch, payload, DOCX_TYPE, 100.0)
    assert result.flags == ["corrupt_container"]
    assert result.quality == Quality.FAILED


def test_a_dtd_payload_is_never_masked_by_a_deadline(monkeypatch):
    body = b'<?xml version="1.0"?><!DOCTYPE foo><w:document><w:body/></w:document>'
    result = _extract_with_deadline(monkeypatch, _make_docx(body=body), DOCX_TYPE, 100.0)
    assert result.flags == ["xml_dtd_refused"]
    assert result.quality == Quality.FAILED


def test_a_pptx_slide_dtd_payload_is_refused():
    payload = _zip_members([("ppt/slides/slide1.xml", b"<!DOCTYPE foo><p:sld/>")])
    result = extract(payload, PPTX_TYPE)
    assert result.flags == ["xml_dtd_refused"]
    assert result.quality == Quality.FAILED


def test_a_pptx_notes_dtd_payload_is_refused():
    members = [
        ("ppt/slides/slide1.xml", b"<p:sld><p:cSld><p:sp><a:t>Body</a:t></p:sp></p:cSld></p:sld>"),
        ("ppt/notesSlides/notesSlide1.xml", b"<!DOCTYPE foo><p:notes/>"),
    ]
    result = extract(_zip_members(members), PPTX_TYPE)
    assert result.flags == ["xml_dtd_refused"]
    assert result.quality == Quality.FAILED


def test_an_epub_chapter_dtd_payload_is_refused():
    payload = _epub_two_chapters(first=b"<!DOCTYPE foo>")
    result = extract(payload, EPUB_TYPE)
    assert result.flags == ["xml_dtd_refused"]
    assert result.quality == Quality.FAILED


def test_the_dtd_scan_routes_through_match_bounded_for_both_patterns(monkeypatch):
    """Seam: spy office.match_bounded while public extract refuses DOCTYPE and ENTITY.
    Kills replacing the bounded door with an unbounded search in the DTD scan."""
    seen = []
    real = office.match_bounded

    def spy(pattern, *args, **kwargs):
        seen.append(pattern)
        return real(pattern, *args, **kwargs)

    monkeypatch.setattr(office, "match_bounded", spy)
    doctype = extract(_make_docx(body=b"<!DOCTYPE foo><w:document/>"), DOCX_TYPE)
    assert doctype.flags == ["xml_dtd_refused"]
    assert doctype.quality == Quality.FAILED
    assert len(seen) == 1
    entity = extract(_make_docx(body=b"<!ENTITY e 'x'><w:document/>"), DOCX_TYPE)
    assert entity.flags == ["xml_dtd_refused"]
    assert entity.quality == Quality.FAILED
    assert len(seen) == 3


def test_a_deadline_hit_preserves_partial_text_and_truncates(monkeypatch):
    body = b"<w:p><w:t>kept</w:t></w:p><w:p><w:t>dropped</w:t></w:p>"
    payload = _make_docx(body=body)
    monkeypatch.setattr(office, "_now", stepped_clock([1000.0] * 15 + [2000.0] * 20))
    result = extract(payload, DOCX_TYPE, limits=ExtractLimits(deadline=1500.0))
    _assert_deadline_result(result, "kept")


def test_the_deadline_flag_is_reported_once(monkeypatch):
    result = _extract_with_deadline(monkeypatch, _make_docx(), DOCX_TYPE, -1.0)
    assert result.flags.count("office_deadline_exceeded") == 1


@pytest.mark.parametrize(
    ("content", "stop_after"),
    [
        (b'<?xml version="1.0"?><p>hello</p>', 2),
        (b"<p>hello</p>", 5),
    ],
    ids=["between-substitutions", "after-last-substitution"],
)
def test_strip_tags_stops_on_the_callback_at_each_boundary(content, stop_after):
    """Seam: _strip_tags callback true on call N.
    Kills dropping the pre-substitution or post-loop check that returns empty."""
    calls = []

    def hit() -> bool:
        calls.append(1)
        return len(calls) >= stop_after

    assert office._strip_tags(content, hit) == ""
    assert len(calls) == stop_after


def test_complete_spans_stops_between_spans_through_the_callback():
    """Seam: _complete_spans callback stops before yielding the second span.
    Kills dropping the per-span pre-check in the bounded span walk."""
    seen = office._complete_spans("<w:p>a</w:p><w:p>b</w:p>", "w:p", deadline_hit=lambda: False)
    assert [span for _start, _end, span in seen] == ["<w:p>a</w:p>", "<w:p>b</w:p>"]
    calls = []

    def hit() -> bool:
        calls.append(1)
        return len(calls) >= 2

    stopped = list(office._complete_spans("<w:p>a</w:p><w:p>b</w:p>", "w:p", deadline_hit=hit))
    assert [span for _start, _end, span in stopped] == ["<w:p>a</w:p>"]


def test_office_notes_relationship_scan_honors_the_deadline_callback():
    slide = "ppt/slides/slide1.xml"
    rels = (
        b'<Relationships><Relationship Type="http://x/notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
        b'<Relationship Type="http://x/notesSlide" Target="../notesSlides/notesSlide2.xml"/></Relationships>'
    )
    read = {"ppt/slides/_rels/slide1.xml.rels": rels}.get
    assert office_notes.notes_member_name(slide, read, [], lambda: False) == "ppt/notesSlides/notesSlide1.xml"
    flags_seen: list[str] = []
    calls_seen: list[int] = []

    def hit_seen() -> bool:
        calls_seen.append(1)
        return len(calls_seen) >= 1

    assert office_notes.notes_member_name(slide, read, flags_seen, hit_seen) is None
    assert flags_seen == ["office_deadline_exceeded"]
    assert calls_seen == [1]


def _extract_at_tick(monkeypatch, payload, content_type, tick):
    readings = [1000.0] * (tick - 1) + [2000.0] * 200
    monkeypatch.setattr(office, "_now", stepped_clock(readings))
    return extract(payload, content_type, limits=ExtractLimits(deadline=1500.0))


_DOCX_TICKS_AND_TEXTS = [
    (16, ""),
    (20, "Intro"),
    (30, "Intro\n[Table] A1 | B1"),
    (43, "Intro\n[Table] A1 | B1 || A2\n[Table] T2"),
]


@pytest.mark.parametrize(("tick", "text"), _DOCX_TICKS_AND_TEXTS)
def test_docx_reader_boundaries_stop_at_each_loop(monkeypatch, tick, text):
    result = _extract_at_tick(monkeypatch, _make_docx(body=_TABLE_BODY), DOCX_TYPE, tick)
    _assert_deadline_result(result, text)


_PPTX_TICKS_AND_TEXTS = [
    (17, ""),
    (25, "[Slide 1]\nFirst"),
    (31, "[Slide 1]\nFirst"),
    (38, "[Slide 1]\nFirst\n[Slide 2]\nSecond\n[Notes] Second notes"),
]

_XLSX_TICKS_AND_TEXTS = [
    (18, ""),
    (26, "One"),
    (37, "One Two"),
]


@pytest.mark.parametrize(("tick", "text"), _PPTX_TICKS_AND_TEXTS)
def test_pptx_reader_boundaries_stop_at_each_loop(monkeypatch, tick, text):
    result = _extract_at_tick(monkeypatch, _pptx_two_slides(), PPTX_TYPE, tick)
    _assert_deadline_result(result, text)


def test_pptx_notes_read_deadline_discards_partial_slide(monkeypatch):
    """Controlled seam: read_zip_member marks the clock spent on slide 2 notes read.
    Kills removing the post-slide stop (M24) that discards the partial slide."""
    state = {"spent": False}
    real = office.read_zip_member

    def mark_notes(zf, name, *args, **kwargs):
        if name.endswith("notesSlide2.xml"):
            state["spent"] = True
        return real(zf, name, *args, **kwargs)

    monkeypatch.setattr(office, "read_zip_member", mark_notes)
    monkeypatch.setattr(office, "_now", lambda: 2000.0 if state["spent"] else 1000.0)
    result = extract(_pptx_two_slides(), PPTX_TYPE, limits=ExtractLimits(deadline=1500.0))
    _assert_deadline_result(result, "[Slide 1]\nFirst")


@pytest.mark.parametrize(("tick", "text"), _XLSX_TICKS_AND_TEXTS)
def test_xlsx_reader_boundaries_stop_at_each_loop(monkeypatch, tick, text):
    result = _extract_at_tick(monkeypatch, _xlsx_two_sheets(), XLSX_TYPE, tick)
    _assert_deadline_result(result, text)


@pytest.mark.parametrize(
    ("tick", "text"),
    [
        (17, ""),
        (20, ""),
        (35, "First chapter"),
        (45, "First chapter Second chapter"),
    ],
)
def test_epub_reader_boundaries_stop_at_each_loop(monkeypatch, tick, text):
    result = _extract_at_tick(monkeypatch, _epub_two_chapters(), EPUB_TYPE, tick)
    _assert_deadline_result(result, text)


def test_every_office_checkpoint_stops_with_the_deadline_flag(monkeypatch):
    sst = b"<sst><si><t>Shared</t></si></sst>"
    sheet = b'<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    fixtures = [
        (_make_docx(body=_TABLE_BODY), DOCX_TYPE),
        (_pptx_two_slides(), PPTX_TYPE),
        (_pptx_with_two_notes_shapes(), PPTX_TYPE),
        (_xlsx_two_sheets(), XLSX_TYPE),
        (_make_xlsx(sst, sheet), XLSX_TYPE),
        (_epub_two_chapters(), EPUB_TYPE),
    ]
    for payload, content_type in fixtures:
        for tick in range(1, 200):
            result = _extract_at_tick(monkeypatch, payload, content_type, tick)
            if result.flags == []:
                # Extraction completed before the deadline fired: full text, no flag.
                assert result.truncated is False
                break
            assert result.flags == ["office_deadline_exceeded"]
            assert result.truncated is True
            assert result.quality == Quality.LOW
        else:
            raise AssertionError(f"{content_type}: deadline checkpoints did not terminate")


def test_member_damage_omits_lzma_when_the_codec_is_missing(monkeypatch):
    """Seam: sys.modules lzma blocked while probing member codec damage.
    Kills dropping the ImportError guard in _member_damage."""
    import sys

    from crawlutron_extract import office_frame

    monkeypatch.setitem(sys.modules, "lzma", None)
    damage = office_frame._member_damage()
    assert zipfile.ZIP_LZMA not in damage
    assert damage[zipfile.ZIP_DEFLATED] == office_frame.ZLIB_DAMAGE_ERRORS


def test_a_frame_name_loop_stop_precedes_duplicate_detection(monkeypatch):
    import warnings

    document = b"<w:document><w:body><w:p><w:t>x</w:t></w:p></w:body></w:document>"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        payload = _zip_members([("word/document.xml", document), ("word/document.xml", document)])
    result = _extract_at_tick(monkeypatch, payload, DOCX_TYPE, 2)
    _assert_deadline_result(result, "")


def test_a_deadline_after_members_keeps_text_and_marks_truncated(monkeypatch):
    result = _extract_at_tick(monkeypatch, _make_docx(), DOCX_TYPE, 32)
    assert result.flags == ["office_deadline_exceeded"]
    assert "Hello World" in result.text
    assert result.truncated is True
    assert result.quality == Quality.LOW


def test_deadline_owner_short_circuits_none_and_notes_once():
    def explode() -> float:
        raise AssertionError("clock read with no deadline")

    assert deadline.deadline_spent(ExtractLimits(), explode) is False
    flags: list[str] = []
    deadline.note_deadline(flags, deadline.OFFICE_DEADLINE_FLAG)
    deadline.note_deadline(flags, deadline.OFFICE_DEADLINE_FLAG)
    assert flags == ["office_deadline_exceeded"]
    assert deadline.deadline_spent(ExtractLimits(deadline=10.0), lambda: 10.0) is True
    assert deadline.deadline_spent(ExtractLimits(deadline=10.0), lambda: 9.99) is False
