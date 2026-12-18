"""Cap boundaries for schema fields, metadata, links and sink text/markdown.

Every row names the mutant it kills so a missing cap or flag cannot green.
"""

from __future__ import annotations

from crawlutron_extract import ExtractLimits, extract, extract_records
from crawlutron_extract.html_text import TextSink
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema


def _schema(*fields: FieldSpec) -> Schema:
    return Schema(record=".record", fields=fields)


def _two_json_ld(first: str, second: str) -> bytes:
    return (
        f'<script type="application/ld+json">{first}</script>'
        f'<script type="application/ld+json">{second}</script>'
    ).encode()


def test_schema_text_fields_share_one_bounded_value_budget():
    """Kills: per-field cap copies retaining max_fields_per_record copies past one budget."""
    fields = tuple(FieldSpec(name=f"f{index}", selector=".body") for index in range(10))
    html = "<div class='record'><div class='body'>" + "x" * 500_000 + "</div></div>"
    result = extract_records(html, _schema(*fields), limits=ExtractLimits(max_text_chars=100))
    assert len(result.records) == 1
    assert result.records[0]["f0"] == "x" * 100
    total = sum(len(value) for value in result.records[0].values() if isinstance(value, str))
    assert total == 100
    assert result.flags.count("text_capped") == 1
    assert result.flags.count("fields_truncated") == 1
    assert result.truncated is True
    default = extract_records(html, _schema(*fields))
    assert len(default.records) == 1
    assert default.records[0]["f0"] == "x" * 100_000
    default_total = sum(len(value) for value in default.records[0].values() if isinstance(value, str))
    assert default_total == 100_000
    assert "fields_truncated" in default.flags
    assert default.truncated is True


def test_schema_shared_budget_exact_is_unflagged():
    """Quiet row: fields summing exactly to the shared budget are whole and unflagged."""
    limits = ExtractLimits(max_text_chars=10)
    schema = _schema(FieldSpec("a", ".a"), FieldSpec("b", ".b"))
    result = extract_records(
        "<div class='record'><span class='a'>abcde</span><span class='b'>fghij</span></div>",
        schema,
        limits=limits,
    )
    assert result.records == ({"a": "abcde", "b": "fghij"},)
    assert result.flags == []
    assert result.truncated is False


def test_schema_text_exact_cap_is_unflagged_and_over_cap_flags():
    """Kills: off-by-one cap slicing or flagging at the exact boundary."""
    field = FieldSpec(name="t", selector=".t")
    limits = ExtractLimits(max_text_chars=5)
    exact = extract_records(
        "<div class='record'><span class='t'>abcde</span></div>", _schema(field), limits=limits
    )
    assert exact.records == ({"t": "abcde"},)
    assert exact.flags == []
    assert exact.truncated is False
    over = extract_records(
        "<div class='record'><span class='t'>abcdef</span></div>", _schema(field), limits=limits
    )
    assert over.records == ({"t": "abcde"},)
    assert over.flags == ["text_capped"]
    assert over.truncated is True


def test_schema_attr_fields_are_capped_and_flag_attr_capped():
    """Kills: returning a raw schema ATTR value past max_attr_chars."""
    attr = "y" * 500_000
    html = f"<div class='record' data-v='{attr}'></div>"
    fields = tuple(FieldSpec(f"f{i}", ".record", FieldKind.ATTR, "data-v") for i in range(10))
    result = extract_records(html, _schema(*fields))
    assert all(result.records[0][f"f{index}"] == "y" * 1000 for index in range(10))
    assert result.flags.count("attr_capped") == 1
    assert result.truncated is True


