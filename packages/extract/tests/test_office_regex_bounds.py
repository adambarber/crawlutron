"""Office regex and scan bounds: doubling a hostile input must double the work.

The n vs 2n ratio compares the same work to itself; a quadratic rescan quadruples
per doubling. The 2 s cap is only a backstop at >40x the honest cost.
"""

from __future__ import annotations

import gc
import io
import time
import zipfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import cast

import pytest

import crawlutron_extract.office as office
from crawlutron_extract import Quality, extract
from safe_url.safe_regex import BoundedPattern, RegexTimeout, compile_bounded, match_bounded
from tests._office_container_harnesses import (
    DOCX_TYPE,
    EPUB_TYPE,
    PPTX_TYPE,
    _content_types_xml,
    _make_docx,
    _make_zip,
)

#: Unterminated head per pattern: the literal head repeated, never terminated.
HOSTILE_HEAD: dict[str, tuple[str, int]] = {
    "_DOCTYPE_RE": ("<!DOCTYPE", 150_000),
    "_ENTITY_DECL_RE": ("<!ENTITY", 150_000),
    "_WT_TEXT_RE": ("<w:t", 150_000),
    "_WT_PSTYLE_RE": ("<w:pStyle ", 150_000),
    "_DRAWING_TEXT_RE": ("<a:t", 150_000),
    "_SST_TEXT_RE": ("<t", 150_000),
    "_CELL_TYPE_RE": ("a t=", 150_000),
    "_CELL_TEXT_RE": ("<t", 150_000),
    "_OPF_ROOTFILE_RE": ("rootfile", 25_000),
    "_SPINE_ITEMREF_RE": ("<itemref", 150_000),
    "_MANIFEST_ITEM_RE": ("<item", 150_000),
    "_ID_ATTR_RE": ('id="', 150_000),
    "_HREF_ATTR_RE": ('href="', 150_000),
    "_XLSX_V_RE": ("<v", 150_000),
    "_XML_DECL_RE": ("<?xml", 150_000),
    "_PI_RE": ("<?", 150_000),
    "_COMMENT_RE": ("<!--", 150_000),
    "_TAG_RE": ("<", 150_000),
}

#: Completed head, closer absent: the tail shape a head-only bound cannot see. Rows
#: appear only where the head carries an attribute span; ``<!--`` and ``<?`` carry none.
COMPLETED_HEAD: dict[str, tuple[str, int]] = {
    "_WT_TEXT_RE": ("<w:t>x", 150_000),
    "_DRAWING_TEXT_RE": ("<a:t>x", 150_000),
    "_SST_TEXT_RE": ("<t>x", 150_000),
    "_CELL_TEXT_RE": ("<t>x", 150_000),
    "_OPF_ROOTFILE_RE": ("rootfile>", 25_000),
    "_SPINE_ITEMREF_RE": ("<itemref>", 150_000),
    "_XML_DECL_RE": ("<?xml>", 150_000),
}

#: Element scans: each unit is a COMPLETE element, so the row measures spans produced
#: (a head with no closer exits on the first miss and measures the allocator).
ELEMENT_SCANS: dict[str, tuple[str, int]] = {
    "w:p": ("<w:p>x</w:p>", 100_000),
    "w:tbl": ("<w:tbl>x</w:tbl>", 100_000),
    "w:tr": ("<w:tr>x</w:tr>", 100_000),
    "w:tc": ("<w:tc>x</w:tc>", 100_000),
    "c": ("<c>x</c>", 100_000),
}

