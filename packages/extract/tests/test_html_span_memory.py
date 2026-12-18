"""Bounded HTML text and table collection under span and size amplification.

The span bomb and chunk stream must be capped while collecting, not after.
"""

from __future__ import annotations

import tracemalloc

from crawlutron_extract import ExtractLimits, extract, extract_records
from crawlutron_extract.html_dom import build_dom
from crawlutron_extract.html_tables import TableCollector
from crawlutron_extract.html_text import TextSink, render_both, render_markdown
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema
from crawlutron_extract.selection import Selectors


def _probe_html(rows: int = 1000, cell_len: int = 10_000) -> bytes:
    head = f'<table><tr><td colspan="100" rowspan="1000">{"A" * cell_len}</td></tr>'
    return (head + "<tr><td>x</td></tr>" * (rows - 1) + "</table>").encode()


def _peak_of(action):
    tracemalloc.start()
    try:
        outcome = action()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak, outcome


def test_span_bomb_peak_is_bounded_and_does_not_scale_with_rows():
    """28KB span bomb must not expand into tens of megabytes of markdown or booking."""
    small_peak, _small = _peak_of(lambda: extract(_probe_html(rows=100), "text/html"))
    large_peak, large = _peak_of(lambda: extract(_probe_html(rows=1000), "text/html"))
    assert large.truncated is True
    assert len(large.text) <= 100_000
    assert len(large.markdown) <= 200_000
    assert "markdown_capped" in large.flags
    assert large_peak < 6_000_000, f"span bomb peaked at {large_peak} bytes"
    assert large_peak < small_peak + 2_000_000, f"small peak {small_peak}, large peak {large_peak}"


def test_colspan_table_markdown_parts_stay_bounded():
    rows = "".join('<tr><td colspan="100">' + "c" * 100 + "</td></tr>" for _ in range(1000))
    html = ("<table>" + rows + "</table>").encode()
    peak, result = _peak_of(lambda: extract(html, "text/html"))
    assert len(result.markdown) == 200_000
    assert "markdown_capped" in result.flags
    assert peak < 4_000_000, f"colspan table peaked at {peak} bytes"


def test_text_sink_bounds_parts_while_collecting():
    """A chunk stream with tiny caps must not keep unbounded text or markdown parts."""
    limits = ExtractLimits(max_text_chars=100, max_markdown_chars=200)
    sink = TextSink(limits=limits)

    def feed():
        for index in range(1000):
            sink.handle_data(f"{index} " + "x" * 1000)
        return sink.result()

    peak, (text, markdown) = _peak_of(feed)
    assert len(text) == 100
    assert len(markdown) == 200
    assert sink.text_capped is True
    assert sink.markdown_capped is True
    assert peak < 500_000, f"text sink peaked at {peak} bytes"


def test_streamed_collapse_matches_whole_string_whitespace_semantics():
    cases = [
        (b"<p>a <b>b</b> c</p>", "a b c"),
        (b"<p>  lead   mid \n tail  </p>", "lead mid tail"),
        (b"<p>a<b>b</b>c</p>", "abc"),
        (b"<p>one</p><p>two</p>", "one two"),
    ]
    for html, expected in cases:
        assert extract(html, "text/html").text == expected
    sink = TextSink(limits=ExtractLimits(max_text_chars=10))
    for piece in ("   ", "a", "   ", "b", "\n\n"):
        sink.handle_data(piece)
    assert sink.result()[0] == "a b"
    exact = TextSink(limits=ExtractLimits(max_text_chars=3))
    exact.handle_data("abc d")
    assert exact.result()[0] == "abc"
    assert exact.text_capped is True
    sliced = TextSink(limits=ExtractLimits(max_text_chars=2))
    sliced.handle_data("abc")
    assert sliced.result()[0] == "ab"
    assert sliced.text_capped is True


def test_blockquote_markdown_caps_with_prefix_semantics():
    html = b"<blockquote>" + b"word " * 50 + b"</blockquote>"
    for cap in (1, 10):
        result = extract(html, "text/html", limits=ExtractLimits(max_markdown_chars=cap))
        assert len(result.markdown) == cap
        assert result.markdown == ("> " * 100)[:cap] or result.markdown.startswith(">")
        assert "markdown_capped" in result.flags
        assert result.truncated is True