def test_schema_attr_exact_cap_is_unflagged_and_over_cap_flags():
    """Kills: slicing at the wrong boundary or omitting attr_capped on overflow."""
    field = FieldSpec(name="v", selector=".record", kind=FieldKind.ATTR, attribute="data-v")
    limits = ExtractLimits(max_attr_chars=4)
    exact = extract_records("<div class='record' data-v='abcd'></div>", _schema(field), limits=limits)
    assert exact.records == ({"v": "abcd"},)
    assert exact.flags == []
    assert exact.truncated is False
    over = extract_records("<div class='record' data-v='abcde'></div>", _schema(field), limits=limits)
    assert over.records == ({"v": "abcd"},)
    assert over.flags == ["attr_capped"]
    assert over.truncated is True


def test_schema_attr_redacts_before_capping_a_secret_url():
    """Kills: capping an attribute before masking, which leaks a truncated token."""
    limits = ExtractLimits(max_attr_chars=30)
    href = "https://e.test/x?token=TOPSECRET&pad=" + "z" * 100
    field = FieldSpec(name="h", selector=".record", kind=FieldKind.ATTR, attribute="href")
    html = f"<div class='record' href='{href}'></div>"
    result = extract_records(html, _schema(field), limits=limits)
    value = result.records[0]["h"]
    assert isinstance(value, str)
    assert len(value) == 30
    assert "TOPSECRET" not in value
    assert "attr_capped" in result.flags


def test_metadata_description_is_capped_with_metadata_capped_flag():
    """Kills: storing a raw meta content attribute in metadata."""
    limits = ExtractLimits(max_attr_chars=10)
    result = extract(
        b'<meta name="description" content="' + b"d" * 100 + b'"><p>x</p>',
        "text/html",
        limits=limits,
    )
    assert result.metadata["description"] == "d" * 10
    assert result.flags.count("metadata_capped") == 1
    assert result.truncated is True
    exact = extract(
        b'<meta name="description" content="' + b"d" * 10 + b'"><p>x</p>',
        "text/html",
        limits=limits,
    )
    assert exact.metadata["description"] == "d" * 10
    assert "metadata_capped" not in exact.flags
    assert exact.truncated is False


def test_metadata_description_amplification_is_bounded():
    """Kills: retaining a 500KB description attribute verbatim at default limits."""
    result = extract(
        b'<meta name="description" content="' + b"d" * 500_000 + b'"><p>x</p>',
        "text/html",
    )
    assert len(result.metadata["description"]) == 1000
    assert "metadata_capped" in result.flags
    assert result.truncated is True


def test_metadata_json_ld_is_capped_with_metadata_capped_flag():
    """Kills: storing a capped/truncated JSON-LD block or its unvalidated prefix."""
    payload = '{"headline":"' + "j" * 200 + '"}'
    html = f'<script type="application/ld+json">{payload}</script>'.encode()
    limits = ExtractLimits(max_text_chars=20)
    result = extract(html, "text/html", limits=limits)
    assert "json_ld" not in result.metadata
    assert "metadata_capped" in result.flags
    assert result.truncated is True
    exact = extract(html, "text/html", limits=ExtractLimits(max_text_chars=len(payload)))
    assert exact.metadata["json_ld"] == payload
    assert "metadata_capped" not in exact.flags
    assert exact.truncated is False


def test_metadata_json_ld_malformed_large_block_is_dropped_and_flagged():
    """Kills: the capped JSON-LD arm skipping validation for a malformed large block."""
    malformed = '{"headline":"' + "j" * 200
    html = f'<script type="application/ld+json">{malformed}</script>'.encode()
    result = extract(html, "text/html", limits=ExtractLimits(max_text_chars=20))
    assert "json_ld" not in result.metadata
    assert "metadata_capped" in result.flags
    assert result.truncated is True


def test_metadata_json_ld_valid_large_block_is_dropped_per_contract():
    """Kills: storing a valid JSON-LD block larger than max_text_chars as a truncated prefix."""
    payload = '{"headline":"' + "j" * 150_000 + '"}'
    html = f'<script type="application/ld+json">{payload}</script>'.encode()
    result = extract(html, "text/html")
    assert "json_ld" not in result.metadata
    assert "metadata_capped" in result.flags
    assert result.truncated is True