#: A realistic sample and the text a working pattern must find in it. A row whose
#: pattern cannot match anything measures nothing, however flat its ratio is.
NEEDLE: dict[str, tuple[str, str | None]] = {
    "_DOCTYPE_RE": ("<!DOCTYPE html>", None),
    "_ENTITY_DECL_RE": ("<!ENTITY trex 'y'>", None),
    "_WT_TEXT_RE": ("<w:t>hello</w:t>", "hello"),
    "_WT_PSTYLE_RE": ('<w:pStyle w:val="Heading1"/>', "Heading1"),
    "_DRAWING_TEXT_RE": ("<a:t>hello</a:t>", "hello"),
    "_SST_TEXT_RE": ("<t>hello</t>", "hello"),
    "_CELL_TYPE_RE": ('<c t="s">', "s"),
    "_CELL_TEXT_RE": ("<t>hello</t>", "hello"),
    "_OPF_ROOTFILE_RE": ('<rootfile full-path="a.opf"/>', "a.opf"),
    "_SPINE_ITEMREF_RE": ('<itemref idref="c1"/>', "c1"),
    "_MANIFEST_ITEM_RE": ('<item id="c1" href="c1.xhtml"/>', None),
    "_ID_ATTR_RE": ('id="c1"', "c1"),
    "_HREF_ATTR_RE": ('href="c1.xhtml"', "c1.xhtml"),
    "_XLSX_V_RE": ("<v>42</v>", "42"),
    "_XML_DECL_RE": ('<?xml version="1.0"?>', None),
    "_PI_RE": ("<?php echo 1?>", None),
    "_COMMENT_RE": ("<!-- note -->", None),
    "_TAG_RE": ("<p>", None),
}

#: A lazy tail per completed-head row: the pre-fix shape, one character from the fix.
#: Each must exhaust the bound on the same storm input the row measures as linear.
LAZY_TAIL_MUTANT: dict[str, str] = {
    "_WT_TEXT_RE": r"(?s)<w:t.*?</w:t>",
    "_DRAWING_TEXT_RE": r"(?s)<a:t.*?</a:t>",
    "_SST_TEXT_RE": r"(?s)<t.*?</t>",
    "_CELL_TEXT_RE": r"(?s)<t.*?</t>",
    "_OPF_ROOTFILE_RE": r'(?s)rootfile.*?full-path="([^"]+)"',
    "_SPINE_ITEMREF_RE": r'(?s)<itemref.*?idref="([^"]+)"',
    "_XML_DECL_RE": r"(?s)<?xml.*?\?>",
}

#: Pre-fix pattern per row, kept as the instrument's own failing input (mutation proof).
BASE_MUTANT: dict[str, str] = {
    "_WT_TEXT_RE": r"<w:t[^>]*>([^<]*)</w:t>",
    "_DRAWING_TEXT_RE": r"<a:t[^>]*>([^<]*)</a:t>",
    "_SST_TEXT_RE": r"<t[^>]*>([^<]*)</t>",
    "_CELL_TEXT_RE": r"<t[^>]*>([^<]*)</t>",
    "_OPF_ROOTFILE_RE": r'rootfile[^>]+full-path="([^"]+)"',
    "_SPINE_ITEMREF_RE": r'<itemref[^>]+idref="([^"]+)"',
    "_MANIFEST_ITEM_RE": r"<item\b[^>]*/?>",
    "_XML_DECL_RE": r"<\?xml[^>]*\?>",
    "_PI_RE": r"<\?[^>]*\?>",
    "_COMMENT_RE": r"<!--[^>]*-->",
    "_TAG_RE": r"<[^>]*>",
}

#: Composite bodies: one table span plus one body paragraph per unit for the first
#: shape. Only that pair can red; the tables-only shape is its linear control.
COMPOSITE_UNIT: dict[str, bytes] = {
    "paragraphs_and_tables": (
        b"<w:tbl><w:tr><w:tc><w:p><w:t>cell</w:t></w:p></w:tc></w:tr></w:tbl><w:p><w:t>body</w:t></w:p>"
    ),
    "tables_only": b"<w:tbl><w:tr><w:tc><w:t>cell</w:t></w:tc></w:tr></w:tbl>",
}

#: Large enough that a quadratic scan costs seconds and a linear one milliseconds.
_COMPOSITE_SIZE = 2_000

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

