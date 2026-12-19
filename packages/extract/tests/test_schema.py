"""Schema-driven field extraction from HTML (Slice 10).

CSS-selector based fields over a bounded DOM, with record containers.
"""

from __future__ import annotations

from html import escape

import pytest

from crawlutron_extract import ExtractLimits, Quality, extract_records
from crawlutron_extract.models import Extraction
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema


def _f(name: str, selector: str, kind: FieldKind = FieldKind.TEXT, **kwargs) -> FieldSpec:
    return FieldSpec(name=name, selector=selector, kind=kind, **kwargs)


def _s(record: str | None, *fields: FieldSpec) -> Schema:
    return Schema(record=record, fields=fields)


def _extract_schema(html: str | bytes, record: str | None, *fields: FieldSpec, **kwargs) -> Extraction:
    return extract_records(html, _s(record, *fields), **kwargs)


def test_schema_basic_text():
    """Basic TEXT field extraction from a single record."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title"))
    assert result.records == ({"title": "Hello"},)
    assert result.quality == Quality.MEDIUM


def test_schema_multiple_fields():
    """Multiple fields extracted from a single record."""
    html = b"<div class='record'><span class='title'>Hello</span><span class='desc'>World</span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title"), _f("desc", ".desc"))
    assert result.records == ({"title": "Hello", "desc": "World"},)


def test_schema_multiple_records():
    """Multiple record containers each produce a record."""
    html = b"""
    <div class='record'><span class='title'>First</span></div>
    <div class='record'><span class='title'>Second</span></div>
    """
    result = _extract_schema(html, ".record", _f("title", ".title"))
    assert result.records == ({"title": "First"}, {"title": "Second"})


def test_schema_many_fields():
    """many=True collects every match."""
    html = b"<div class='record'><li class='item'>A</li><li class='item'>B</li><li class='item'>C</li></div>"
    result = _extract_schema(html, ".record", _f("items", ".item", many=True))
    assert result.records == ({"items": ("A", "B", "C")},)


def test_schema_required_field_missing():
    """Required field missing → schema_required_missing flag."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title"), _f("desc", ".desc", required=True))
    assert result.records == ({"title": "Hello"},)
    assert "schema_required_missing" in result.flags


def test_schema_number_coercion():
    """NUMBER kind coerces text to float."""
    html = b"<div class='record'><span class='price'>42.5</span></div>"
    result = _extract_schema(html, ".record", _f("price", ".price", kind=FieldKind.NUMBER))
    assert result.records == ({"price": 42.5},)


def test_schema_integer_coercion():
    """INTEGER kind coerces text to int."""
    html = b"<div class='record'><span class='count'>42</span></div>"
    result = _extract_schema(html, ".record", _f("count", ".count", kind=FieldKind.INTEGER))
    assert result.records == ({"count": 42},)


def test_schema_number_unparseable_required():
    """NUMBER field with unparseable text and required=True → schema_required_missing."""
    html = b"<div class='record'><span class='price'>not a number</span></div>"
    result = _extract_schema(html, ".record", _f("price", ".price", kind=FieldKind.NUMBER, required=True))
    assert result.records == ()
    assert "schema_required_missing" in result.flags


def test_schema_link_admission():
    """LINK kind admits through safe_url."""
    html = b'<div class="record"><a class="link" href="/page">Link</a></div>'
    result = _extract_schema(
        html,
        ".record",
        _f("link", ".link", kind=FieldKind.LINK, attribute="href"),
        url="https://example.com/",
    )
    assert result.records == ({"link": "https://example.com/page"},)


def test_schema_link_refused():
    """LINK kind refuses unsafe URLs."""
    html = b'<div class="record"><a class="link" href="javascript:alert(1)">Link</a></div>'
    result = _extract_schema(html, ".record", _f("link", ".link", kind=FieldKind.LINK, attribute="href"))
    assert result.records == ()


def test_schema_link_absolute_href_needs_no_base():
    """The door admits an absolute href even when the document has no base URL."""
    html = b'<div class="record"><a class="link" href="https://e.test/page">Link</a></div>'
    result = _extract_schema(html, ".record", _f("link", ".link", kind=FieldKind.LINK))
    assert result.records == ({"link": "https://e.test/page"},)


