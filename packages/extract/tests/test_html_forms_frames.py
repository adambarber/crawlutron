"""HTML forms and frames parity: required, textarea, select options, frameset, srcdoc cap, sandbox."""

from __future__ import annotations

import json

import pytest

from crawlutron_extract import ExtractLimits, Quality, extract
from crawlutron_extract.html_forms_frames import FormFrameCollector


def _field_from_html(html: bytes) -> dict:
    result = extract(html, "text/html")
    return result.forms[0]["fields"][0]


def _carriers(result) -> list[str]:
    """Every caller-visible string that could copy a control's value (#1940)."""
    return [
        result.text,
        result.markdown,
        json.dumps(result.metadata),
        json.dumps(result.flags),
        json.dumps(result.links, default=str),
        json.dumps(result.frames),
        json.dumps(result.forms),
        json.dumps(result.tables),
    ]


def test_form_field_required_present():
    """required attribute is carried on the field."""
    field = _field_from_html(b'<form><input name="q" required></form>')
    assert field["name"] == "q"
    assert field["required"] == "true"


def test_form_field_required_absent():
    """A field without required records required=false."""
    field = _field_from_html(b'<form><input name="q"></form>')
    assert field["name"] == "q"
    assert field["required"] == "false"


def test_form_fields_without_form_wrapper():
    """Form controls outside a <form> still yield fields."""
    result = extract(b'<input name="q" required>', "text/html")
    assert len(result.forms) == 1
    field = result.forms[0]["fields"][0]
    assert field["name"] == "q"
    assert field["required"] == "true"


def test_textarea_content_is_value():
    """textarea element body becomes the field value."""
    result = extract(b'<textarea name="msg">hello world</textarea>', "text/html")
    field = result.forms[0]["fields"][0]
    assert field["name"] == "msg"
    assert field["value"] == "hello world"


def test_select_options_each_become_fields():
    """Every <option> becomes a field carrying the select name and value."""
    html = b'<select name="s"><option value="a">A</option><option value="b">B</option></select>'
    result = extract(html, "text/html")
    values = {f["value"] for f in result.forms[0]["fields"]}
    assert values == {"a", "b"}
    assert all(f["name"] == "s" for f in result.forms[0]["fields"])


def test_select_selected_option_marked():
    """The selected option is marked."""
    html = b'<select name="s"><option value="a">A</option><option value="b" selected>B</option></select>'
    result = extract(html, "text/html")
    by_value = {f["value"]: f for f in result.forms[0]["fields"]}
    assert by_value["b"]["selected"] == "true"
    assert by_value["a"]["selected"] == "false"


def test_frameset_frame_collected():
    """Legacy frameset/frame elements are collected like iframes."""
    html = b'<frameset><frame src="https://example.com/f1" name="f1"/></frameset>'
    result = extract(html, "text/html")
    assert len(result.frames) == 1
    assert result.frames[0]["src"] == "https://example.com/f1"
    assert result.frames[0]["name"] == "f1"


def test_iframe_sandbox_stored():
    """sandbox attribute is stored on the frame entry."""
    html = b'<iframe sandbox="allow-scripts" src="https://example.com/x"></iframe>'
    result = extract(html, "text/html")
    assert result.frames[0]["sandbox"] == "allow-scripts"


def test_iframe_srcdoc_is_not_carried_raw():
    """The raw srcdoc sub-document is not recorded; its nested text still arrives."""
    html = b'<iframe srcdoc="<p>inline</p>"></iframe>'
    result = extract(html, "text/html")
    assert "srcdoc" not in result.frames[0]
    assert "inline" in result.text


def test_secret_control_inside_srcdoc_never_reaches_output():
    """A hidden control inside srcdoc is redacted from every result carrier."""
    html = b'<iframe srcdoc="<input type=hidden name=csrf value=TOK>"></iframe>'
    result = extract(html, "text/html")
    for carrier in (result.frames, result.forms, result.text, result.markdown):
        assert "TOK" not in json.dumps(carrier)
    assert result.forms[0]["fields"][0] == {"type": "hidden", "name": "csrf", "required": "false"}


def test_srcdoc_recursion_within_cap():
    """srcdoc content nested within the depth cap is collected."""
    inner = b"<iframe srcdoc='<p>nested</p>'></iframe>"
    html = b'<iframe srcdoc="' + inner + b'"></iframe>'
    result = extract(html, "text/html")
    assert "nested" in result.text


