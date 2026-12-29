"""Office deadline seam tests: one frame-owned stop owner records flags and truncation."""

from __future__ import annotations

import io
import zipfile

import pytest

import crawlutron_extract.office as office
import crawlutron_extract.office_frame as office_frame
import crawlutron_extract.office_notes as office_notes
from crawlutron_extract import ExtractLimits, Quality, extract
from safe_url.safe_regex import RegexTimeout
from tests._clocks import stepped_clock
from tests._office_container_harnesses import (
    XLSX_TYPE,
    _make_docx,
    _make_xlsx,
)

_DOCX_FMT = "wordprocessingml.document"


def _run_frame(payload, limits, flags, read_members, now):
    """Run the public frame door with the docx format and the supplied reader/clock."""
    return office_frame.frame_office_container(payload, limits, flags, read_members, "docx", _DOCX_FMT, now)


def _assert_frame_deadline(result, text):
    """Assert the frame deadline flag, truncation, text and low quality."""
    assert result["quality_flags"] == ["office_deadline_exceeded"]
    assert result["truncated"] is True
    assert result["text"] == text
    assert result["_quality"] == "low"


def test_xlsx_shared_strings_stops_before_hostile_match(monkeypatch):
    """Hostile seam: deadline tick 16 crosses after sharedStrings read before its regex.
    Kills removing the post-DTD check (M17): the bounded match would raise instead."""
    shared = b"".join(b"<si><t>shared</t></si>" for _ in range(2000))
    sheet = b'<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    real = office.match_bounded
    seen: list[int] = []

    def hostile(*args, **kwargs):
        seen.append(1)
        raise RegexTimeout("hostile shared strings match")
        return real(*args, **kwargs)

    monkeypatch.setattr(office, "match_bounded", hostile)
    monkeypatch.setattr(office, "_now", stepped_clock([1000.0] * 15 + [2000.0] * 200))
    result = extract(_make_xlsx(shared, sheet), XLSX_TYPE, limits=ExtractLimits(deadline=1500.0))
    # DTD/ENTITY scan is linear (no regex, #2408), so no match_bounded call happens;
    # the deadline stop must still fire before the shared-strings regex.
    assert seen == []
    assert result.flags == ["office_deadline_exceeded"]
    assert result.text == ""
    assert result.truncated is True
    assert result.quality == Quality.LOW


@pytest.mark.parametrize(
    ("stop_after", "expected_calls"),
    [(1, 1), (2, 2)],
    ids=["early-before-inflate", "late-after-inflate"],
)
def test_read_zip_member_predicate_records_deadline_flag(stop_after, expected_calls):
    """MEMBER seam: pure predicate true early or late stops and records the flag itself.
    Kills dropping early note_deadline (X_ZIPMEMBER_EARLY) or post-inflate note_deadline."""
    payload = _make_docx()
    limits = ExtractLimits(deadline=1500.0)
    flags: list[str] = []
    calls: list[int] = []

    def hit() -> bool:
        calls.append(1)
        return len(calls) >= stop_after

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        result = office_frame.read_zip_member(zf, "word/document.xml", limits, {"used": 0}, flags, hit)
    assert result is None
    assert flags == ["office_deadline_exceeded"]
    assert len(calls) == expected_calls


def test_notes_member_name_pure_predicate_records_deadline_flag():
    """Seam: notes_member_name pure predicate true on first relation records the flag.
    Kills dropping the deadline note so a stop would look like a missing rels member."""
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
    """Seam: frame owns the stop built from a pure predicate and stops preflight first.
    Kills deriving the flag or truncated from mutated callback state instead."""
    limits = ExtractLimits(deadline=1500.0)
    flags: list[str] = []
    calls: list[int] = []

    def now() -> float:
        calls.append(1)
        return 2000.0

    def read_members(*args):
        raise AssertionError("reader ran after the frame preflight stopped")

    result = _run_frame(_make_docx(), limits, flags, read_members, now)
    _assert_frame_deadline(result, "")
    assert calls


def test_readers_use_the_frame_clock_not_the_module_seam(monkeypatch):
    """Controlled seam: real _docx_read must read frame now, not office._now.
    Kills the reader-global clock binding (mixed clock would flag while unspent)."""
    monkeypatch.setattr(office, "_now", lambda: 9999.0)
    result = _run_frame(_make_docx(), ExtractLimits(deadline=1500.0), [], office._docx_read, lambda: 1000.0)
    assert result["quality_flags"] == []
    assert result["truncated"] is False
    assert "Hello World" in result["text"]


def test_frame_late_pure_clock_marks_result_truncated():
    """Controlled seam: clock trips only after the stub reader returns.
    Kills passing False instead of the owner spent boolean to assembly."""
    late = {"on": False}

    def now() -> float:
        return 2000.0 if late["on"] else 1000.0

    def read_members(zf, flags, limits, budget, names, stop):
        late["on"] = True
        return "body"

    result = _run_frame(_make_docx(), ExtractLimits(deadline=1500.0), [], read_members, now)
    _assert_frame_deadline(result, "body")
