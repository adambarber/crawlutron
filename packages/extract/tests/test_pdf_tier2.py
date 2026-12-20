"""PDF tier-2 (pdfminer.six fallback) behavior through the public extract door."""

from __future__ import annotations

import pytest
from pdfminer.converter import PDFPageAggregator
from pdfminer.pdfcolor import PDFColorSpace
from pdfminer.pdfdevice import PDFTextSeq
from pdfminer.pdfinterp import PDFGraphicState, PDFTextState
from pdfminer.pdfpage import PDFPage

import crawlutron_extract.pdf_pass as pdf_pass
import crawlutron_extract.pdf_tables as pdf_tables
from crawlutron_extract import ExtractLimits, Quality, extract
from tests._clocks import advance_clock, arrange_clock

LIMITS = ExtractLimits()


def _pdf(name: str) -> bytes:
    with open(f"packages/extract/tests/fixtures/{name}", "rb") as fh:
        return fh.read()


def _assert_below_floor(result) -> None:
    """Tier-1 result kept: low quality, empty text, partial flag, no tier-2."""
    assert result.quality == Quality.LOW
    assert result.text == ""
    assert "pdf_encoding_partial" in result.flags
    assert "pdf_tier2" not in result.flags


def test_pdf_tier2_capped_rescue_reports_truncation(monkeypatch):
    """A capped tier-2 rescue with text keeps the page verdict, not just the flag."""
    monkeypatch.setattr(pdf_pass, "_page_layouts", lambda *a, **k: iter([object(), object()]))
    monkeypatch.setattr(pdf_pass, "_tier2_page", lambda page, cap: ("readable page text", [], False, False))
    result = extract(_pdf("jo.pdf"), "application/pdf", limits=ExtractLimits(max_pdf_pages=1))
    assert result.truncated is True
    assert "pdf_pages_capped" in result.flags
    assert result.quality != Quality.LOW


def test_pdf_tier2_rescues_subset_font():
    """jo.pdf has no usable tier-1 text; tier-2 recovers the CJK content."""
    result = extract(_pdf("jo.pdf"), "application/pdf", limits=LIMITS)
    assert result.quality != Quality.LOW
    assert result.text
    assert "み" in result.text
    assert "pdf_tier2" in result.flags


def test_pdf_tier2_corrupt_stream_recovers_text():
    """A corrupt stream keeps tier-1 below the floor; tier-2 recovers Zen text."""
    result = extract(_pdf("zen_of_python_corrupted.pdf"), "application/pdf", limits=LIMITS)
    assert result.quality != Quality.LOW
    assert "Beautiful is better than" in result.text
    assert "pdf_tier2" in result.flags


def test_pdf_tier2_no_text_page_stays_low():
    """A page with no recoverable text stays low and emits nothing garbled."""
    result = extract(_pdf("simple2.pdf"), "application/pdf", limits=LIMITS)
    _assert_below_floor(result)


def test_pdf_tier2_total_failure_keeps_tier1():
    """When pdfminer cannot parse the input at all, tier-1 result is kept."""
    result = extract(b"this is not a pdf at all", "application/pdf", limits=LIMITS)
    _assert_below_floor(result)


def test_pdf_table_reconstruction_emits_gfm():
    """Tier-2 reconstructs the table as GFM rows; cell text survives."""
    result = extract(_pdf("sample_table.pdf"), "application/pdf", limits=LIMITS)
    assert "pdf_tier2" in result.flags
    assert "|" in result.text
    for cell in ("Name", "Salary", "Alice", "Engineering"):
        assert cell in result.text


def test_pdf_table_degraded_sets_flag_without_garbled_output():
    """Misaligned columns cannot form a grid: degraded flag, no GFM table."""
    result = extract(_pdf("degraded_table.pdf"), "application/pdf", limits=LIMITS)
    assert "pdf_table_degraded" in result.flags
    assert "pdf_tier2" in result.flags
    assert "|" not in result.text
    assert result.quality != Quality.LOW


