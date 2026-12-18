"""Nested table-count ceiling and lazy chunk caps for round 4 of #2423."""

from __future__ import annotations

import random
import tracemalloc

from crawlutron_extract import ExtractLimits, extract, extract_records
from crawlutron_extract.html_pass import _HTMLExtractor
from crawlutron_extract.models import Quality
from crawlutron_extract.schema import FieldSpec, Schema


def _one_table(label: str) -> str:
    return f"<table><tr><td>{label}</td></tr></table>"


def _frame(table_html: str) -> str:
    return f'<iframe srcdoc="{table_html}"></iframe>'


def _measured_peak(action):
    tracemalloc.start()
    try:
        outcome = action()
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return outcome, current, peak


def test_two_nested_frames_share_max_tables_one_ceiling():
    """Kills: merging nested tables without charging the shared table-count budget."""
    html = (_frame(_one_table("a")) + _frame(_one_table("b"))).encode()
    result = extract(html, "text/html", limits=ExtractLimits(max_tables=1))
    assert len(result.tables) == 1
    assert result.tables == [[["a"]]]
    assert result.truncated is True
    assert "table_capped" in result.flags


def test_hundred_nested_frames_cap_tables_at_default_ceiling():
    """Kills: per-collector max_tables letting 100 srcdoc frames stamp 5000 tables."""
    html = "".join(_frame(_one_table(str(index))) for index in range(100)).encode()
    result = extract(html, "text/html")
    assert len(result.tables) == ExtractLimits().max_tables
    assert result.truncated is True
    assert "table_capped" in result.flags


def test_single_frame_tables_below_ceiling_remain_quiet():
    """Quiet row: one frame carrying two tables under max_tables is un-truncated."""
    html = _frame(_one_table("a") + _one_table("b")).encode()
    result = extract(html, "text/html", limits=ExtractLimits(max_tables=5))
    assert result.tables == [[["a"]], [["b"]]]
    assert result.flags == []
    assert result.truncated is False


def test_table_ceiling_boundary_is_exact():
    """Kills: off-by-one admission refusing the exact max_tables boundary or overrun."""
    exact = "".join(_frame(_one_table(str(index))) for index in range(3)).encode()
    quiet = extract(exact, "text/html", limits=ExtractLimits(max_tables=3))
    assert len(quiet.tables) == 3
    assert quiet.flags == []
    assert quiet.truncated is False
    over = extract(
        "".join(_frame(_one_table(str(index))) for index in range(4)).encode(),
        "text/html",
        limits=ExtractLimits(max_tables=3),
    )
    assert len(over.tables) == 3
    assert "table_capped" in over.flags
    assert over.truncated is True


def test_mixed_top_level_and_nested_tables_count_one_ceiling():
    """Kills: separate top-level and nested table ceilings admitting max in each."""
    top = _one_table("a") + _one_table("b")
    single = _frame(_one_table("c"))
    exact = extract((top + single).encode(), "text/html", limits=ExtractLimits(max_tables=3))
    assert exact.tables == [[["a"]], [["b"]], [["c"]]]
    assert exact.flags == []
    assert exact.truncated is False
    over = extract(
        (top + single + _frame(_one_table("d"))).encode(),
        "text/html",
        limits=ExtractLimits(max_tables=3),
    )
    assert over.tables == [[["a"]], [["b"]], [["c"]]]
    assert "table_capped" in over.flags
    assert over.truncated is True


def test_normal_five_frame_document_is_unaffected():
    """Kills: a shared table ceiling breaking ordinary five-frame extraction."""
    html = "".join(_frame(_one_table(str(index))) for index in range(5)).encode()
    result = extract(html, "text/html")
    assert result.tables == [[[str(index)]] for index in range(5)]
    assert result.flags == []
    assert result.truncated is False