def test_metadata_json_ld_blocks_share_one_total_budget():
    """Kills: per-block caps that join multiple blocks past max_text_chars."""
    first = '{"a":"' + "a" * 10 + '"}'
    second = '{"b":"' + "b" * 10 + '"}'
    limits = ExtractLimits(max_text_chars=len(first) + 1 + 5)
    result = extract(_two_json_ld(first, second), "text/html", limits=limits)
    assert result.metadata["json_ld"] == first
    assert "metadata_capped" in result.flags
    assert result.truncated is True


def test_metadata_json_ld_exhausted_shared_budget_drops_later_block():
    """Kills: admitting a later JSON-LD block once the shared budget is already spent."""
    first = '{"a":"' + "a" * 10 + '"}'
    second = '{"b":"' + "b" * 10 + '"}'
    html = _two_json_ld(first, second)
    result = extract(html, "text/html", limits=ExtractLimits(max_text_chars=len(first)))
    assert result.metadata["json_ld"] == first
    assert "metadata_capped" in result.flags
    assert result.truncated is True


def test_metadata_irrelevant_large_attrs_are_not_capped_or_flagged():
    """Quiet row: uncaptured viewport/robots/stylesheet attrs do not trip metadata_capped."""
    html = (
        b'<meta name="viewport" content="' + b"v" * 5000 + b'">'
        b'<meta name="robots" content="' + b"r" * 5000 + b'">'
        b'<link rel="stylesheet" href="/' + b"s" * 5000 + b'">'
        b"<p>x</p>"
    )
    result = extract(html, "text/html")
    assert "viewport" not in result.metadata and "robots" not in result.metadata
    assert "metadata_capped" not in result.flags
    assert result.truncated is False


def test_cap_zero_link_sets_both_cap_flags():
    """Kills: returning from _emit_link before applying a capped link's sticky flags."""
    limits = ExtractLimits(max_text_chars=0, max_markdown_chars=0)
    result = extract(
        b'<a href="https://example.com/x">link</a>',
        "text/html",
        url="https://example.com/",
        limits=limits,
    )
    assert result.text == ""
    assert result.markdown == ""
    assert result.flags.count("text_capped") == 1
    assert result.flags.count("markdown_capped") == 1
    assert result.truncated is True


def test_text_sink_exact_caps_are_unflagged_and_over_cap_flags():
    """Kills: flagging an exactly-full CappedText or missing the over-boundary flag."""
    limits = ExtractLimits(max_text_chars=5, max_markdown_chars=5)
    exact = extract(b"<span>abcde</span>", "text/html", limits=limits)
    assert exact.text == "abcde"
    assert exact.markdown == "abcde"
    assert exact.flags == []
    assert exact.truncated is False
    over = extract(b"<span>abcdef</span>", "text/html", limits=limits)
    assert over.text == "abcde"
    assert over.markdown == "abcde"
    assert over.flags == ["text_capped", "markdown_capped"]
    assert over.truncated is True
    link = b'<a href="https://e.test/x">abcde</a>'
    link_md = "[abcde](https://e.test/x)"
    link_exact = extract(
        link,
        "text/html",
        limits=ExtractLimits(max_text_chars=5, max_markdown_chars=len(link_md)),
    )
    assert link_exact.text == "abcde"
    assert link_exact.markdown == link_md
    assert link_exact.flags == []
    assert link_exact.truncated is False


def test_text_sink_result_has_no_title_branch():
    """Kills: retaining the dead title accumulator on the text sink."""
    sink = TextSink(limits=ExtractLimits(max_text_chars=100, max_markdown_chars=100))
    sink.handle_starttag("title", {})
    sink.handle_data("Title")
    sink.handle_endtag("title")
    assert sink.result() == ("Title", "Title")
    assert not hasattr(sink, "title_capped")