def _blank_pdf(page_count: int) -> bytes:
    """A structurally valid PDF whose pages carry no content: tier 1 finds no streams."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    kids: list[int] = []
    for _ in range(page_count):
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] >>")
        kids.append(len(objects))
    refs = b" ".join(b"%d 0 R" % kid for kid in kids)
    objects[1] = b"<< /Type /Pages /Kids [" + refs + b"] /Count %d >>" % page_count
    body = b"%PDF-1.4\n" + b"".join(
        b"%d 0 obj\n" % index + obj + b"\nendobj\n" for index, obj in enumerate(objects, start=1)
    )
    return body + b"trailer\n<< /Root 1 0 R /Size %d >>\nstartxref\n0\n%%%%EOF\n" % (len(objects) + 1)


def test_pdf_tier2_analyses_at_most_the_page_cap(monkeypatch):
    """Tier 2 analyses exactly max_pdf_pages pages: the ceiling bounds layout work."""
    analysed: list = []
    real = pdf_pass._tier2_page

    def counting(page, cap):
        analysed.append(page)
        return real(page, cap)

    monkeypatch.setattr(pdf_pass, "_tier2_page", counting)
    limits = ExtractLimits(max_pdf_pages=3)
    result = extract(_blank_pdf(7), "application/pdf", limits=limits)
    assert len(analysed) == 3
    assert result.truncated is True
    assert "pdf_pages_capped" in result.flags


def test_pdf_tier2_rescue_owns_the_page_verdict_over_tier1_streams():
    """jo.pdf is one page: tier-1 stream surplus is not page truncation.

    Tier 1 caps streams, so its flag counts streams; tier 2 read the whole
    one-page document, so its verdict wins and quality may honestly be high.
    """
    result = extract(_pdf("jo.pdf"), "application/pdf", limits=ExtractLimits(max_pdf_pages=1))
    assert "pdf_tier2" in result.flags
    assert result.truncated is False
    assert "pdf_pages_capped" not in result.flags
    assert result.quality == Quality.HIGH
    assert "み" in result.text


def test_pdf_tier2_at_page_cap_is_not_flagged():
    """A document exactly at the ceiling keeps every page: no off-by-one on tier 2."""
    limits = ExtractLimits(max_pdf_pages=2)
    result = extract(_blank_pdf(2), "application/pdf", limits=limits)
    assert result.truncated is False
    assert "pdf_pages_capped" not in result.flags


def test_pdf_tier2_text_cap_is_flagged(monkeypatch):
    """Tier-2 text over max_text_chars is truncated, flagged, and reported truncated."""
    monkeypatch.setattr(pdf_pass, "_page_layouts", lambda *a, **k: iter([object()]))
    monkeypatch.setattr(pdf_pass, "_tier2_page", lambda page, cap: ("z" * 400, [], False, False))
    result = extract(_blank_pdf(1), "application/pdf", limits=ExtractLimits(max_text_chars=100))
    assert len(result.text) == 100
    assert "text_capped" in result.flags
    assert result.truncated is True


class _Char:
    """Stand-in LTChar: the collector reads x0, y0 and get_text()."""

    def __init__(self, x0: float, y0: float, text: str) -> None:
        self.x0 = x0
        self.y0 = y0
        self.text = text

    def get_text(self) -> str:
        return self.text


def _page(chars: list) -> object:
    """A page-shaped object whose ``_objs`` the char collector walks."""
    page = type("Page", (), {})()
    page._objs = list(chars)
    return page


def _tier2_page_text(monkeypatch, count: int) -> tuple[str, bool]:
    monkeypatch.setattr(pdf_pass, "LTChar", _Char)
    chars = [_Char(float(index), 100.0, "x") for index in range(count)]
    text, _tables, _degraded, capped = pdf_pass._tier2_page(_page(chars), 5)
    return text, capped


def test_tier2_page_char_cap_trims_the_sentinel_char(monkeypatch):
    """A page over max_pdf_page_chars emits exactly the cap: the sentinel is dropped."""
    text, capped = _tier2_page_text(monkeypatch, 9)
    assert capped is True
    assert text == "xxxxx"


def test_tier2_page_at_the_char_cap_keeps_every_char(monkeypatch):
    """A page exactly at max_pdf_page_chars is not flagged and loses nothing."""
    text, capped = _tier2_page_text(monkeypatch, 5)
    assert capped is False
    assert text == "xxxxx"


def _reference_rows(chars: list) -> dict[float, list]:
    """The first-match scan over every row that the linear grouping must reproduce."""
    rows: dict[float, list] = {}
    for x, y, ch in chars:
        for key in rows:
            if abs(key - y) <= pdf_tables._ROW_Y_TOLERANCE:
                rows[key].append((x, ch))
                break
        else:
            rows[y] = [(x, ch)]
    return rows


def test_row_grouping_matches_first_match_row_semantics():
    """Grouping is identical to a scan over every row, tolerance ties included."""
    chars = [
        (0.0, 100.0, "a"),
        (1.0, 99.0, "b"),  # joins the 100.0 row, 1pt away
        (2.0, 97.0, "c"),  # joins the 100.0 row at exactly the tolerance
        (3.0, 96.9, "d"),  # new row: 3.1pt from the 100.0 key
        (4.0, 200.0, "e"),
        (5.0, 203.0, "f"),  # joins the 200.0 row at exactly the tolerance
        (6.0, 106.0, "g"),  # new row, 6pt from 100.0
        (7.0, 103.0, "h"),  # 3pt from both rows: the earlier 100.0 row wins
        (8.0, -10.0, "i"),
        (9.0, -10.0, "j"),  # repeats a key exactly
    ]
    assert pdf_tables._group_chars_into_rows(chars) == _reference_rows(chars)


def test_row_grouping_reads_a_bounded_number_of_rows_per_char(monkeypatch):
    """Three 6pt y-bins hold at most two keys each: six reads per char.

    The fixture crowds every bin, so the linear door is what bounds the count.
    """
    probes = 0
    real = pdf_tables._row_matches

    def counting(y: float, key: float) -> bool:
        nonlocal probes
        probes += 1
        return real(y, key)

    monkeypatch.setattr(pdf_tables, "_row_matches", counting)
    # 37 distinct y values 3.5pt apart: two keys per 6pt bin, every bin crowded.
    chars = [(float(index % 8), round(3.5 * (index % 37), 1), "x") for index in range(400)]
    rows = pdf_tables._group_chars_into_rows(chars)
    keys_per_bin = int(pdf_tables._ROW_BIN // pdf_tables._ROW_Y_TOLERANCE)
    assert len(rows) == 37
    assert probes <= 3 * keys_per_bin * len(chars)
    assert probes > 3 * len(chars)


def test_pdf_tier2_is_not_launched_past_the_deadline(monkeypatch):
    """A spent deadline before the rescue: tier 2 never starts, and the stop is flagged."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    launched: list[tuple[object, ...]] = []
    pages = iter([object()])

    def launching(*args: object, **kwargs: object) -> object:
        launched.append(args)
        return pages

    monkeypatch.setattr(pdf_pass, "_page_layouts", launching)
    result = extract(b"no streams here", "application/pdf", limits=ExtractLimits(deadline=state["now"] - 1.0))
    assert launched == [], "tier 2 was launched past the deadline"
    assert "pdf_deadline_exceeded" in result.flags
    assert result.truncated is True