def test_srcdoc_recursion_beyond_cap_refused():
    """srcdoc nested beyond the depth cap is refused with a flag, never crashes."""

    def nest(levels: int) -> bytes:
        # Recursively entity-encode so each level's srcdoc attribute decodes to
        # the next level's iframe markup when the outer parser reads it.
        inner = "<p>deep</p>"
        for _ in range(levels):
            escaped = (
                inner.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;")
                .replace("'", "&#39;")
            )
            inner = '<iframe srcdoc="' + escaped + '"></iframe>'
        return inner.encode("ascii")

    result = extract(nest(6), "text/html")
    assert "srcdoc_depth_refused" in result.flags
    assert "deep" not in result.text


def test_quality_medium_with_form():
    """A page with only a form still yields MEDIUM if body text present."""
    html = b'<p>body</p><form><input name="q"></form>'
    result = extract(html, "text/html")
    assert result.quality == Quality.MEDIUM


def test_srcdoc_forms_and_tables_merge_into_the_parent():
    """A form and a table inside srcdoc are merged, not silently dropped."""
    inner = b"<form action='/nested'><input name='q'></form><table><tr><td>cell</td></tr></table>"
    escaped = (
        inner.replace(b"&", b"&amp;").replace(b'"', b"&quot;").replace(b"<", b"&lt;").replace(b">", b"&gt;")
    )
    html = b'<iframe srcdoc="' + escaped + b'"></iframe>'
    result = extract(html, "text/html")
    assert len(result.forms) == 1
    assert result.forms[0]["action"] == "/nested"
    assert result.tables


def test_srcdoc_forms_over_the_cap_report_truncation():
    """150 forms inside srcdoc are capped AND reported, never silently dropped."""
    forms = b"".join(b'<form action="/%d"><input name="q"></form>' % index for index in range(150))
    escaped = (
        forms.replace(b"&", b"&amp;").replace(b'"', b"&quot;").replace(b"<", b"&lt;").replace(b">", b"&gt;")
    )
    html = b'<iframe srcdoc="' + escaped + b'"></iframe>'
    result = extract(html, "text/html")
    assert len(result.forms) == 100
    assert result.truncated is True
    assert "forms_capped" in result.flags


def test_collector_frame_path_is_capped_too():
    """The collector's own start-tag path enters the same capped frame door."""
    collector = FormFrameCollector(ExtractLimits())
    for index in range(150):
        collector.handle_starttag("iframe", {"src": f"https://example.com/{index}"})
    _, frames = collector.result()
    assert len(frames) == 100


def _forms(count: int) -> bytes:
    """count forms on one page, each with a distinguishable action."""
    return b"".join(b'<form action="/%d"><input name="q"></form>' % index for index in range(count))


def _inputs(count: int) -> bytes:
    """count named inputs inside one form."""
    return b"<form>" + b"".join(b'<input name="f%d">' % index for index in range(count)) + b"</form>"


def test_form_cap_applies_on_the_main_html_path():
    """150 forms through the main parse yield exactly max_forms forms and say so."""
    result = extract(_forms(150), "text/html")
    assert len(result.forms) == 100
    assert result.truncated is True
    assert "forms_capped" in result.flags


def test_form_cap_boundary_is_exact():
    """At the cap every form survives and nothing is claimed truncated."""
    at_cap = extract(_forms(100), "text/html")
    over_cap = extract(_forms(101), "text/html")
    assert [form["action"] for form in at_cap.forms] == [f"/{index}" for index in range(100)]
    assert at_cap.truncated is False
    assert at_cap.flags == []
    assert len(over_cap.forms) == 100
    assert over_cap.truncated is True


def test_fields_are_bounded_by_max_fields_per_record():
    """150 fields in one form cap at max_fields_per_record, not max_links."""
    result = extract(_inputs(150), "text/html")
    assert len(result.forms[0]["fields"]) == 100
    assert result.truncated is True
    assert "fields_capped" in result.flags


def test_field_cap_honours_the_configured_limit():
    """The field ceiling is the configured max_fields_per_record on both sides."""
    limits = ExtractLimits(max_fields_per_record=2)
    at_cap = extract(_inputs(2), "text/html", limits=limits)
    over_cap = extract(_inputs(3), "text/html", limits=limits)
    assert [field["name"] for field in at_cap.forms[0]["fields"]] == ["f0", "f1"]
    assert at_cap.truncated is False
    assert "fields_capped" not in at_cap.flags
    assert len(over_cap.forms[0]["fields"]) == 2
    assert over_cap.truncated is True