def test_ragged_row_padding_over_budget_drops_table_and_flags():
    """Kills: padding a ragged final row past the remaining table grid budget."""
    limits = ExtractLimits(max_table_chars=6)
    html = b"<table><tr><td>abcd</td><td>e</td></tr><tr><td>f</td></tr></table>"
    result = extract(html, "text/html", limits=limits)
    assert result.tables == []
    assert "table_capped" in result.flags
    assert result.truncated is True


def test_empty_rows_do_not_charge_span_row_budget():
    """Kills: empty <tr> rows shifting _resolve_span into false degradation."""
    html = b"<table>" + b"<tr></tr>" * 1001 + b"<tr><td>x</td></tr></table>"
    result = extract(html, "text/html")
    assert result.tables == [[["x"]]]
    assert result.flags == []
    assert result.truncated is False


def test_empty_rows_do_not_clamp_or_drop_rowspans():
    """Kills: empty-row offsets clamping a valid rowspan and flagging truncation."""
    rows = b"<tr></tr>" * 1001
    html = b"<table>" + rows + b'<tr><td rowspan="2">x</td></tr><tr><td>y</td></tr></table>'
    result = extract(html, "text/html", limits=ExtractLimits(max_table_rows=3))
    assert result.tables == [[["x", ""], ["x", "y"]]]
    assert "table_rows_capped" not in result.flags
    assert result.truncated is False


def test_header_table_markdown_every_cut_is_exact_and_flags():
    """Kills: header/row markdown emission overshooting a cut or missing a cap flag."""
    html = b"<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
    whole = extract(html, "text/html")
    assert len(whole.markdown) > 0
    for cut in range(len(whole.markdown)):
        result = extract(html, "text/html", limits=ExtractLimits(max_markdown_chars=cut))
        assert result.markdown == whole.markdown[:cut], cut
        assert "markdown_capped" in result.flags, cut
        assert result.truncated is True, cut
    exact = extract(html, "text/html", limits=ExtractLimits(max_markdown_chars=len(whole.markdown)))
    assert exact.markdown == whole.markdown and exact.flags == []
    assert not exact.truncated


def test_schema_empty_values_charge_at_least_one_budget_unit():
    """Kills: retaining empty string values without charging the shared budget."""
    limits = ExtractLimits(max_text_chars=2)
    schema = _schema(FieldSpec("e", ".e", many=True))
    html = "<div class='record'>" + "<i class='e'></i>" * 4 + "</div>"
    result = extract_records(html, schema, limits=limits)
    assert result.records == ({"e": ("", "")},)
    assert result.flags.count("text_capped") == 1
    assert "fields_truncated" in result.flags
    assert result.truncated is True


def test_schema_link_values_are_admitted_whole_or_dropped():
    """Kills: slicing a LINK value mid-URL when the shared budget overflows."""
    url = "https://example.com/path/to/page"
    field = FieldSpec("u", ".u", FieldKind.LINK)
    html = b'<div class="record"><a class="u" href="https://example.com/path/to/page">x</a></div>'
    exact = extract_records(html, _schema(field), limits=ExtractLimits(max_text_chars=len(url)))
    assert exact.records == ({"u": url},)
    assert exact.flags == []
    assert exact.truncated is False
    under = extract_records(html, _schema(field), limits=ExtractLimits(max_text_chars=len(url) - 1))
    assert under.records == ()
    assert under.flags == ["fields_truncated", "text_capped"]
    assert under.truncated is True


