"""#2386: recursively nested secret pairs fail closed at every redaction door.

A secret pair hidden behind a query name or an encoded value is still a secret pair;
masking must reach every nesting depth without rewriting quiet nested values.
"""

from __future__ import annotations

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
    secret_query_parameter,
)
from tests._nested_secret_fixtures import NESTED_SECRET_SHAPES

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)


@pytest.mark.parametrize(("query", "expected"), NESTED_SECRET_SHAPES)
def test_nested_secret_pairs_mask_at_every_public_door(query, expected):
    """Kills mutants: recursive parser missing a depth, and raw-name preservation leaking abc."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        redacted = redact_url(url, sink=sink)
        assert redacted == expected, (query, sink)
        assert "abc" not in redacted
    assert redact_urls_in_text(url) == expected
    assert mask_urls_for_display(url) == expected
    assert redact_urls_in_text(f"see {url} ok") == f"see {expected} ok"
    assert mask_urls_for_display(f"see {url} ok") == f"see {expected} ok"
    found = secret_query_parameter(query)
    assert found is not None
    assert "token" in found and "abc" not in found


def test_a_name_embedded_secret_pair_fails_closed_whole_not_by_raw_name():
    """Kills mutant: returning raw_name=[REDACTED], which keeps the embedded secret value."""
    for query in ("x%3Dtoken%3Dabc=1", "%3Dtoken%3Dabc=1", "x%2Ftoken%3Dabc=1", "x%3Atoken%3Dabc=1"):
        redacted = redact_url(f"https://e.test/p?{query}")
        assert redacted == "https://e.test/p?[REDACTED]", query
        assert "abc" not in redacted


def test_nesting_past_the_structural_bound_fails_closed():
    """Kills mutant: a bounded recursive parser that silently stops at its depth cap."""
    deep = "a=" * 24 + "token=abc"
    redacted = redact_url(f"https://e.test/p?q={deep}")
    assert "abc" not in redacted
    assert "[REDACTED]" in redacted
    found = secret_query_parameter(f"q={deep}")
    assert found is not None and "abc" not in found


def test_a_scheme_less_input_is_refused_unparseable():
    """Public row: the door refuses a relative spelling rather than passing it through."""
    assert redact_url("/relative?token=abc") == "<unparseable-url>"


@pytest.mark.parametrize(
    "query",
    [
        "q=a=b",
        "q=x=y",
        "x%2Fmode%3Dgrid=1",
        "x%3Amode%3Dgrid=1",
        "x%3Fmode%3Dgrid=1",
        "x%253Ffoo%253Dbar=1",
        "q=%253Ffoo%253Dbar",
    ],
)
def test_ordinary_nested_values_and_prefix_names_stay_byte_identical(query):
    """Quiet rows: ordinary nested values and encoded prefixes are never rewritten."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == url, (query, sink)
    assert redact_urls_in_text(url) == url
    assert mask_urls_for_display(url) == url
    assert secret_query_parameter(query) is None


def test_ordinary_matrix_and_prefix_names_survive_byte_identical():
    """Quiet rows: benign matrix params and slash/colon prefix names stay untouched."""
    urls = (
        "https://e.test/p;mode=grid;page=2",
        "https://e.test/p/x%2Fmode%3Dgrid",
        "https://e.test/p/x%3Amode%3Dgrid=1",
    )
    for url in urls:
        for sink in _SINKS:
            assert redact_url(url, sink=sink) == url, (url, sink)
        assert redact_urls_in_text(url) == url, url
        assert mask_urls_for_display(url) == url, url