def test_select_options_share_the_field_cap():
    """The option construction site enters the same capped field door."""
    options = b"".join(b'<option value="%d">o</option>' % index for index in range(5))
    result = extract(b'<select name="s">' + options + b"</select>", "text/html", limits=ExtractLimits())
    assert len(result.forms[0]["fields"]) == 5
    narrow = ExtractLimits(max_fields_per_record=2)
    capped = extract(b'<select name="s">' + options + b"</select>", "text/html", limits=narrow)
    assert len(capped.forms[0]["fields"]) == 2
    assert "fields_capped" in capped.flags


def test_collector_form_path_is_capped_too():
    """The collector's own start-tag path enters the same capped form door."""
    collector = FormFrameCollector(ExtractLimits())
    for index in range(150):
        collector.handle_starttag("form", {"action": f"/{index}"})
    forms, _ = collector.result()
    assert len(forms) == 100
    assert collector.forms_capped is True


def test_collector_field_path_is_capped_too():
    """The collector's own field path uses the configured field ceiling."""
    collector = FormFrameCollector(ExtractLimits(max_fields_per_record=3))
    collector.handle_starttag("form", {"action": "/"})
    for index in range(10):
        collector.handle_starttag("input", {"name": f"f{index}"})
    forms, _ = collector.result()
    assert len(forms[0]["fields"]) == 3
    assert collector.fields_capped is True
    assert collector.forms_capped is False


def test_forms_below_the_cap_are_byte_identical():
    """A page inside every cap keeps its exact records and reports no truncation."""
    result = extract(b'<form action="/go" method="post"><input name="q" required></form>', "text/html")
    assert result.forms == [
        {
            "action": "/go",
            "method": "POST",
            "fields": [{"type": "", "name": "q", "value": "", "required": "true"}],
        }
    ]
    assert result.truncated is False
    assert result.flags == []


def test_hidden_control_value_is_dropped():
    """A hidden input's value never reaches caller-visible fields (#1940)."""
    field = _field_from_html(b'<input type="hidden" name="csrf" value="S3CRET">')
    assert field["type"] == "hidden"
    assert field["name"] == "csrf"
    assert "value" not in field


def test_password_control_value_is_dropped():
    """A password input's value never reaches caller-visible fields (#1940)."""
    field = _field_from_html(b'<input type="password" name="pw" value="hunter2">')
    assert field["type"] == "password"
    assert "value" not in field


def test_hidden_control_mixed_case_and_whitespace_is_dropped():
    """Secret-type matching ignores case and surrounding whitespace (#1940)."""
    field = _field_from_html(b'<input type=" Hidden " name="csrf" value="S3CRET">')
    assert "value" not in field


def test_select_secret_type_drops_option_values():
    """A select declared hidden drops every option value from its fields."""
    result = extract(b'<select type="hidden"><option value="TOK">a</option></select>', "text/html")
    assert result.forms[0]["fields"][0] == {"type": "option", "name": "", "selected": "false"}


def test_option_secret_type_drops_its_value():
    """An option declared hidden drops its value and carries its own type."""
    result = extract(b'<select><option type="hidden" value="TOK">a</option></select>', "text/html")
    assert result.forms[0]["fields"][0] == {"type": "hidden", "name": "", "selected": "false"}


def test_plain_select_keeps_option_value():
    """A plain select still carries its option values (quiet row)."""
    result = extract(b'<select><option value="OK">a</option></select>', "text/html")
    assert result.forms[0]["fields"][0]["value"] == "OK"


def test_select_inside_boilerplate_resets_after_close():
    """A select closed inside <nav> does not adopt a later orphan option."""
    html = b'<nav><select name="n"></select></nav><option value="TOK">orphan</option>'
    result = extract(html, "text/html")
    assert result.forms == []


def test_text_and_email_controls_keep_value():
    """Ordinary inputs still carry their values (#1940 quiet row)."""
    field = _field_from_html(b'<input type="text" name="q" value="needle">')
    assert field["value"] == "needle"
    field = _field_from_html(b'<input type="email" name="e" value="a@b.test">')
    assert field["value"] == "a@b.test"


def test_untyped_control_keeps_value():
    """An untyped input defaults to text and keeps its value (#1940 quiet row)."""
    field = _field_from_html(b'<input name="q" value="needle">')
    assert field["type"] == ""
    assert field["value"] == "needle"


def test_hidden_control_without_value_stays_absent():
    """A hidden input with no value attribute stays absent, not value=\"\" (#1940 quiet row)."""
    field = _field_from_html(b'<input type="hidden" name="csrf">')
    assert field["type"] == "hidden"
    assert "value" not in field