def test_schema_attr_extraction():
    """ATTR kind extracts an attribute value."""
    html = b'<div class="record"><img class="img" src="image.png" alt="Image"></div>'
    result = _extract_schema(html, ".record", _f("src", ".img", kind=FieldKind.ATTR, attribute="src"))
    assert result.records == ({"src": "image.png"},)


def test_schema_attr_of_a_url_named_attribute_is_masked():
    """ATTR is a caller-visible sink: a credential-bearing href arrives masked (#920)."""
    html = b'<div class="record"><a class="a" href="https://e.test/x?token=TOK#frag">l</a></div>'
    result = _extract_schema(html, ".record", _f("h", ".a", kind=FieldKind.ATTR, attribute="href"))
    assert result.records == ({"h": "https://e.test/x?token=[REDACTED]#frag"},)


@pytest.mark.parametrize(("tag", "attribute"), [("a", "href"), ("div", "srcdoc")])
def test_schema_attr_of_an_absent_carrier_attribute_is_omitted(tag: str, attribute: str):
    """The None return precedes every vocabulary door: an absent carrier is omitted (#920)."""
    html = f'<div class="record"><{tag} class="a">l</{tag}></div>'
    result = _extract_schema(html, ".record", _f("h", ".a", kind=FieldKind.ATTR, attribute=attribute))
    assert result.records == ()


@pytest.mark.parametrize(
    ("tag", "attribute"),
    [("a", "href"), ("img", "src"), ("form", "action")],
)
def test_schema_attr_of_every_url_carrier_attribute_is_masked(tag: str, attribute: str):
    """The vocabulary is the carriers' own: each URL-named attribute takes the mask door."""
    html = f'<div class="record"><{tag} class="t" {attribute}="https://e.test/x?token=TOK"></{tag}></div>'
    result = _extract_schema(html, ".record", _f("v", ".t", kind=FieldKind.ATTR, attribute=attribute))
    assert result.records == ({"v": "https://e.test/x?token=[REDACTED]"},)


@pytest.mark.parametrize("tag", ["div", "iframe"])
def test_schema_attr_of_a_document_valued_attribute_keeps_its_bytes(tag: str):
    """srcdoc is a document, not a URL: its spans mask, its bytes never URL-encode (#920)."""
    document = "<p>line one</p>\n<a href='https://e.test/x?token=TOK'>l</a>"
    html = f'<div class="record"><{tag} class="f" srcdoc="{escape(document, quote=True)}"></{tag}></div>'
    result = _extract_schema(html, ".record", _f("d", ".f", kind=FieldKind.ATTR, attribute="srcdoc"))
    assert result.records == ({"d": "<p>line one</p>\n<a href='https://e.test/x?token=[REDACTED]'>l</a>"},)


def test_schema_attr_of_a_non_url_attribute_stays_raw():
    """Quiet row: the URL vocabulary is exact, so a plain attribute keeps its bytes."""
    html = b'<div class="record"><span class="s" data-id="node-7">x</span></div>'
    result = _extract_schema(html, ".record", _f("d", ".s", kind=FieldKind.ATTR, attribute="data-id"))
    assert result.records == ({"d": "node-7"},)


def test_schema_attr_of_a_benign_url_keeps_its_value():
    """Quiet row: masking rewrites only secret pairs, so a benign URL is unchanged."""
    html = b'<div class="record"><a class="a" href="https://e.test/x?zipcode=90210#top">l</a></div>'
    result = _extract_schema(html, ".record", _f("h", ".a", kind=FieldKind.ATTR, attribute="href"))
    assert result.records == ({"h": "https://e.test/x?zipcode=90210#top"},)


def test_schema_link_carries_a_masked_url():
    """The LINK carrier is caller-visible too: a credential-bearing href is masked (#920)."""
    html = b'<div class="record"><a class="link" href="https://e.test/x?token=TOK">l</a></div>'
    result = _extract_schema(
        html, ".record", _f("link", ".link", kind=FieldKind.LINK, attribute="href"), url="https://e.test/"
    )
    assert result.records == ({"link": "https://e.test/x?token=[REDACTED]"},)