#: The honest cost of the largest cell, with 40x headroom for a slow host.
_DEADLINE_SECONDS = 2.0
#: The pre-fix pattern needs seconds on this same input: any budget below that reds.
_MUTANT_SECONDS = 0.05
#: Small enough to stay quick, large enough that a lazy tail is ten times the budget.
_MUTANT_SIZE = 40_000
#: Below this the clock measures scheduler jitter, so the cell is capped instead.
_RATIO_FLOOR_MS = 0.5
#: A cheap cell must stay cheap: a quadratic rescan of the same input takes seconds.
_CHEAP_CEILING_MS = 25.0
#: Doubling the input may not more than double the work: a quadratic rescan quadruples it.
_MAX_RATIO = 3.0
_RUNS = 3


def _fastest(run: Callable[[], object]) -> float:
    """Cost in CPU milliseconds: the fastest of ``_RUNS``, the jitter-free measurement.

    ``process_time`` counts this process's CPU only, so a descheduled worker does not
    inflate one side of a comparison.
    """
    best = float("inf")
    for _ in range(_RUNS):
        start = time.process_time()
        run()
        best = min(best, time.process_time() - start)
    return best * 1000.0


@contextmanager
def _parked_collector() -> Generator[None]:
    """Measure with the collector parked: a collection on one side is noise, not work."""
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def _assert_doubles_once(n_cost: float, double_cost: float, label: str) -> None:
    """Doubling the input may not more than double the work."""
    if n_cost >= _RATIO_FLOOR_MS:
        assert double_cost <= _MAX_RATIO * n_cost, (
            f"{label}: {n_cost:.3f}ms at n, {double_cost:.3f}ms at 2n, ratio {double_cost / n_cost:.2f}"
        )
    else:
        assert double_cost <= _CHEAP_CEILING_MS, (
            f"{label}: {n_cost:.3f}ms at n, {double_cost:.3f}ms at 2n (cheap cell ran away)"
        )


def _pattern(name: str) -> BoundedPattern:
    """The module-level compiled pattern ``name``, typed for match_bounded."""
    return cast(BoundedPattern, getattr(office, name))


def _row_costs(unit: str, size: int, run: Callable[[str], object]) -> tuple[float, float]:
    """The n and 2n costs of ``run``, both inputs built before the clock starts.

    Building a 4M-character string is allocator time, not pattern time: attributed
    to the 2n side alone it would read as quadratic growth.
    """
    n_input, double_input = unit * size, unit * size * 2
    with _parked_collector():
        n_cost = _fastest(lambda: run(n_input))
        double_cost = _fastest(lambda: run(double_input))
    return n_cost, double_cost


def _row_costs_and_count(unit: str, size: int, tag: str, word_bounded: bool) -> tuple[float, int]:
    """Cost at one size plus the span count, so a scan that finds nothing cannot pass."""
    text = unit * size
    spans: list[tuple[int, int, str]] = []

    def collect() -> None:
        spans.clear()
        spans.extend(office._complete_spans(text, tag, word_bounded=word_bounded))

    with _parked_collector():
        cost = _fastest(collect)
    return cost, len(spans)


@pytest.mark.parametrize("name", sorted(HOSTILE_HEAD))
def test_each_office_pattern_stays_linear_on_an_unterminated_head(name):
    """A class that can cross the head character rescans to EOF at every candidate."""
    unit, size = HOSTILE_HEAD[name]
    pattern = _pattern(name)
    n_cost, double_cost = _row_costs(
        unit, size, lambda text: match_bounded(pattern, text, timeout=_DEADLINE_SECONDS)
    )
    _assert_doubles_once(n_cost, double_cost, f"{name} unterminated")


@pytest.mark.parametrize("name", sorted(COMPLETED_HEAD))
def test_each_office_pattern_stays_linear_on_a_completed_head(name):
    """A terminated head with its closer absent is the tail shape a head bound misses."""
    unit, size = COMPLETED_HEAD[name]
    pattern = _pattern(name)
    n_cost, double_cost = _row_costs(
        unit, size, lambda text: match_bounded(pattern, text, timeout=_DEADLINE_SECONDS)
    )
    _assert_doubles_once(n_cost, double_cost, f"{name} completed")