def test_html_text_cap_is_flagged_truncated_and_exact_at_boundary():
    html = b"<p>" + b"word " * 100 + b"</p>"
    whole = extract(html, "text/html")
    capped = extract(
        html,
        "text/html",
        limits=ExtractLimits(max_text_chars=50, max_markdown_chars=len(whole.markdown)),
    )
    assert capped.text == whole.text[:50]
    assert "text_capped" in capped.flags
    assert "markdown_capped" not in capped.flags
    assert capped.truncated is True
    exact = extract(
        html,
        "text/html",
        limits=ExtractLimits(max_text_chars=len(whole.text), max_markdown_chars=len(whole.markdown)),
    )
    assert exact.text == whole.text
    assert exact.markdown == whole.markdown
    assert exact.truncated is False
    assert exact.flags == []


def test_table_markdown_uses_remaining_markdown_budget_and_exact_cap():
    html = b"<p>intro</p><table><tr><td>cell-one</td></tr></table>"
    whole = extract(html, "text/html")
    assert "| cell-one |" in whole.markdown
    exact = extract(html, "text/html", limits=ExtractLimits(max_markdown_chars=len(whole.markdown)))
    assert exact.markdown == whole.markdown
    assert "markdown_capped" not in exact.flags
    assert exact.truncated is False
    cut = len(whole.markdown) - 3
    capped = extract(html, "text/html", limits=ExtractLimits(max_markdown_chars=cut))
    assert capped.markdown == whole.markdown[:cut]
    assert "markdown_capped" in capped.flags
    assert capped.truncated is True


def test_table_cell_cap_truncates_with_flag_and_exact_boundary():
    limits = ExtractLimits(max_table_cell_chars=5)
    exact = extract(b"<table><tr><td>  abcde  </td></tr></table>", "text/html", limits=limits)
    assert exact.tables == [[["abcde"]]]
    assert exact.truncated is False
    assert "table_cell_capped" not in exact.flags
    over = extract(b"<table><tr><td>abcdef</td></tr></table>", "text/html", limits=limits)
    assert over.tables == [[["abcde"]]]
    assert over.truncated is True
    assert "table_cell_capped" in over.flags


def test_total_table_budget_truncates_cells_and_flags_table_capped():
    limits = ExtractLimits(max_table_chars=5, max_table_cell_chars=10)
    exact = extract(b"<table><tr><td>abc</td><td>de</td></tr></table>", "text/html", limits=limits)
    assert exact.tables == [[["abc", "de"]]]
    assert exact.truncated is False
    assert "table_capped" not in exact.flags
    over = extract(b"<table><tr><td>abc</td><td>def</td></tr></table>", "text/html", limits=limits)
    assert over.tables == [[["abc", "de"]]]
    assert over.truncated is True
    assert "table_capped" in over.flags
    full = extract(b"<table><tr><td>abc</td><td>de</td><td>ghi</td></tr></table>", "text/html", limits=limits)
    assert full.tables == [[["abc", "de"]]]
    assert "table_capped" in full.flags


def test_span_booking_is_sparse_and_stops_at_row_cap():
    limits = ExtractLimits(max_table_rows=5, max_table_cols=10)
    collector = TableCollector(limits)
    for tag, attrs in (
        ("table", {}),
        ("tr", {}),
        ("td", {"colspan": "10", "rowspan": "1000"}),
    ):
        collector.handle_starttag(tag, attrs)
    collector.handle_data("x")
    collector.handle_endtag("td")
    collector.handle_endtag("tr")
    assert len(collector._occupied) == 1
    assert len(collector._occupied[0]) <= limits.max_table_cols
    assert len(collector._rowspan_pending) == 1
    for _ in range(8):
        collector.handle_starttag("tr", {})
        collector.handle_starttag("td", {"rowspan": "5"})
        collector.handle_data("y")
        collector.handle_endtag("td")
        collector.handle_endtag("tr")
    collector.handle_endtag("table")
    tables, _headers, flags, truncated = collector.result()
    assert len(tables[0]) == limits.max_table_rows
    assert len(tables[0][0]) == limits.max_table_cols
    assert truncated is True
    assert flags & 16
    assert len(collector._rowspan_pending) <= 1


