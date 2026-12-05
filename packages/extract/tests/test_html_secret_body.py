"""A secret control's body is withheld, bounded and reported when it never closes (#1940)."""

from __future__ import annotations

import json

from crawlutron_extract import extract

_UNCLOSED = b'<html><body><textarea type="hidden" name="csrf">tok</body></html>'


def test_an_unclosed_secret_textarea_reports_the_loss_it_causes():
    """An unclosed textarea swallows the rest as its value, so the caller needs the flag."""
    result = extract(_UNCLOSED, "text/html")
    assert result.text == ""
    assert result.flags == ["form_value_withheld", "secret_text_unclosed"]


def test_a_mismatched_end_tag_closes_the_frame_it_names_not_the_topmost_one():
    """An unclosed child cannot strand its parent's counter, which would hide the page (#1940)."""
    result = extract(b"<aside><div></aside><p>body text</p>", "text/html")
    assert "body text" in result.text


def test_a_void_element_inside_a_secret_textarea_does_not_swallow_the_page():
    """The real end tag still closes after a void element, and no flag is raised."""
    html = b'<textarea type="hidden" name="csrf">tok<br><img src="/i.png"></textarea><p>after</p>'
    result = extract(html, "text/html")
    assert "after" in result.text
    assert "tok" not in result.text
    assert "secret_text_unclosed" not in result.flags


def test_a_homoglyph_control_name_withholds_its_value():
    """A Cyrillic a in "password" reads as the same name, so the value is withheld (#1948)."""
    result = extract('<input name="p\u0430ssword" value="hunter2">'.encode(), "text/html")
    assert result.flags == ["form_value_withheld"]
    assert "hunter2" not in json.dumps(result.forms)


def test_a_non_ascii_name_outside_the_roster_keeps_its_value():
    """Quiet row: a name that merely is not ASCII is caller-visible data, not a secret (#1948)."""
    result = extract(b'<input name="nombre" value="Ada">', "text/html")
    assert result.forms[0]["fields"][0]["value"] == "Ada"
    assert result.flags == []


def test_a_closed_secret_textarea_leaves_surrounding_text_intact():
    """Quiet row: closing the control returns the rest of the page, with no flag."""
    html = b'<p>before</p><textarea type="hidden" name="csrf">tok</textarea><p>after</p>'
    result = extract(html, "text/html")
    assert "before" in result.text and "after" in result.text
    assert "secret_text_unclosed" not in result.flags


def test_the_flag_separates_an_unclosed_secret_from_a_genuinely_empty_page():
    """Two empty results differ only by the flag: suppression is reported, not silent."""
    suppressed = extract(_UNCLOSED, "text/html")
    empty = extract(b"<html><body></body></html>", "text/html")
    assert suppressed.text == empty.text == ""
    assert "secret_text_unclosed" in suppressed.flags
    assert "secret_text_unclosed" not in empty.flags


def test_an_untyped_textarea_named_password_is_secret():
    """A control named like the URL door's vocabulary is secret with no type at all (#1940)."""
    result = extract(b'<textarea name="password">hunter2</textarea>', "text/html")
    field = result.forms[0]["fields"][0]
    assert field["name"] == "password"
    assert "value" not in field
    assert "hunter2" not in result.text and "hunter2" not in result.markdown


def test_a_secret_control_is_dropped_never_masked():
    """The value key is absent: a secret control is dropped, never a masked f-string (#1940)."""
    result = extract(b'<textarea name="csrf">s3cret</textarea>', "text/html")
    field = result.forms[0]["fields"][0]
    assert field["name"] == "csrf"
    assert "value" not in field


def test_a_secret_select_option_and_button_drop_their_values():
    """Name-keyed secrecy covers the select, its options, and a button alike (#1940)."""
    html = b'<form><select name="password"><option value="TOK">a</option></select>'
    html += b'<button name="csrf" value="TOK2">b</button></form>'
    fields = extract(html, "text/html").forms[0]["fields"]
    assert [field.get("value") for field in fields] == [None, None]
    assert fields[1]["name"] == "csrf"


def test_a_benign_code_named_textarea_is_not_redacted_in_the_dom():
    """The narrowed vocabulary protects the DOM pass too: a zipcode body is page text."""
    result = extract(b'<textarea name="zipcode">90210</textarea>', "text/html")
    assert result.forms[0]["fields"][0]["value"] == "90210"
    assert "90210" in result.text
    assert result.flags == []
