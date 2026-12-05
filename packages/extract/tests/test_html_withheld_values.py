"""A control's value is withheld, never copied: by type, by name, and from page text (#1940)."""

from __future__ import annotations

import pytest

from crawlutron_extract import ExtractLimits, extract
from crawlutron_extract.html_forms_frames import FormFrameCollector
from tests._html_form_probe import carriers as _carriers
from tests._html_form_probe import field_from_html as _field_from_html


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


def test_a_value_less_option_text_is_its_value():
    """Quiet row: HTML submits a value-less option's text, so the text is the value (#1951)."""
    result = extract(b'<select name="country"><option>Kenya</option></select>', "text/html")
    assert result.forms[0]["fields"][0]["value"] == "Kenya"
    assert "Kenya" in result.text


def test_a_secret_select_option_text_never_reaches_page_text():
    """A secret select's option text is its submitted value, so every text sink loses it (#1951)."""
    result = extract(b'<select name="password"><option>HUNTER2</option></select>', "text/html")
    field = result.forms[0]["fields"][0]
    assert "value" not in field
    assert "form_value_withheld" in result.flags
    for carrier in _carriers(result):
        assert "HUNTER2" not in carrier, carrier


def test_an_unclosed_option_leaves_later_text_alone():
    """An omitted </option> closes its suppression at </select>, never at end of file (#1951)."""
    html = b'<select name="password"><option>HUNTER2</select><p>visible passage</p>'
    result = extract(html, "text/html")
    assert "visible passage" in result.text
    assert "HUNTER2" not in result.text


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


def test_every_withheld_value_is_reported_whether_keyed_by_name_or_type():
    """A drop the caller cannot infer is flagged; a missing value is always one event (#1951)."""
    by_name = extract(b'<input name="token" value="S3CRET">', "text/html")
    assert "form_value_withheld" in by_name.flags
    by_type = extract(b'<input type="hidden" name="redirect" value="/step2">', "text/html")
    assert "value" not in by_type.forms[0]["fields"][0]
    assert "form_value_withheld" in by_type.flags


@pytest.mark.parametrize("name", ["pin", "cvv", "cvc", "ssn", "card_number", "key"])
def test_the_control_vocabulary_covers_card_and_key_names(name):
    """A control name masked in a URL query is masked in a form field too (#1951)."""
    result = extract(f'<input name="{name}" value="S3CRET">'.encode(), "text/html")
    assert "value" not in result.forms[0]["fields"][0]
    assert "form_value_withheld" in result.flags


def test_a_benign_control_name_containing_a_vocabulary_word_keeps_its_value():
    """Quiet row: "zipcode" contains "code"; segment-exact matching must not drop it (#1951)."""
    field = _field_from_html(b'<input name="zipcode" value="90210">')
    assert field["value"] == "90210"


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
