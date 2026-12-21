"""Office deadline seam tests: each chokepoint records the flag itself and stops
with the boolean deadline result, never inferred from flag membership.
"""

from __future__ import annotations

import io
import zipfile

import crawlutron_extract.office as office
import crawlutron_extract.office_frame as office_frame
import crawlutron_extract.office_notes as office_notes
from crawlutron_extract import ExtractLimits, Quality, extract
from tests._clocks import stepped_clock
from tests._office_container_harnesses import (
    XLSX_TYPE,
    _make_docx,
    _make_xlsx,
)


def test_xlsx_shared_strings_match_deadline_stops_before_sheets():
    """M17: after the shared-strings match the deadline check stops before sheet
    reading; a hostile shared-strings match that completes past the deadline yields
    office_deadline_exceeded LOW, not regex_capped FAILED or sheet text."""
    shared = b"".join(b"<si><t>shared</t></si>" for _ in range(2000))
    sheet = b'<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    result = extract(_make_xlsx(shared, sheet), XLSX_TYPE, limits=ExtractLimits(deadline=0.0))
    assert result.flags == ["office_deadline_exceeded"]
    assert result.text == ""
    assert result.truncated is True
    assert result.quality == Quality.LOW


def test_notes_text_spans_deadline_stops_mid_loop():
    """M9: the _notes_text span loop stops mid-loop on a deadline, returning the
    partial text with the flag instead of emitting every notes span."""
    notes_xml = b"<p:notes>" + b"<p:sp><p:txBody><a:t>note</a:t></p:txBody></p:sp>" * 5 + b"</p:notes>"
    limits = ExtractLimits(deadline=1500.0)
    flags: list[str] = []
    office._now = stepped_clock([1000.0] * 2 + [2000.0] * 20)
    result = office._notes_text(notes_xml, limits, flags)
    assert result == ""
    assert flags == ["office_deadline_exceeded"]


def test_read_zip_member_pure_predicate_records_deadline_flag():
    """MEMBER seam: read_zip_member records the flag itself for a pure predicate,
    so a deadline stop is distinct from a missing member (None, no flag)."""
    payload = _make_docx()
    zf = zipfile.ZipFile(io.BytesIO(payload))
    limits = ExtractLimits(deadline=1500.0)
    flags: list[str] = []
    calls: list[int] = []

    def hit() -> bool:
        calls.append(1)
        return len(calls) >= 2

    result = office_frame.read_zip_member(zf, "word/document.xml", limits, {"used": 0}, flags, hit)
    assert result is None
    assert flags == ["office_deadline_exceeded"]
    assert len(calls) == 2
    zf.close()


def test_notes_member_name_pure_predicate_records_deadline_flag():
    """notes_member_name records the flag itself for a pure predicate, so a
    deadline stop is distinct from a missing rels member (None, no flag)."""
    slide = "ppt/slides/slide1.xml"
    rels = (
        b'<Relationships><Relationship Type="http://x/notesSlide"'
        b' Target="../notesSlides/notesSlide1.xml"/></Relationships>'
    )
    read = {"ppt/slides/_rels/slide1.xml.rels": rels}.get
    flag_list: list[str] = []
    call_list: list[int] = []

    def hit_count() -> bool:
        call_list.append(1)
        return len(call_list) >= 1

    result = office_notes.notes_member_name(slide, read, flag_list, hit_count)
    assert result is None
    assert flag_list == ["office_deadline_exceeded"]
    assert call_list == [1]


def test_frame_office_container_records_deadline_flag_from_predicate():
    """P1-1: frame_office_container records the deadline flag from the boolean
    deadline_spent result; truncated derives from the boolean return."""
    payload = _make_docx()
    limits = ExtractLimits(deadline=1500.0)
    flags: list[str] = []
    calls: list[int] = []

    def now() -> float:
        calls.append(1)
        return 2000.0

    result = office_frame.frame_office_container(
        payload, limits, flags, office._docx_read, "docx", "wordprocessingml.document", now
    )
    assert result["quality_flags"] == ["office_deadline_exceeded"]
    assert result["truncated"] is True
    assert result["text"] == ""
    assert result["_quality"] == "low"
    assert len(calls) >= 1