def test_pdf_tier2_page_walk_stops_past_the_deadline(monkeypatch):
    """The walk stops between pulls: the page after the deadline is never walked."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    pulled: list[int] = []

    def pages_advancing():
        for index in range(3):
            pulled.append(index)
            yield object()
            advance_clock(state, 100.0)

    monkeypatch.setattr(pdf_pass, "_page_layouts", lambda *a, **k: pages_advancing())
    result = extract(_blank_pdf(3), "application/pdf", limits=ExtractLimits(deadline=state["now"] + 50.0))
    assert pulled == [0, 1], "the walk kept pulling pages past the deadline"
    assert "pdf_deadline_exceeded" in result.flags


def test_pdf_tier2_stops_analysing_pages_past_the_deadline(monkeypatch):
    """The layout pass stops between pages: only the page before the deadline is analysed."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    analysed: list[object] = []
    real = pdf_pass._tier2_page

    def analysing(page, cap):
        analysed.append(page)
        out = real(page, cap)
        advance_clock(state, 100.0)
        return out

    monkeypatch.setattr(pdf_pass, "_tier2_page", analysing)
    monkeypatch.setattr(pdf_pass, "_page_layouts", lambda *a, **k: iter([object(), object(), object()]))
    result = extract(_blank_pdf(3), "application/pdf", limits=ExtractLimits(deadline=state["now"] + 50.0))
    assert len(analysed) == 1, "a page past the deadline was still analysed"
    assert "pdf_deadline_exceeded" in result.flags
    assert result.truncated is True