def test_schema_link_multiplicity_never_slices_urls():
    """Kills: retaining partial URLs across repeated LINK fields under budget pressure."""
    url = "https://e.test/path"
    anchor = '<a class="u" href="https://e.test/path">x</a>'
    html = '<div class="record">' + anchor * 5 + "</div>"
    fields = tuple(FieldSpec(f"f{index}", ".u", FieldKind.LINK) for index in range(5))
    limits = ExtractLimits(max_text_chars=len(url) * 2 + 1)
    result = extract_records(html, _schema(*fields), limits=limits)
    assert result.records == ({"f0": url, "f1": url},)
    assert result.flags.count("text_capped") == 1
    assert "fields_truncated" in result.flags
    assert result.truncated is True


def test_schema_link_without_href_is_dropped_quietly():
    """Kills: treating a LINK match without an href as a value or failure."""
    result = extract_records(
        "<div class='record'><a class='u'>x</a></div>", _schema(FieldSpec("u", ".u", FieldKind.LINK))
    )
    assert result.records == ()
    assert result.flags == []
    assert result.truncated is False


def test_schema_numeric_values_charge_shared_budget_whole():
    """Kills: admitting numeric values past the shared value budget or slicing them."""
    html = "<div class='record'><span class='n'>42.5</span><span class='i'>123</span></div>"
    fields = (FieldSpec("n", ".n", FieldKind.NUMBER), FieldSpec("i", ".i", FieldKind.INTEGER))
    exact = extract_records(html, _schema(*fields), limits=ExtractLimits(max_text_chars=7))
    assert exact.records == ({"n": 42.5, "i": 123},)
    assert exact.flags == []
    assert exact.truncated is False
    short = extract_records(html, _schema(*fields), limits=ExtractLimits(max_text_chars=4))
    assert short.records == ({"n": 42.5},)
    assert short.flags == ["fields_truncated"]
    assert short.truncated is True


def test_schema_unparseable_integer_is_dropped_quietly():
    """Kills: coercing an unparseable INTEGER or treating it as a failure."""
    result = extract_records(
        "<div class='record'><span class='i'>abc</span></div>",
        _schema(FieldSpec("i", ".i", FieldKind.INTEGER)),
    )
    assert result.records == ()
    assert result.flags == []
    assert result.truncated is False


def test_metadata_duplicate_keys_and_empty_content_keep_first_value():
    """Kills: overwriting duplicate meta keys or storing an empty content attribute."""
    html = (
        b'<meta property="og:title" content="first">'
        b'<meta property="og:title" content="second">'
        b'<meta name="description" content="one">'
        b'<meta name="description" content="two">'
        b'<meta name="lang" content="en">'
        b'<meta name="lang" content="fr">'
        b'<meta name="author" content="">'
    )
    result = extract(html, "text/html")
    assert result.metadata["og_title"] == "first"
    assert result.metadata["description"] == "one"
    assert result.metadata["language"] == "en"
    assert "author" not in result.metadata


def test_metadata_empty_json_ld_script_is_ignored_quietly():
    """Kills: flagging or storing an empty JSON-LD script block."""
    result = extract(b'<script type="application/ld+json">   </script><p>x</p>', "text/html")
    assert "json_ld" not in result.metadata
    assert "metadata_capped" not in result.flags
    assert result.truncated is False


def test_metadata_hreflang_requires_link_href():
    """Kills: capturing hreflang from a link that carries no href."""
    html = b'<link rel="alternate" hreflang="en"><link rel="alternate" href="/en" hreflang="fr"><p>x</p>'
    result = extract(html, "text/html", url="https://example.com/")
    assert result.metadata["hreflang"] == "fr"


def test_capped_text_fast_path_preserves_collapsed_prefix_semantics():
    """Kills: CappedText dropping a leading space or flagging an exact full cap."""
    from crawlutron_extract.limits import CappedText

    capped = CappedText(5)
    for chunk in ("  a ", "  b", "", "   ", "cdef"):
        capped.append(chunk)
    assert capped.result() == "a b c"
    assert capped.capped is True
    exact = CappedText(3)
    for chunk in ("a ", " b", "  "):
        exact.append(chunk)
    assert exact.result() == "a b"
    assert exact.capped is False