@pytest.mark.parametrize("tag", sorted(ELEMENT_SCANS))
def test_each_office_element_scan_stays_linear_on_a_completed_head(tag):
    """The cursor must advance past each span; a restart would rescan the tail."""
    unit, size = ELEMENT_SCANS[tag]
    word_bounded = tag == "c"
    small = f"<{tag}></{tag}>" * 8
    found = list(office._complete_spans(small, tag, word_bounded=word_bounded))
    assert len(found) == 8, f"scan {tag}: found {len(found)} spans in eight completed elements"
    n_cost, n_count = _row_costs_and_count(unit, size, tag, word_bounded)
    double_cost, double_count = _row_costs_and_count(unit, size * 2, tag, word_bounded)
    assert double_count == 2 * n_count and n_count > 0, (
        f"scan {tag}: {n_count} spans at n, {double_count} at 2n -- the row measured nothing"
    )
    _assert_doubles_once(n_cost, double_cost, f"scan {tag}")


@pytest.mark.parametrize("name", sorted(NEEDLE))
def test_every_measured_pattern_still_finds_its_needle(name):
    """A row whose pattern matches nothing measures nothing: the needle must be found."""
    sample, expected = NEEDLE[name]
    found = match_bounded(_pattern(name), sample, timeout=_DEADLINE_SECONDS)
    assert found is not None, f"{name}: no match in its own sample"
    if expected is not None:
        assert found.group(1) == expected, f"{name}: found {found.group(1)!r}, want {expected!r}"


@pytest.mark.parametrize("name", sorted(BASE_MUTANT))
def test_the_ratio_instrument_reds_on_the_pre_fix_pattern(name):
    """Mutation proof: the unbounded pattern cannot finish the cell the fix passes."""
    unit, size = HOSTILE_HEAD[name]
    with pytest.raises(RegexTimeout):
        match_bounded(compile_bounded(BASE_MUTANT[name]), unit * size, timeout=_MUTANT_SECONDS)


def test_the_completed_column_is_mutated_for_every_row_it_measures():
    """A row nobody can make fail is decoration, not a guard."""
    assert set(LAZY_TAIL_MUTANT) == set(COMPLETED_HEAD), (
        f"unmutated rows: {sorted(set(COMPLETED_HEAD) - set(LAZY_TAIL_MUTANT))}"
    )


@pytest.mark.parametrize("name", sorted(LAZY_TAIL_MUTANT))
def test_each_completed_head_row_reds_on_a_lazy_tail(name):
    """Mutation proof: the ``.*?`` tail the review found still live must red that row."""
    unit, _size = COMPLETED_HEAD[name]
    with pytest.raises(RegexTimeout):
        match_bounded(compile_bounded(LAZY_TAIL_MUTANT[name]), unit * _MUTANT_SIZE, timeout=_MUTANT_SECONDS)


def test_the_flood_reds_on_the_regex_scan_the_cursor_replaced():
    """Mutation proof: the ``.*?`` scan the cursor replaced cannot finish the flood."""
    with pytest.raises(RegexTimeout):
        match_bounded(
            compile_bounded(r"(?s)<w:p[^<>]*>.*?</w:p>"),
            "<w:p>" * _MUTANT_SIZE,
            timeout=_MUTANT_SECONDS,
        )


def test_every_office_pattern_is_probed_in_both_columns():
    """A new pattern must be given a hostile head and, where it has a tail, a completed one."""
    module_patterns = {name for name in vars(office) if name.endswith("_RE")}
    assert module_patterns == set(HOSTILE_HEAD), (
        f"unprobed patterns: {sorted(module_patterns - set(HOSTILE_HEAD))}; "
        f"stale declarations: {sorted(set(HOSTILE_HEAD) - module_patterns)}"
    )
    assert set(COMPLETED_HEAD) <= set(HOSTILE_HEAD)