def test_frames_after_max_frames_refusal_do_not_parse_srcdoc():
    """Kills: constructing a nested extractor after frame admission is already capped."""
    html = (_frame(_one_table("A")) + _frame(_one_table("B"))).encode()
    result = extract(html, "text/html", limits=ExtractLimits(max_frames=1))
    assert result.tables == [[["A"]]]
    assert len(result.frames) == 1
    assert result.text == "A"
    assert "frames_capped" in result.flags
    assert result.truncated is True


def test_empty_tables_do_not_consume_max_tables_slots():
    """Kills: a reserved table slot leaked when an empty table stores nothing."""
    html = b"<table></table><table><tr><td>x</td></tr></table>"
    result = extract(html, "text/html", limits=ExtractLimits(max_tables=1))
    assert result.tables == [[["x"]]]
    assert result.flags == []
    assert result.truncated is False


def test_result_slices_merged_tables_past_ceiling_and_flags():
    """Kills: returning an over-ceiling merged nested table list without truncation."""
    extractor = _HTMLExtractor(ExtractLimits(max_tables=1))
    extractor._nested_tables = [[["a"]], [["b"]]]
    result = extractor.result()
    assert result["tables"] == [[["a"]]]
    assert "table_capped" in result["flags"]
    assert result["truncated"] is True


def test_shared_table_budget_refuses_tables_across_collectors():
    """Kills: removing shared table-count admission and relying only on result slicing."""
    from crawlutron_extract.html_tables import TableBudget, TableCollector

    limits = ExtractLimits(max_tables=1)
    budget = TableBudget(limits.max_table_chars, limits.max_tables)
    first = TableCollector(limits, budget)
    second = TableCollector(limits, budget)
    for collector in (first, second):
        collector.handle_starttag("table", {})
        collector.handle_starttag("tr", {})
        collector.handle_starttag("td", {})
        collector.handle_data("x")
        collector.handle_endtag("td")
        collector.handle_endtag("tr")
        collector.handle_endtag("table")
    tables1, _headers1, _flags1, _truncated1 = first.result()
    tables2, _headers2, flags2, truncated2 = second.result()
    assert tables1 == [[["x"]]]
    assert tables2 == []
    assert flags2 & 8 and truncated2 is True
    assert budget.tables_used == 1


def test_extract_selected_strips_nul_from_matched_node_text_and_markdown():
    """Kills: removing the NUL strip in TextSink.handle_data leaking NUL into a selection."""
    from crawlutron_extract.selection import Selectors, extract_selected

    result = extract_selected("<div class='x'>He\x00llo</div>", Selectors(css_selector=".x"))
    assert result.text == "Hello"
    assert "\x00" not in result.text
    assert result.markdown == "Hello"
    assert "\x00" not in result.markdown


def test_schema_dom_cap_reports_failed_quality_and_flag():
    """Kills: schema extraction returning a non-failed result when build_dom yields None."""
    schema = Schema(record=".record", fields=(FieldSpec("t", ".t"),))
    html = "<div class='record'><span class='t'>x</span></div>"
    result = extract_records(html, schema, limits=ExtractLimits(max_dom_nodes=0))
    assert result.quality is Quality.FAILED
    assert result.flags == ["schema_dom_cap"]
    assert result.truncated is True
    assert result.records == ()


def test_single_megabyte_paragraph_chunk_stays_bounded():
    """Kills: whole-chunk split/join materializing a 1MB single <p> chunk before capping."""
    html = b"<p>" + b"a" * 1_000_000 + b"</p>"
    limits = ExtractLimits(max_text_chars=100, max_markdown_chars=200)
    result, _current, peak = _measured_peak(lambda: extract(html, "text/html", limits=limits))
    assert result.text == "a" * 100
    assert result.markdown == "a" * 200
    assert result.flags == ["text_capped", "markdown_capped"]
    assert result.truncated is True
    assert peak < 1_500_000, f"paragraph chunk peaked at {peak} bytes"


