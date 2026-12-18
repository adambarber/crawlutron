"""Core diagnostics: frame URLs and name-keyed controls take the same redaction doors (#1951)."""

from __future__ import annotations

import json
from html import escape
from urllib.parse import parse_qs, urlsplit

import pytest

from crawlutron.extraction.trees import FrameCollector, frames_from, html_diagnostics, walkable
from crawlutron_extract import extract
from safe_url import HostPolicy, NormalizedUrl
from tests._nested_secret_fixtures import (
    MALFORMED_SECRET_QUERIES,
    MASKED_VALUE_TAILS,
    PUNCTUATION_LEAK_CASES,
    QUIET_QUERIES,
    punctuation_leak_queries,
)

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


def _assert_form_and_frame_masked(html, diagnostics, *, marker=True):
    """Both diagnostic doors and the extraction result hide SECVAL7 in form and frame URLs."""
    form = diagnostics["forms"][0]
    frame = diagnostics["frames"][0]
    assert "SECVAL7" not in form["action"] and "SECVAL7" not in form["normalized_action"]
    assert "SECVAL7" not in frame["url"] and "SECVAL7" not in frame["normalized_url"]
    if marker:
        assert "[REDACTED]" in form["action"] and "%5BREDACTED%5D" not in form["action"]
    assert "SECVAL7" not in json.dumps(diagnostics)
    extracted = extract(html.encode(), "text/html")
    assert "SECVAL7" not in json.dumps(extracted.forms)
    assert "SECVAL7" not in json.dumps(extracted.frames)


@pytest.mark.parametrize(("prefix", "name"), PUNCTUATION_LEAK_CASES)
def test_form_and_frame_diagnostics_mask_punctuation_prefixed_secret_names(prefix, name):
    """Kills mutant: caller-visible form/frame diagnostics leaking prefix-named secrets (#2386)."""
    for query in punctuation_leak_queries(prefix, name):
        escaped = escape(query, quote=True)
        html = (
            f'<form action="/go?{escaped}"></form><iframe src="https://example.com/embed?{escaped}"></iframe>'
        )
        _assert_form_and_frame_masked(html, html_diagnostics(html, _SOURCE), marker=False)


@pytest.mark.parametrize("query", QUIET_QUERIES)
def test_quiet_punctuation_prefixes_survive_in_form_and_frame_diagnostics(query):
    """Quiet rows: benign slash/colon/matrix prefixes stay unmasked in diagnostics."""
    escaped = escape(query, quote=True)
    html = f'<form action="/go?{escaped}"></form><iframe src="https://example.com/embed?{escaped}"></iframe>'
    diagnostics = html_diagnostics(html, _SOURCE)
    form = diagnostics["forms"][0]
    frame = diagnostics["frames"][0]
    assert "[REDACTED]" not in form["action"] and "mode" in form["action"]
    assert "[REDACTED]" not in frame["url"] and "mode" in frame["url"]


@pytest.mark.parametrize("query", MALFORMED_SECRET_QUERIES)
def test_form_and_frame_diagnostics_mask_malformed_percent_secret_names(query):
    """Kills mutant: NormalizedUrl replacement leaking secret names in form/frame sinks (#2386)."""
    escaped = escape(query, quote=True)
    html = f'<form action="/go?{escaped}"></form><iframe src="https://example.com/embed?{escaped}"></iframe>'
    _assert_form_and_frame_masked(html, html_diagnostics(html, _SOURCE))


@pytest.mark.parametrize("tail", MASKED_VALUE_TAILS)
def test_form_and_frame_diagnostics_mask_masked_value_tail_attacks(tail):
    """Kills mutant: prefix skip leaking [REDACTED] plus delimiter plus secret in extraction (#2386)."""
    path = escape(f"/p/token=[REDACTED]{tail}SECVAL7", quote=True)
    html = f'<form action="{path}"></form><iframe src="{path}"></iframe>'
    _assert_form_and_frame_masked(html, html_diagnostics(html, _SOURCE))
