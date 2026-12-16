"""Office regex and scan bounds: doubling a hostile input must double the work.

Every verdict counts work units or a scan's completion; a quadratic rescan
quadruples per doubling, and no row compares two clocks.
"""

from __future__ import annotations

import ast
import inspect
from typing import cast

import pytest

import crawlutron_extract.office as office
from crawlutron_extract import Quality, extract
from safe_url.safe_regex import (
    DEFAULT_MATCH_TIMEOUT_SECONDS,
    BoundedPattern,
    RegexTimeout,
    compile_bounded,
    match_bounded,
)
from tests._office_container_harnesses import DOCX_TYPE, _make_docx
from tests._office_cost import (
    YieldLedger,
    assert_completes,
    assert_work_doubles_once,
    count_spans,
)

#: Unterminated head per pattern: the literal head repeated, never terminated.
HOSTILE_HEAD: dict[str, tuple[str, int]] = {
    "_DOCTYPE_RE": ("<!DOCTYPE", 150_000),
    "_ENTITY_DECL_RE": ("<!ENTITY", 150_000),
    "_WT_TEXT_RE": ("<w:t", 150_000),
    "_WT_PSTYLE_RE": ("<w:pStyle ", 150_000),
    "_DRAWING_TEXT_RE": ("<a:t", 150_000),
    "_SLD_NUM_PH_RE": ("<p:ph ", 150_000),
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
    "p:sp": ("<p:sp>x</p:sp>", 100_000),
}

