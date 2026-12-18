"""Core diagnostics: frame URLs and name-keyed controls take the same redaction doors (#1951)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from crawlutron.extraction.trees import FrameCollector, frames_from, html_diagnostics, walkable
from crawlutron_extract import extract
from safe_url import HostPolicy, NormalizedUrl

_SOURCE = NormalizedUrl("https://example.test/", policy=HostPolicy.unrestricted())


def _query(url: str) -> dict[str, str]:
    """A URL's query as single-value pairs, so two doors compare by value not by order."""
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def _both_doors(html: str) -> tuple[dict[str, str], dict[str, str]]:
    """The form action's query as diagnostics and as extract() report it."""
    diagnostics = html_diagnostics(html, _SOURCE)
    extracted = extract(html.encode(), "text/html")
    return _query(diagnostics["forms"][0]["action"]), _query(extracted.forms[0]["action"])


def test_frame_query_credential_is_redacted_from_diagnostics():
    """A frame's src credential never reaches diagnostics; the key stays (#1951)."""
    diagnostics = html_diagnostics('<iframe src="https://example.com/embed?token=TOK"></iframe>', _SOURCE)
    frame = diagnostics["frames"][0]
    assert frame["url"] == "https://example.com/embed?token=[REDACTED]"
    assert frame["normalized_url"] == frame["url"]
    assert frame["source_url"] == "https://example.test/"
    assert "TOK" not in json.dumps(diagnostics)


def test_a_benign_frame_query_survives_verbatim_in_diagnostics():
    """Quiet row: an ordinary frame query is unchanged."""
    diagnostics = html_diagnostics('<iframe src="https://example.com/e?a=1&a=2"></iframe>', _SOURCE)
    assert diagnostics["frames"][0]["url"] == "https://example.com/e?a=1&a=2"


def test_frame_collector_redacts_its_url():
    """The back-compat collector takes the same door, not a second copy of it (#1951)."""
    collector = FrameCollector(_SOURCE)
    collector.feed('<iframe src="https://example.com/embed?token=TOK"></iframe>')
    assert collector.frames[0]["url"] == "https://example.com/embed?token=[REDACTED]"


def test_frame_collector_redacts_the_source_url_too():
    """The source URL is the same carrier, so it takes the same door (#1951)."""
    source = NormalizedUrl("https://example.test/?token=TOK", policy=HostPolicy.unrestricted())
    walk = walkable('<iframe src="https://example.com/embed"></iframe>', source)
    assert walk is not None
    assert frames_from(walk, source)[0]["source_url"] == "https://example.test/?token=[REDACTED]"


def test_an_untyped_control_named_password_is_dropped_from_diagnostics():
    """Secrecy is keyed on the name too, so an untyped password field is caught (#1940)."""
    diagnostics = html_diagnostics('<form><textarea name="password">hunter2</textarea></form>', _SOURCE)
    control = diagnostics["forms"][0]["controls"][0]
    assert control["name"] == "password"
    assert "value" not in control
    assert "hunter2" not in json.dumps(diagnostics)


def test_a_benign_form_action_keeps_its_values_that_extract_also_reports():
    """Quiet row: zipcode, country_code and promo_code are data at both doors (#1948)."""
    html = (
        '<form action="https://e.test/go?zipcode=90210&country_code=US&promo_code=SAVE10'
        '&token=TOK"><input name="q" value="x"></form>'
    )
    diagnostics, extracted = _both_doors(html)
    assert diagnostics["zipcode"] == extracted["zipcode"] == "90210"
    assert diagnostics["country_code"] == extracted["country_code"] == "US"
    assert diagnostics["promo_code"] == extracted["promo_code"] == "SAVE10"
    assert diagnostics["token"] == extracted["token"] == "[REDACTED]"


def test_secret_named_form_action_parameters_stay_masked_at_both_doors():
    """password and session_id are secrets at either sink, so neither door shows them (#1948)."""
    html = (
        '<form action="https://e.test/go?password=hunter2&session_id=SID&zipcode=90210">'
        '<input name="q" value="x"></form>'
    )
    diagnostics, extracted = _both_doors(html)
    assert diagnostics["password"] == extracted["password"] == "[REDACTED]"
    assert diagnostics["session_id"] == extracted["session_id"] == "[REDACTED]"
    assert diagnostics["zipcode"] == extracted["zipcode"] == "90210"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("x%3Ftoken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("x%3F%2574oken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("x%3F%252574oken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("x%3Dtoken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("%3Dtoken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("x%2Ftoken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("x%3Atoken%3Dabc=1", "https://example.test/go?[REDACTED]"),
        ("x%3Dtoken%3Dabc", "https://example.test/go?[REDACTED]"),
        ("q=%3Dtoken%3Dabc", "https://example.test/go?q==token=[REDACTED]"),
        ("q=a%3Dtoken%3Dabc", "https://example.test/go?q=a=token=[REDACTED]"),
        ("q=a%3Dtoken%3Dabc=1", "https://example.test/go?q=a=token=[REDACTED]"),
        ("q=a=token=abc", "https://example.test/go?q=a=token=[REDACTED]"),
        ("q==token=abc", "https://example.test/go?q==token=[REDACTED]"),
        ("q=x%3Dtoken%3Dabc", "https://example.test/go?q=x=token=[REDACTED]"),
    ],
)
def test_form_action_masks_nested_secret_pairs(query, expected):
    """Kills mutant: caller-visible form diagnostics keeping a nested secret pair."""
    diagnostics = html_diagnostics(f'<form action="/go?{query}"></form>', _SOURCE)
    form = diagnostics["forms"][0]
    assert form["action"] == expected
    assert form["normalized_action"] == expected
    assert "abc" not in json.dumps(diagnostics)


@pytest.mark.parametrize("query", ["x%3Fmode%3Dgrid=1", "x%253Ffoo%253Dbar=1"])
def test_ordinary_encoded_form_action_names_survive_verbatim(query):
    """Quiet row: an encoded non-secret pair in a form action stays byte-identical."""
    diagnostics = html_diagnostics(f'<form action="/go?{query}"></form>', _SOURCE)
    assert diagnostics["forms"][0]["action"] == f"https://example.test/go?{query}"