def test_rowspan_colspan_carries_full_width_every_row():
    """Kills: applying rowspan carries only at the origin column, or skipping empty rows."""
    html = b'<table><tr><td colspan="2" rowspan="2">x</td></tr><tr></tr></table>'
    result = extract(html, "text/html")
    assert result.tables == [[["x", "x"], ["x", "x"]]]
    assert "| x | x |" in result.markdown


def test_saturated_rowspan_row_keeps_full_width_and_no_empty_rows():
    """Kills: early-returning from rowspan carry when the explicit cell was dropped at the col cap."""
    limits = ExtractLimits(max_table_cols=2)
    html = b'<table><tr><td colspan="2" rowspan="2">x</td></tr><tr><td>y</td></tr></table>'
    result = extract(html, "text/html", limits=limits)
    assert result.tables == [[["x", "x"], ["x", "x"]]]
    assert "table_cols_capped" in result.flags
    assert result.truncated is True


def test_span_bomb_grid_is_rectangular_and_markdown_is_bounded():
    """Kills: appending empty span-saturated rows and dropping the carried span width."""
    result = extract(_probe_html(rows=10, cell_len=7), "text/html")
    table = result.tables[0]
    assert len(table) == 10
    assert all(len(row) == 100 for row in table)
    assert all(row[0] == "AAAAAAA" and row[-1] == "AAAAAAA" for row in table)
    assert "table_cols_capped" in result.flags
    assert len(result.markdown) <= 200_000
    assert "| AAAAAAA | AAAAAAA" in result.markdown


def test_ragged_rows_pad_to_table_width():
    """Kills: leaving a table with rows of differing widths."""
    html = b"<table><tr><td>a</td></tr><tr><td>b</td><td>c</td></tr></table>"
    assert extract(html, "text/html").tables == [[["a", ""], ["b", "c"]]]


def test_colspan_over_col_cap_sets_table_cols_capped():
    """Kills: clamping colspan at max_table_cols without a truthful flag or exact boundary."""
    limits = ExtractLimits(max_table_cols=2)
    over = extract(b'<table><tr><td colspan="5">x</td></tr></table>', "text/html", limits=limits)
    assert over.tables == [[["x", "x"]]]
    assert over.truncated is True
    assert "table_cols_capped" in over.flags
    exact = extract(b'<table><tr><td colspan="2">x</td></tr></table>', "text/html", limits=limits)
    assert exact.tables == [[["x", "x"]]]
    assert exact.truncated is False
    assert "table_cols_capped" not in exact.flags


def test_table_rows_cap_sets_table_rows_capped():
    rows = b"".join(b"<tr><td>c</td></tr>" for _ in range(5))
    result = extract(b"<table>" + rows + b"</table>", "text/html", limits=ExtractLimits(max_table_rows=2))
    assert len(result.tables[0]) == 2
    assert result.truncated is True
    assert "table_rows_capped" in result.flags


def test_span_clamps_at_row_and_col_caps():
    multi_row = extract(
        b'<table><tr><td rowspan="3">s</td></tr><tr><td>b</td></tr><tr><td>c</td></tr></table>',
        "text/html",
    )
    assert multi_row.tables == [[["s", ""], ["s", "b"], ["s", "c"]]]
    row_span = extract(
        b'<table><tr><td>a</td></tr><tr><td rowspan="10">b</td></tr></table>',
        "text/html",
        limits=ExtractLimits(max_table_rows=3),
    )
    assert row_span.tables == [[["a"], ["b"]]]
    assert row_span.truncated is True
    assert "table_grid_degraded" in row_span.flags
    col_span = extract(
        b'<table><tr><td>a</td><td colspan="5">b</td></tr></table>',
        "text/html",
        limits=ExtractLimits(max_table_cols=2),
    )
    assert col_span.tables == [[["a", "b"]]]
    assert col_span.truncated is True
    assert "table_grid_degraded" in col_span.flags


def test_small_table_grid_markdown_and_flags_stay_exact():
    html = b"<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
    result = extract(html, "text/html")
    assert result.tables == [[["A", "B"], ["1", "2"]]]
    assert result.flags == []
    assert "| A | B |" in result.markdown
    assert "|---|---|" in result.markdown


def test_title_metadata_is_capped_with_flag():
    html = b"<title>" + b"t" * 100 + b"</title><p>body</p>"
    result = extract(html, "text/html", limits=ExtractLimits(max_text_chars=10, max_markdown_chars=100))
    assert result.metadata["title"] == "t" * 10
    assert "title_capped" in result.flags
    assert result.truncated is True