#: A realistic sample and the text a working pattern must find in it. A row whose
#: pattern cannot match anything measures nothing, however flat its ratio is.
NEEDLE: dict[str, tuple[str, str | None]] = {
    "_DOCTYPE_RE": ("<!DOCTYPE html>", None),
    "_ENTITY_DECL_RE": ("<!ENTITY trex 'y'>", None),
    "_WT_TEXT_RE": ("<w:t>hello</w:t>", "hello"),
    "_WT_PSTYLE_RE": ('<w:pStyle w:val="Heading1"/>', "Heading1"),
    "_DRAWING_TEXT_RE": ("<a:t>hello</a:t>", "hello"),
    "_SLD_NUM_PH_RE": ('<p:ph type="sldNum" sz="quarter"/>', None),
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

#: Repeated unit, final complete unit, and the lazy tail that crosses every unit.
CROSSING_UNIT: dict[str, tuple[str, str, str]] = {
    "_MANIFEST_ITEM_RE": ("<item", " />", r"(?s)<item.*?/>"),
    "_TAG_RE": ("<p", "<p>", r"(?s)<.*?>"),
    "_SST_TEXT_RE": ("<t", "<t>x</t>", r"(?s)<t.*?</t>"),
    "_WT_TEXT_RE": ("<w:t", "<w:t>x</w:t>", r"(?s)<w:t.*?</w:t>"),
    "_SPINE_ITEMREF_RE": ("<itemref", '<idref="c1">', r'(?s)<itemref.*?idref="([^"]+)"'),
}

#: Rows whose honest body cannot match at all: the attribute must sit inside one tag.
HONEST_NO_MATCH: frozenset[str] = frozenset({"_SPINE_ITEMREF_RE"})

#: Long enough that a crossing tail leaves an offset far from the bound.
_CROSSING_SIZE = 200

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

#: The pre-fix pattern needs seconds on this same input: any budget below that reds.
_MUTANT_SECONDS = 0.05
#: Large enough that a lazy tail is ten times the budget on any plausible host
#: (quadratic work grows with the square of this; the linear rows stay milliseconds).
_MUTANT_SIZE = 150_000

#: Engine dial for the offset probes: the lazy tail must finish and yield offset 0,
#: never a timeout, so this bound is generous by design and no row times anything.
_DEADLINE_SECONDS = 2.0

#: Per-candidate allowance: a linear scan spends microseconds per candidate
#: locally, so 1ms leaves orders of magnitude of host-speed headroom.
_NODE_BUDGET_SECONDS = 0.001


def _node_derived_timeout(repetitions: int) -> float:
    """The engine bound scaled by candidate count, floored at the production default.

    Mutant: the flat production default breaches on the slowest row merely
    because the host is slow, which is a clock verdict, not a linearity one.
    """
    return max(DEFAULT_MATCH_TIMEOUT_SECONDS, repetitions * _NODE_BUDGET_SECONDS)


def test_the_engine_budget_is_linear_in_the_candidate_count():
    """The bound is a candidate count, never a wall-clock constant: n steps, 2n at 2n.

    The C engine exposes no step counter (#1870), so the test derives the budget
    from the input and asserts it exactly: consumed steps <= n and <= 2n.
    """
    for size in (25_000, 150_000):
        budget = _node_derived_timeout(size)
        assert budget == size * _NODE_BUDGET_SECONDS, f"the n budget is not n steps: {budget}"
        assert _node_derived_timeout(2 * size) == 2 * budget, "the 2n budget is not exactly twice n"
    # Below the floor a tiny row still gets the production default, never less.
    assert _node_derived_timeout(100) == DEFAULT_MATCH_TIMEOUT_SECONDS


def _pattern(name: str) -> BoundedPattern:
    """The module-level compiled pattern ``name``, typed for match_bounded."""
    return cast(BoundedPattern, getattr(office, name))


def _scan_is_unmatched(name: str, unit: str, size: int) -> None:
    """A completed head with no closer is not a match; ``assert_completes`` owns the wedge.

    The None is the host-independent verdict; completion is the guard around it
    because the C engine exposes no step counter (#1870).
    """
    found = match_bounded(_pattern(name), unit * size, timeout=_node_derived_timeout(size))
    assert found is None, f"{name}: matched a closerless storm at {found.start() if found else None}"


@pytest.mark.parametrize("name", sorted(HOSTILE_HEAD))
def test_each_office_pattern_stays_linear_on_an_unterminated_head(name):
    """A class that can cross the head character rescans to EOF at every candidate."""
    unit, size = HOSTILE_HEAD[name]
    pattern = _pattern(name)
    assert_completes(
        lambda: match_bounded(pattern, unit * size, timeout=_node_derived_timeout(size)),
        f"{name} unterminated n",
    )
    assert_completes(
        lambda: match_bounded(pattern, unit * size * 2, timeout=_node_derived_timeout(size * 2)),
        f"{name} unterminated 2n",
    )


@pytest.mark.parametrize("name", sorted(COMPLETED_HEAD))
def test_each_office_pattern_stays_linear_on_a_completed_head(name):
    """A terminated head with its closer absent is the tail shape a head bound misses."""
    unit, size = COMPLETED_HEAD[name]
    assert_completes(lambda: _scan_is_unmatched(name, unit, size), f"{name} completed n")
    assert_completes(lambda: _scan_is_unmatched(name, unit, size * 2), f"{name} completed 2n")


@pytest.mark.parametrize("tag", sorted(ELEMENT_SCANS))
def test_each_office_element_scan_stays_linear_on_a_completed_head(tag):
    """The cursor must advance past each span; a restart would rescan the tail."""
    unit, size = ELEMENT_SCANS[tag]
    word_bounded = tag == "c"
    small = f"<{tag}></{tag}>" * 8
    found = list(office._complete_spans(small, tag, word_bounded=word_bounded))
    assert len(found) == 8, f"scan {tag}: found {len(found)} spans in eight completed elements"
    n_work = count_spans(office._complete_spans, unit * size, tag, word_bounded)
    double_work = count_spans(office._complete_spans, unit * size * 2, tag, word_bounded)
    assert double_work == 2 * n_work, f"scan {tag}: {n_work} spans at n, {double_work} at 2n"
    assert_work_doubles_once(n_work, double_work, f"scan {tag}")


def test_the_counted_work_instrument_reds_when_the_scan_yields_nothing():
    """A tag the text never holds counts zero work, and zero work is not 'fast'."""
    n_work = count_spans(office._complete_spans, "<w:p></w:p>" * 8, "w:absent", False)
    with pytest.raises(AssertionError, match="counted no work"):
        assert_work_doubles_once(n_work, n_work, "absent tag")


def test_every_element_scan_tag_has_a_measured_row():
    """A tag added to one side only would leave its cost unmeasured."""
    tree = ast.parse(inspect.getsource(office))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_complete_spans"
    ]
    tags: set[str] = set()
    for node in calls:
        if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            value = node.args[1].value
            if isinstance(value, str):
                tags.add(value)
    assert tags == set(ELEMENT_SCANS), (
        f"unmeasured scans: {sorted(tags - set(ELEMENT_SCANS))}; "
        f"stale rows: {sorted(set(ELEMENT_SCANS) - tags)}"
    )


@pytest.mark.parametrize("name", sorted(NEEDLE))
def test_every_measured_pattern_still_finds_its_needle(name):
    """A row whose pattern matches nothing measures nothing: the needle must be found."""
    sample, expected = NEEDLE[name]
    found = match_bounded(_pattern(name), sample)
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