def test_pdf_tier2_without_a_deadline_is_unaffected():
    """Quiet: no deadline set, no deadline flag on a normal tier-2 rescue."""
    result = extract(_pdf("jo.pdf"), "application/pdf", limits=LIMITS)
    assert "pdf_deadline_exceeded" not in result.flags
    assert "pdf_tier2" in result.flags


def test_pdf_tier2_keeps_the_page_text_gathered_before_the_deadline(monkeypatch):
    """The rescue's pre-stop text survives: a deadline truncates, it never discards."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    analysed: list[object] = []

    def analysing(page, cap):
        analysed.append(page)
        advance_clock(state, 100.0)
        return "readable page text", [], False, False

    monkeypatch.setattr(pdf_pass, "_tier2_page", analysing)
    monkeypatch.setattr(pdf_pass, "_page_layouts", lambda *a, **k: iter([object(), object()]))
    result = extract(_blank_pdf(2), "application/pdf", limits=ExtractLimits(deadline=state["now"] + 50.0))
    assert len(analysed) == 1, "a page past the deadline was still analysed"
    assert "readable page text" in result.text
    assert "pdf_deadline_exceeded" in result.flags
    assert result.truncated is True


def test_pdf_tier2_never_opens_the_document_on_a_spent_deadline(monkeypatch):
    """The document open is behind the deadline: a spent deadline opens nothing."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    opened: list[tuple[object, ...]] = []

    def recording_open(*args: object, **kwargs: object) -> object:
        opened.append(args)
        return iter(())

    monkeypatch.setattr(PDFPage, "get_pages", recording_open)
    monkeypatch.setattr(pdf_pass, "extract_pages", recording_open, raising=False)
    spent = ExtractLimits(deadline=state["now"] - 1.0)
    _text, _quality, flags, _tables, _degraded, truncated = pdf_pass._tier2_extract(_blank_pdf(1), spent)
    assert opened == [], "the document was opened after its deadline was spent"
    assert "pdf_deadline_exceeded" in flags
    assert truncated is True
    with pytest.raises(pdf_pass.DeadlineStop):
        next(iter(pdf_pass._page_layouts(_blank_pdf(1), spent)))
    assert opened == [], "the layout seam opened the document after its deadline was spent"


def test_pdf_tier2_checks_the_deadline_per_operator_inside_one_page(monkeypatch):
    """Between operators on one page the deadline is consulted, not only between pages."""
    state, clock = arrange_clock()
    monkeypatch.setattr(pdf_pass, "_now", clock)
    rendered: list[object] = []

    class AdvancingAggregator(PDFPageAggregator):
        """A device that spends the deadline on the first rendered operator."""

        def render_string(
            self,
            textstate: PDFTextState,
            seq: PDFTextSeq,
            ncs: PDFColorSpace,
            graphicstate: PDFGraphicState,
        ) -> None:
            rendered.append(textstate)
            super().render_string(textstate, seq, ncs, graphicstate)
            advance_clock(state, 100.0)

    monkeypatch.setattr(pdf_pass, "PDFPageAggregator", AdvancingAggregator, raising=False)
    _text, _quality, flags, _tables, _degraded, truncated = pdf_pass._tier2_extract(
        _pdf("sample_table.pdf"), ExtractLimits(deadline=state["now"] + 50.0)
    )
    assert len(rendered) == 1, "the operator loop ran past the deadline spent inside one page"
    assert "pdf_deadline_exceeded" in flags
    assert truncated is True


def test_a_textless_truncated_rescue_still_discloses_the_deadline(monkeypatch):
    """Kills the mutant dropping the deadline flag from the textless-rescue branch."""
    monkeypatch.setattr(
        pdf_pass,
        "_tier2_extract",
        lambda content, limits: (
            "",
            "low",
            ["pdf_encoding_partial", "pdf_deadline_exceeded"],
            [],
            False,
            True,
        ),
    )
    text, quality, flags, truncated, used = pdf_pass._try_tier2(
        b"%PDF-1.4 x", ExtractLimits(), "", "low", [], False
    )
    assert (text, quality, used) == ("", "low", False)
    assert "pdf_deadline_exceeded" in flags, "the rescue's deadline stop was dropped from the result"
    assert truncated is True