def test_schema_invalid_selector():
    """Unsupported selector → selector_invalid flag and no records."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title::unknown"))
    assert result.records == ()
    assert "selector_invalid" in result.flags


def test_schema_no_records():
    """Selector matching nothing → empty records, quality=LOW."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    result = _extract_schema(html, ".nonexistent", _f("title", ".title"))
    assert result.records == ()
    assert result.quality == Quality.LOW


def test_schema_no_record_selector():
    """record=None means whole document is one record."""
    html = b"<div><span class='title'>Hello</span></div>"
    result = _extract_schema(html, None, _f("title", ".title"))
    assert result.records == ({"title": "Hello"},)


def test_schema_determinism():
    """Deterministic output."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    limits = ExtractLimits()
    result = _extract_schema(html, ".record", _f("title", ".title"), limits=limits)
    result2 = _extract_schema(html, ".record", _f("title", ".title"), limits=limits)
    assert result == result2


def test_schema_child_combinator():
    """Child combinator (>) selects direct children."""
    html = b"<div class='record'><span class='title'><span class='inner'>Nested</span></span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title > span"))
    assert result.records == ({"title": "Nested"},)


def test_schema_adjacent_combinator():
    """Adjacent combinator (+) selects the next sibling."""
    html = b"<div class='record'><span class='first'>First</span><span class='second'>Second</span></div>"
    result = _extract_schema(html, ".record", _f("second", ".first + span"))
    assert result.records == ({"second": "Second"},)


def test_schema_comma_list():
    """Comma-separated selector list matches any."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title, .heading"))
    assert result.records == ({"title": "Hello"},)


def test_schema_first_child():
    """:first-child matches the first element child."""
    html = b"<div class='record'><span class='first'>First</span><span class='second'>Second</span></div>"
    result = _extract_schema(html, ".record", _f("first", "span:first-child"))
    assert result.records == ({"first": "First"},)


def test_schema_last_child():
    """:last-child matches the last element child."""
    html = b"<div class='record'><span class='first'>First</span><span class='second'>Second</span></div>"
    result = _extract_schema(html, ".record", _f("last", "span:last-child"))
    assert result.records == ({"last": "Second"},)


def test_schema_nth_child():
    """:nth-child(n) matches the nth element child."""
    html = (
        b"<div class='record'><span class='a'>A</span><span class='b'>B</span><span class='c'>C</span></div>"
    )
    result = _extract_schema(html, ".record", _f("second", "span:nth-child(2)"))
    assert result.records == ({"second": "B"},)


def test_schema_not_selector():
    """:not(simple) excludes matching elements."""
    html = b"<div class='record'><span class='keep'>Keep</span><span class='drop'>Drop</span></div>"
    result = _extract_schema(html, ".record", _f("kept", "span:not(.drop)", many=True))
    assert result.records == ({"kept": ("Keep",)},)


def test_schema_records_truncated():
    """max_records cap truncates records."""
    html = "".join(f"<div class='record'><span class='title'>Item {i}</span></div>" for i in range(5))
    limits = ExtractLimits(max_records=2)
    result = _extract_schema(html, ".record", _f("title", ".title"), limits=limits)
    assert len(result.records) == 2
    assert "records_truncated" in result.flags
    assert result.truncated is True


def test_schema_fields_truncated():
    """max_fields_per_record cap truncates fields."""
    html = (
        b"<div class='record'><span class='f1'>1</span>"
        b"<span class='f2'>2</span><span class='f3'>3</span></div>"
    )
    limits = ExtractLimits(max_fields_per_record=2)
    result = _extract_schema(
        html,
        ".record",
        _f("f1", ".f1"),
        _f("f2", ".f2"),
        _f("f3", ".f3"),
        limits=limits,
    )
    assert len(result.records[0]) == 2
    assert "fields_truncated" in result.flags
    assert result.truncated is True