def test_single_megabyte_table_cell_chunk_stays_bounded():
    """Kills: a 1MB <td> chunk materializing past max_table_cell_chars before capping."""
    html = b"<table><tr><td>" + b"b" * 1_000_000 + b"</td></tr></table>"
    limits = ExtractLimits(max_text_chars=100, max_markdown_chars=200, max_table_cell_chars=10_000)
    result, _current, peak = _measured_peak(lambda: extract(html, "text/html", limits=limits))
    assert result.tables == [[["b" * 10_000]]]
    assert result.text == "b" * 100
    assert result.markdown == "b" * 200
    assert result.flags == ["table_cell_capped", "text_capped", "markdown_capped"]
    assert result.truncated is True
    assert peak < 1_500_000, f"table cell chunk peaked at {peak} bytes"


def test_capped_text_large_append_is_lazy_and_stops_at_cap():
    """Kills: CappedText.append splitting/joining a whole 1MB chunk before capping."""
    from crawlutron_extract.limits import CappedText

    chunk = "z" * 1_000_000

    def run_wordless():
        sink = CappedText(100)
        sink.append(chunk)
        return sink.result(), sink.capped

    outcome, _current, peak = _measured_peak(run_wordless)
    assert outcome == ("z" * 100, True)
    assert peak < 200_000, f"wordless append peaked at {peak} bytes"
    spaced = "word " * 200_000

    def run_spaced():
        sink = CappedText(500)
        sink.append(spaced)
        return sink.result(), sink.capped

    outcome, _current, peak = _measured_peak(run_spaced)
    assert outcome == (" ".join(["word"] * 125)[:500], True)
    assert peak < 200_000, f"spaced append peaked at {peak} bytes"


def test_handle_data_chunks_are_bounded_by_feed_window():
    """Kills: feeding one huge slice so handle_data receives the whole document chunk."""
    from crawlutron_extract.html_pass import _FEED_WINDOW

    class Recorder(_HTMLExtractor):
        def __init__(self, limits):
            super().__init__(limits)
            self.max_data = 0

        def handle_data(self, data):
            self.max_data = max(self.max_data, len(data))
            super().handle_data(data)

    extractor = Recorder(ExtractLimits(max_text_chars=100))
    extractor.feed("<p>" + "a" * 200_000 + "</p>")
    extractor.close()
    result = extractor.result()
    assert _FEED_WINDOW == 65_536
    assert 0 < extractor.max_data <= 65_536
    assert result["text"] == "a" * 100
    assert result["truncated"] is True
    assert "text_capped" in result["flags"]


def test_capped_text_streaming_keeps_exact_collapse_and_exact_full_cap():
    """Kills: lazy whitespace scanning drifting from split-join state or exact-cap rules."""
    from crawlutron_extract.limits import CappedText

    rng = random.Random(2423)
    alphabet = ("a", "b", " ", "  ", "\n", "\t", "xyz", "")
    for trial in range(200):
        cap = rng.choice((0, 1, 2, 5, 10, 40))
        chunks = [
            "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 6))) for _ in range(rng.randint(1, 8))
        ]
        sink = CappedText(cap)
        for chunk in chunks:
            sink.append(chunk)
        collapsed = " ".join("".join(chunks).split())
        assert sink.result() == collapsed[:cap], trial
        assert sink.capped is (len(collapsed) > cap), trial
    exact = CappedText(3)
    exact.append("abc")
    exact.append("   ")
    assert exact.result() == "abc" and exact.capped is False
    over = CappedText(3)
    over.append("abc")
    over.append("   ")
    over.append("d")
    assert over.result() == "abc" and over.capped is True
    zero = CappedText(0)
    zero.append("   ")
    assert zero.result() == "" and zero.capped is False
    zero_over = CappedText(0)
    zero_over.append("   ")
    zero_over.append("x")
    assert zero_over.capped is True
    wide = CappedText(20_000)
    wide.append("a " * 5000)
    assert wide.result() == " ".join(["a"] * 5000)
    assert wide.capped is False
    continued = CappedText(20_000)
    continued.append("b" * 8192)
    assert continued.result() == "b" * 8192