def test_link_text_budget_bounds_capture_and_flags_both_outputs():
    link = "a" * 100
    html = f'<a href="https://example.com">{link}</a>'.encode()
    limits = ExtractLimits(max_text_chars=10, max_markdown_chars=10)
    result = extract(html, "text/html", url="https://example.com/", limits=limits)
    assert result.text == "a" * 10
    assert len(result.markdown) == 10
    assert "text_capped" in result.flags
    assert "markdown_capped" in result.flags
    assert result.truncated is True


def test_render_both_and_render_markdown_honour_passed_limits():
    dom, _, _ = build_dom("<p>" + "z" * 200 + "</p>", 100, 10)
    assert dom is not None
    limits = ExtractLimits(max_text_chars=10, max_markdown_chars=12)
    text, markdown = render_both(dom, limits=limits)
    assert text == "z" * 10
    assert markdown == "z" * 12
    assert render_markdown(dom, limits=ExtractLimits(max_markdown_chars=7)) == "z" * 7


def test_selection_multi_node_join_respects_caps_and_flags():
    page = "<html><body><p class='m'>" + "a" * 40 + "</p><p class='m'>" + "b" * 40 + "</p></body></html>"
    limits = ExtractLimits(max_text_chars=50, max_markdown_chars=50)
    result = extract(
        page.encode(),
        "text/html",
        selectors=Selectors(css_selector=".m"),
        limits=limits,
    )
    assert len(result.text) == 50
    assert len(result.markdown) == 50
    assert result.truncated is True
    assert "text_capped" in result.flags
    assert "markdown_capped" in result.flags


def test_schema_markdown_field_is_capped_with_flag():
    schema = Schema(
        record=".record",
        fields=(FieldSpec(name="body", selector=".body", kind=FieldKind.MARKDOWN),),
    )
    html = "<div class='record'><div class='body'>" + "q" * 100 + "</div></div>"
    result = extract_records(html, schema, limits=ExtractLimits(max_markdown_chars=10))
    assert result.records[0]["body"] == "q" * 10
    assert "markdown_capped" in result.flags
    assert result.truncated is True


def test_many_colspan_tables_stay_bounded_and_flag_table_capped():
    """50 tables x 1000 rows of colspan=100 must charge expanded grid slots while collecting."""
    table = "<table>" + ('<tr><td colspan="100"></td></tr>' * 1000) + "</table>"
    html = (table * 50).encode()
    peak, result = _peak_of(lambda: extract(html, "text/html"))
    assert "table_capped" in result.flags
    assert result.truncated is True
    assert peak < 12_000_000, f"50 colspan tables peaked at {peak} bytes"
    total_slots = sum(len(row) for table_grid in result.tables for row in table_grid)
    assert total_slots <= ExtractLimits().max_table_chars


def test_colspan_replication_charges_expanded_grid_budget():
    """Kills: charging only source cell length once while replicating across colspan slots."""
    limits = ExtractLimits(max_table_chars=50, max_table_cell_chars=10)
    html = b'<table><tr><td colspan="10">xxxxxx</td></tr></table>'
    result = extract(html, "text/html", limits=limits)
    assert "table_capped" in result.flags
    assert result.truncated is True
    assert result.tables == [[["xxxxx"] * 10]]
    assert sum(len(row) for row in result.tables[0]) <= limits.max_table_chars


def test_rowspan_carries_charge_expanded_grid_budget():
    """Kills: rowspan carries copied into later rows without charging the slot budget."""
    limits = ExtractLimits(max_table_chars=12, max_table_cell_chars=10)
    html = b'<table><tr><td rowspan="5">abc</td></tr><tr></tr><tr></tr><tr></tr><tr></tr></table>'
    result = extract(html, "text/html", limits=limits)
    assert "table_capped" in result.flags
    assert result.truncated is True
    total = sum(len(cell) for table_grid in result.tables for row in table_grid for cell in row)
    assert total <= limits.max_table_chars


def _multiplicity_peaks(html: str, fields: tuple[FieldSpec, ...], limits=None):
    """Measure one-field baseline and max_fields schema extraction peaks."""
    one = Schema(record=".record", fields=(fields[0],))
    many = Schema(record=".record", fields=fields)
    if limits is None:
        baseline_peak, _baseline = _peak_of(lambda: extract_records(html, one))
        peak, result = _peak_of(lambda: extract_records(html, many))
    else:
        baseline_peak, _baseline = _peak_of(lambda: extract_records(html, one, limits=limits))
        peak, result = _peak_of(lambda: extract_records(html, many, limits=limits))
    return baseline_peak, peak, result