def test_schema_quality_failed_no_records():
    """No records → quality=LOW."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    result = _extract_schema(html, ".nonexistent", _f("title", ".title"))
    assert result.quality == Quality.LOW


def test_schema_markdown_renders():
    """MARKDOWN routes through the markdown emitter (emphasis, list, link content)."""
    html = b"<p><em>x</em> <ul><li>a</li><li>b</li></ul> <a href=/u>link</a></p>"
    result = _extract_schema(html, None, _f("m", "p", kind=FieldKind.MARKDOWN))
    assert len(result.records) == 1
    md = result.records[0]["m"]
    assert isinstance(md, str)
    assert "*x*" in md
    assert "- a" in md
    assert "- b" in md
    assert "link" in md


def test_schema_link_honours_base_href():
    """LINK resolves against a document <base href>, not just the url argument."""
    html = b'<base href="https://example.com/base/"><a href="page">L</a>'
    result = _extract_schema(html, None, _f("l", "a", kind=FieldKind.LINK), url="https://example.com/")
    assert result.records == ({"l": "https://example.com/base/page"},)


def test_schema_link_resolves_against_document_base_without_url():
    """LINK resolves against a document <base href> even with no url argument."""
    html = (
        '<html><head><base href="https://cdn.example.com/dir/">'
        '</head><body><div class="r"><a class="lnk" href="p.html">L</a></div></body></html>'
    )
    result = _extract_schema(html, "div.r", _f("u", "a.lnk", kind=FieldKind.LINK))
    assert result.records == ({"u": "https://cdn.example.com/dir/p.html"},)


def test_schema_link_document_base_wins_over_url():
    """When a document <base href> and url disagree, the document base wins."""
    html = (
        '<html><head><base href="https://cdn.example.com/dir/">'
        '</head><body><div class="r"><a class="lnk" href="p.html">L</a></div></body></html>'
    )
    result = _extract_schema(
        html, "div.r", _f("u", "a.lnk", kind=FieldKind.LINK), url="https://other.example.com/"
    )
    assert result.records == ({"u": "https://cdn.example.com/dir/p.html"},)


def test_schema_record_selector_one_record_per_matching_element():
    """Every record selector over a document yields one record per matching element."""
    h = "<html><body><p>x</p></body></html>"
    for sel in ("html", "body", "p"):
        result = _extract_schema(h, sel, _f("t", "p", kind=FieldKind.TEXT))
        assert result.records == ({"t": "x"},), sel


def test_schema_duplicate_field_names_refused():
    """Duplicate field names are refused at Schema construction, naming the field."""
    try:
        Schema(record=None, fields=(_f("x", ".a"), _f("x", ".b")))
    except ValueError as exc:
        assert "x" in str(exc)
    else:
        raise AssertionError("duplicate field names were not refused")


def test_schema_empty_document_no_records():
    """record=None with no matching field yields no records and never raises quality."""
    html = b"<div>nothing here</div>"
    result = _extract_schema(html, None, _f("t", ".missing"))
    assert result.records == ()
    assert result.quality == Quality.LOW


def test_schema_record_selector_list_applies_every_selector():
    """Every declared record selector produces records; the first is not the whole list."""
    html = (
        b"<div class='primary'><span class='title'>First</span></div>"
        b"<div class='secondary'><span class='title'>Second</span></div>"
    )
    result = _extract_schema(html, ".primary, .secondary", _f("title", ".title"))
    assert result.records == ({"title": "First"}, {"title": "Second"})


def test_schema_field_selector_list_applies_every_selector():
    """A later field selector can be the only one that matches in a record."""
    html = b"<div class='record'><span class='heading'>Headline</span></div>"
    result = _extract_schema(html, ".record", _f("title", ".title, .heading"))
    assert result.records == ({"title": "Headline"},)


def test_schema_empty_selector_declaration_is_refused():
    """An empty selector declaration is a typed refusal at both doors, never an IndexError."""
    html = b"<div class='record'><span class='title'>Hello</span></div>"
    field_refusal = _extract_schema(html, ".record", _f("title", ""))
    assert field_refusal.records == ()
    assert field_refusal.quality == Quality.FAILED
    assert "selector_invalid" in field_refusal.flags
    record_refusal = _extract_schema(html, "", _f("title", ".title"))
    assert record_refusal.records == ()
    assert "selector_invalid" in record_refusal.flags


def test_schema_text_field_over_a_secret_textarea_omits_the_body():
    """A TEXT sink cannot read a secret body: the DOM pass drops it (#1948)."""
    html = b'<div class="record"><textarea class="t" name="password">hunter2</textarea></div>'
    result = _extract_schema(html, ".record", _f("t", ".t"))
    assert result.records == ({"t": ""},)


def test_schema_reports_a_withheld_value_on_its_own_channel():
    """The marker is a flag, never in-band text a caller could confuse with a page (#1951)."""
    html = b'<div class="record"><textarea class="t" name="password">hunter2</textarea></div>'
    result = _extract_schema(html, ".record", _f("t", ".t"))
    assert "secret_value_withheld" in result.flags
    assert "hunter2" not in str(result.records)


def test_schema_a_page_that_literally_says_redacted_is_not_a_withhold():
    """Quiet row: a literal body is data, and it carries no withhold flag (#1951)."""
    html = b'<div class="record"><span class="t">[REDACTED]</span></div>'
    result = _extract_schema(html, ".record", _f("t", ".t"))
    assert result.records == ({"t": "[REDACTED]"},)
    assert "secret_value_withheld" not in result.flags


def test_schema_value_attribute_over_a_secret_input_is_omitted():
    """An ATTR sink over a withheld value reads no value, and the flag says why (#1951)."""
    html = (
        b'<div class="record"><input class="t" type="hidden" name="redirect" value="/step2">'
        b'<span class="n">note</span></div>'
    )
    result = _extract_schema(
        html,
        ".record",
        _f("t", ".t", kind=FieldKind.ATTR, attribute="value"),
        _f("n", ".n"),
    )
    assert result.records == ({"n": "note"},)
    assert "secret_value_withheld" in result.flags


def test_schema_value_attribute_over_a_secret_select_is_omitted():
    """An ATTR sink cannot read a secret select's own ``value`` either (#1948).

    The select branch may only withhold options, never skip the attribute cleanup
    the generic secret-control branch performs.
    """
    html = (
        b'<div class="record"><select class="t" name="password" value="S3CRET">'
        b'<option>amber</option></select><span class="n">note</span></div>'
    )
    result = _extract_schema(
        html,
        ".record",
        _f("t", ".t", kind=FieldKind.ATTR, attribute="value"),
        _f("n", ".n"),
    )
    assert result.records == ({"n": "note"},)
    assert "secret_value_withheld" in result.flags


def test_schema_markdown_field_over_a_secret_textarea_renders_no_body():
    """render_markdown re-walks the subtree, so the omission must live in the DOM (#1948)."""
    html = b'<div class="record"><textarea class="m" name="token">hunter2</textarea></div>'
    result = _extract_schema(html, ".record", _f("m", ".m", kind=FieldKind.MARKDOWN))
    assert "hunter2" not in str(result.records)


def test_schema_markdown_field_over_a_benign_textarea_renders_verbatim():
    """Quiet row: an ordinary textarea still renders its body."""
    html = b'<div class="record"><textarea class="m" name="notes">hello</textarea></div>'
    result = _extract_schema(html, ".record", _f("m", ".m", kind=FieldKind.MARKDOWN))
    assert result.records == ({"m": "hello"},)


def test_schema_attr_of_a_secret_control_carries_no_value():
    """An ATTR sink cannot bypass the pass: a hidden input's value is gone (#1948)."""
    html = b'<div class="record"><input class="h" type="hidden" name="csrf" value="TOK-SECRET"></div>'
    result = _extract_schema(html, ".record", _f("v", ".h", kind=FieldKind.ATTR, attribute="value"))
    assert "TOK-SECRET" not in repr(result.records)


def test_schema_attr_of_a_frame_src_is_masked_and_keeps_its_fragment():
    """The frame carrier takes the same door at the DOM edge, fragment included (#1948)."""
    html = b'<div class="record"><iframe class="f" src="https://e.test/x?token=TOK#frag"></iframe></div>'
    result = _extract_schema(html, ".record", _f("src", ".f", kind=FieldKind.ATTR, attribute="src"))
    assert result.records == ({"src": "https://e.test/x?token=[REDACTED]#frag"},)


def test_schema_pathological_selectors_fail_without_raising():
    """Pathological selectors report selector_invalid and never escape extract_records."""
    html = "<div class='record'><p>hi</p></div>"
    for selector in (
        ":not(" * 350 + "p" + ")" * 350,
        f"p:nth-child({'9' * 5000})",
    ):
        result = _extract_schema(html, ".record", _f("x", selector))
        assert result.quality == Quality.FAILED
        assert "selector_invalid" in result.flags