def test_no_office_pattern_carries_a_lazy_dot_star():
    """The tail shape is banned outright: no office pattern may contain ``.*`` at all."""
    offenders = sorted(name for name in HOSTILE_HEAD if ".*" in _pattern(name).pattern)
    assert not offenders, f"lazy tail patterns returned: {offenders}"


def test_a_terminated_paragraph_storm_through_the_product_door_is_bounded():
    """The attack the head-only bound missed: 65536 complete heads with no closers."""
    result = extract(_make_docx(b"<w:p>" * 65_536), DOCX_TYPE)
    assert result.quality != Quality.FAILED
    assert "regex_capped" not in result.flags


def test_a_namespaced_rootfile_still_names_the_opf_package():
    """The container namespace prefix is legal; anchoring on ``<`` broke this input."""
    result = extract(_make_namespaced_epub(), EPUB_TYPE)
    assert result.quality != Quality.FAILED
    assert "Chapter 1 text" in result.text


def _make_namespaced_epub() -> bytes:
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
    chapter = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        b"<p>Chapter 1 text</p></body></html>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", b"application/epub+zip")
        archive.writestr("META-INF/container.xml", container)
        archive.writestr("OEBPS/content.opf", opf)
        archive.writestr("OEBPS/chapter1.xhtml", chapter)
    return buffer.getvalue()


def _composite_costs(unit: bytes, size: int) -> tuple[float, float]:
    """Time the product door at n and 2n; both containers are built before the clock."""
    n_doc, double_doc = _make_docx(unit * size), _make_docx(unit * size * 2)
    with _parked_collector():
        n_cost = _fastest(lambda: extract(n_doc, DOCX_TYPE))
        double_cost = _fastest(lambda: extract(double_doc, DOCX_TYPE))
    return n_cost, double_cost


@pytest.mark.parametrize("shape", sorted(COMPOSITE_UNIT))
def test_a_document_with_paragraphs_and_tables_stays_linear(shape):
    """A paragraph sweep that rescans every table span is O(P x T): 4x per doubling."""
    unit = COMPOSITE_UNIT[shape]
    result = extract(_make_docx(unit * 8), DOCX_TYPE)
    assert "cell" in result.text, f"composite {shape}: the row measured an empty body"
    n_cost, double_cost = _composite_costs(unit, _COMPOSITE_SIZE)
    _assert_doubles_once(n_cost, double_cost, f"composite {shape}")


@pytest.mark.parametrize("name", sorted(STRIP_GOLDEN))
def test_each_strip_case_matches_its_golden(name):
    """Stripped text is exact: a class that stops at ``<`` leaks the comment body."""
    sample, expected = STRIP_GOLDEN[name]
    assert office._strip_tags(sample) == expected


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


@pytest.fixture
def catastrophic_text_pattern(monkeypatch):
    """Restore a pre-fix office pattern, whose class crosses the head character."""
    monkeypatch.setattr(office, "_WT_TEXT_RE", compile_bounded(BASE_MUTANT["_WT_TEXT_RE"]))


@pytest.mark.usefixtures("catastrophic_text_pattern")
def test_a_hit_regex_bound_is_a_flagged_result_not_a_raised_exception():
    """A document that exhausts the bound reports the cap; office() never raises."""
    result = extract(_make_docx(b"<w:p>" + b"<w:t" * 40_000 + b"</w:p>"), DOCX_TYPE)
    assert result.quality == Quality.FAILED
    assert "regex_capped" in result.flags


def test_the_extraction_boundary_contains_a_bound_raised_by_any_extractor(monkeypatch):
    """extract() itself refuses a timeout escaping a non-office extractor."""
    monkeypatch.setattr(
        "crawlutron_extract._extract._extract_body",
        lambda *args, **kwargs: (_ for _ in ()).throw(RegexTimeout("regex timed out")),
    )
    result = extract(b"<html></html>", "text/html")
    assert result.quality == Quality.FAILED
    assert "regex_capped" in result.flags