def _retained_chars(result) -> int:
    """Total characters retained in string-valued schema fields."""
    return sum(len(value) for record in result.records for value in record.values() if isinstance(value, str))


def _assert_multiplicity(
    result, peak: int, baseline_peak: int, flag: str, limit: int, bound: int, delta: int
) -> None:
    assert _retained_chars(result) <= limit
    assert "fields_truncated" in result.flags
    assert flag in result.flags
    assert peak < bound, f"multiplicity peaked at {peak} bytes"
    assert peak < baseline_peak + delta, f"baseline {baseline_peak}, multiplicity {peak}"


def test_schema_multiplicity_is_bounded_by_shared_value_budget():
    """100 fields over 10 records must not multiply retained copies across the shared budget."""
    html = "".join(
        "<div class='record'><div class='body'>" + "x" * 100_000 + "</div></div>" for _ in range(10)
    )
    fields = tuple(FieldSpec(name=f"f{index}", selector=".body") for index in range(100))
    baseline_peak, peak, result = _multiplicity_peaks(html, fields)
    _assert_multiplicity(
        result, peak, baseline_peak, "text_capped", ExtractLimits().max_text_chars, 8_000_000, 2_000_000
    )
    assert result.truncated is True


def test_schema_attr_multiplicity_retains_within_shared_budget():
    """100 ATTR fields over records must retain at most the shared value budget."""
    attr = "y" * 100_000
    html = "".join(f"<div class='record' data-v='{attr}'></div>" for _ in range(10))
    fields = tuple(
        FieldSpec(name=f"f{index}", selector=".record", kind=FieldKind.ATTR, attribute="data-v")
        for index in range(100)
    )
    limits = ExtractLimits(max_text_chars=5_000, max_attr_chars=1_000)
    baseline_peak, peak, result = _multiplicity_peaks(html, fields, limits)
    _assert_multiplicity(
        result, peak, baseline_peak, "attr_capped", limits.max_text_chars, 8_000_000, 2_000_000
    )


def test_schema_markdown_multiplicity_is_bounded_by_shared_budget():
    """Repeated MARKDOWN fields must not retain per-field 200k markdown copies past the budget."""
    html = "<div class='record'><div class='body'>" + "q" * 500_000 + "</div></div>"
    fields = tuple(
        FieldSpec(name=f"f{index}", selector=".body", kind=FieldKind.MARKDOWN) for index in range(10)
    )
    baseline_peak, peak, result = _multiplicity_peaks(html, fields)
    _assert_multiplicity(
        result,
        peak,
        baseline_peak,
        "markdown_capped",
        ExtractLimits().max_text_chars,
        8_000_000,
        3_000_000,
    )


def _assert_grid_bounded(result, peak: int, bound: int, label: str) -> None:
    slots = sum(len(row) for grid in result.tables for row in grid)
    assert slots <= ExtractLimits().max_table_chars
    assert "table_capped" in result.flags
    assert result.truncated is True
    assert peak < bound, f"{label} peaked at {peak} bytes"


def test_ragged_table_padding_charges_expanded_grid_slots():
    """Kills: uncharged ragged-row padding turning tiny rows into millions of slots."""
    table = "<table><tr>" + "<td></td>" * 100 + "</tr>" + "<tr><td></td></tr>" * 999 + "</table>"
    peak, result = _peak_of(lambda: extract((table * 50).encode(), "text/html"))
    _assert_grid_bounded(result, peak, 12_000_000, "ragged tables")


def test_nested_srcdoc_iframes_share_one_table_grid_budget():
    """Kills: fresh TableCollector budget per srcdoc iframe multiplying nested tables."""
    table = "<table>" + ('<tr><td colspan="100"></td></tr>' * 1000) + "</table>"
    frame = "<iframe srcdoc='" + table * 5 + "'></iframe>"
    html = ("<html><body>" + frame * 5 + "</body></html>").encode()
    peak, result = _peak_of(lambda: extract(html, "text/html"))
    _assert_grid_bounded(result, peak, 10_000_000, "nested frame tables")