def test_secret_textarea_value_is_dropped():
    """A secret-typed textarea body reaches no sink: no value, no page text (#1940)."""
    result = extract(b'<textarea type="hidden" name="csrf">tok</textarea>', "text/html")
    field = result.forms[0]["fields"][0]
    assert field["type"] == "hidden"
    assert field["name"] == "csrf"
    assert "value" not in field
    for carrier in _carriers(result):
        assert "tok" not in carrier, carrier


def test_secret_textarea_mixed_case_value_is_dropped():
    """Secret-type matching covers a mixed-case, padded textarea type."""
    result = extract(b'<textarea type=" Hidden " name="csrf">tok</textarea>', "text/html")
    field = result.forms[0]["fields"][0]
    assert "value" not in field
    for carrier in _carriers(result):
        assert "tok" not in carrier, carrier


@pytest.mark.parametrize(
    "name",
    [
        "zipcode",
        "postal_code",
        "country_code",
        "area_code",
        "promo_code",
        "discount_code",
        "voucher_code",
        "coupon_code",
        "code",
    ],
)
def test_a_benign_code_named_control_keeps_its_value(name):
    """A name merely containing "code" is not a secret: the value stays and no flag fires."""
    result = extract(f'<input name="{name}" value="90210">'.encode(), "text/html")
    field = result.forms[0]["fields"][0]
    assert field["value"] == "90210"
    assert result.flags == []


@pytest.mark.parametrize(
    "name",
    [
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "token",
        "csrf",
        "xsrf",
        "jwt",
        "hmac",
        "otp",
        "mfa",
        "apikey",
        "api_key",
        "authorization",
        "credential",
    ],
)
def test_a_genuine_secret_name_still_drops_its_value(name):
    """Positive control: narrowing the vocabulary must not open the gate."""
    result = extract(f'<input name="{name}" value="S3CRET">'.encode(), "text/html")
    field = result.forms[0]["fields"][0]
    assert "value" not in field
    assert "S3CRET" not in "".join(_carriers(result))


def test_a_name_keyed_drop_is_reported_but_a_type_keyed_drop_stays_silent():
    """A dropped value the caller cannot infer is flagged; a hidden type is self-describing."""
    by_name = extract(b'<input name="token" value="S3CRET">', "text/html")
    assert "form_value_withheld" in by_name.flags
    by_type = extract(b'<input type="hidden" name="token" value="S3CRET">', "text/html")
    assert "form_value_withheld" not in by_type.flags


def test_plain_textarea_body_still_reaches_page_text():
    """A quiet row: an untyped textarea's body is page text, not a secret."""
    result = extract(b"<textarea name=msg>hello</textarea>", "text/html")
    assert result.forms[0]["fields"][0]["value"] == "hello"
    assert "hello" in result.text
    assert "hello" in result.markdown


def test_untyped_textarea_accumulates_chunks():
    """An untyped textarea joins every data chunk into its value."""
    collector = FormFrameCollector(ExtractLimits())
    collector.handle_starttag("textarea", {"name": "msg"})
    collector.handle_data("hel")
    collector.handle_data("lo")
    collector.handle_endtag("textarea")
    forms, _ = collector.result()
    assert forms[0]["fields"][0]["value"] == "hello"


def test_text_textarea_accumulates_chunks():
    """A type=text textarea joins every data chunk into its value."""
    collector = FormFrameCollector(ExtractLimits())
    collector.handle_starttag("textarea", {"type": "text", "name": "msg"})
    collector.handle_data("hel")
    collector.handle_data("lo")
    collector.handle_endtag("textarea")
    forms, _ = collector.result()
    assert forms[0]["fields"][0]["value"] == "hello"


def test_form_action_query_secret_never_reaches_a_carrier():
    """A form action's query credential is masked at collection time (#1951)."""
    html = b'<form action="/x?csrf=TOK"><input type=hidden name=a value=b></form>'
    result = extract(html, "text/html")
    form = result.forms[0]
    assert form["action"] == "/x?csrf=[REDACTED]"
    carriers = (
        result.text,
        result.markdown,
        json.dumps(result.forms),
        json.dumps(result.frames),
        json.dumps(result.metadata),
        json.dumps(result.flags),
    )
    for carrier in carriers:
        assert "TOK" not in carrier, carrier


def test_form_action_query_without_a_secret_survives_verbatim():
    """A quiet row: an ordinary action keeps its exact string, query included."""
    result = extract(b'<form action="/search?q=shoes&page=2"></form>', "text/html")
    assert result.forms[0]["action"] == "/search?q=shoes&page=2"