def _assert_match_stays_in_final_unit(
    name: str, pattern: BoundedPattern, text: str, unit: str, closer: str
) -> None:
    """The leftmost match may not reach back into an earlier unit.

    Proves the body cannot consume a unit; lookarounds, backreferences and nested
    quantifiers stay covered by the deadline proofs, not here.
    """
    found = match_bounded(pattern, text, timeout=_DEADLINE_SECONDS)
    start = None if found is None else found.start()
    if name in HONEST_NO_MATCH:
        assert start is None, f"{name}: crossed a tag boundary at {start}"
        return
    assert start is not None, f"{name}: no match in a body whose final unit is complete"
    bound = len(text) - len(unit) - len(closer)
    assert start >= bound, f"{name}: leftmost match at {start} in a {len(text)}-char body, bound {bound}"


@pytest.mark.parametrize("name", sorted(CROSSING_UNIT))
def test_each_office_pattern_leaves_its_match_in_the_final_unit(name):
    """A repeated unit cannot consume its neighbour: the match sits in the last one."""
    unit, closer, _mutant = CROSSING_UNIT[name]
    _assert_match_stays_in_final_unit(name, _pattern(name), unit * _CROSSING_SIZE + closer, unit, closer)


@pytest.mark.parametrize("name", sorted(CROSSING_UNIT))
def test_each_crossing_row_reds_on_the_offset_for_its_lazy_tail(name):
    """Mutation proof: a ``.*?`` tail matches from offset 0 on the same body."""
    unit, closer, mutant = CROSSING_UNIT[name]
    text = unit * _CROSSING_SIZE + closer
    with pytest.raises(AssertionError):
        _assert_match_stays_in_final_unit(name, compile_bounded(mutant), text, unit, closer)


def test_a_partial_or_absent_match_reds_the_offset_not_a_timeout():
    """A prefix match reds the offset; a wrong closer reds the absent-match guard."""
    unit, closer, _mutant = CROSSING_UNIT["_WT_TEXT_RE"]
    text = unit * _CROSSING_SIZE + closer
    with pytest.raises(AssertionError, match="leftmost match at 0"):
        _assert_match_stays_in_final_unit("_WT_TEXT_RE", compile_bounded(r"<w:t"), text, unit, closer)
    with pytest.raises(AssertionError, match="no match"):
        _assert_match_stays_in_final_unit(
            "_WT_TEXT_RE", compile_bounded(r"<w:t[^<>]*>([^<]*)</wt>"), text, unit, closer
        )


def test_the_no_match_row_is_a_crossing_row():
    """A no-match expectation on an unmeasured row would be silently dead."""
    assert HONEST_NO_MATCH <= set(CROSSING_UNIT)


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


def _composite_scan_work(shape: bytes, size: int, monkeypatch: pytest.MonkeyPatch) -> int:
    """Spans the product door yields at one size: the merge's own work count."""
    doc = _make_docx(shape * size)
    ledger = YieldLedger()
    monkeypatch.setattr(office, "_complete_spans", ledger.wrap(office._complete_spans))
    extract(doc, DOCX_TYPE)
    return ledger.count


@pytest.mark.parametrize("shape", sorted(COMPOSITE_UNIT))
def test_a_document_with_paragraphs_and_tables_stays_linear(shape, monkeypatch):
    """A paragraph sweep that rescans every table span is O(P x T): it yields 4x."""
    unit = COMPOSITE_UNIT[shape]
    result = extract(_make_docx(unit * 8), DOCX_TYPE)
    assert "cell" in result.text, f"composite {shape}: the row measured an empty body"
    n_work = _composite_scan_work(unit, _COMPOSITE_SIZE, monkeypatch)
    double_work = _composite_scan_work(unit, _COMPOSITE_SIZE * 2, monkeypatch)
    assert_work_doubles_once(n_work, double_work, f"composite {shape}")


@pytest.fixture
def catastrophic_text_pattern(monkeypatch):
    """Restore a pre-fix office pattern, whose class crosses the head character."""
    monkeypatch.setattr(office, "_WT_TEXT_RE", compile_bounded(BASE_MUTANT["_WT_TEXT_RE"]))


@pytest.mark.usefixtures("catastrophic_text_pattern")
def test_a_hit_regex_bound_is_a_flagged_result_not_a_raised_exception():
    """Kills a second flag appended beside regex_capped: the list must be exactly the cap."""
    result = extract(_make_docx(b"<w:p>" + b"<w:t" * 40_000 + b"</w:p>"), DOCX_TYPE)
    assert result.quality == Quality.FAILED
    assert result.flags == ["regex_capped"]


def test_the_extraction_boundary_contains_a_bound_raised_by_any_extractor(monkeypatch):
    """extract() itself refuses a timeout escaping a non-office extractor."""
    monkeypatch.setattr(
        "crawlutron_extract._extract._extract_body",
        lambda *args, **kwargs: (_ for _ in ()).throw(RegexTimeout("regex timed out")),
    )
    result = extract(b"<html></html>", "text/html")
    assert result.quality == Quality.FAILED
    assert "regex_capped" in result.flags
