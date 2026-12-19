"""Bounded decode closure for URL components (#2435).

Every component is decoded through ``unquote_plus``/``unquote``/``html.unescape`` up
to four rounds; an unstable or structurally changed closure masks the whole component.
"""

from __future__ import annotations

import pytest

from safe_url import is_secret_name as public_is_secret_name
from safe_url import secret_query_parameter
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)
from tests._probe_counters import ProbedText, assert_linear_work

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_WHOLE_QUERY_LEAKS = (
    "next=%253Ftoken%253DSECRETVAL",
    "x%3Btoken%3DSECRETVAL=1",
    "q=a%3Dtoken%3DSECRETVAL",
    "a=1&amp;token&=SECRETVAL",
    "a=1&equals;token=SECRETVAL",
    "q=a%26b",
    "q=a%3D1",
    "q=a=b",
    "q=a%23b",
    "q=a%3Fb",
    "token;%3DSECRETVAL",
    "token%3B=SECRETVAL",
)


@pytest.mark.parametrize("query", _WHOLE_QUERY_LEAKS)
def test_a_failing_closure_masks_the_whole_query_for_both_sinks_and_doors(query: str) -> None:
    """Kills mutant: partial pair masking leaves a nested or entity-shifted secret tail."""
    url = f"https://e.test/p?{query}"
    expected = "https://e.test/p?[REDACTED]"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == expected
        assert redact_url(url, keep_fragment=True, sink=sink) == expected
        assert redact_url(expected, sink=sink) == expected
    assert redact_urls_in_text(url, keep_fragment=True) == expected
    assert mask_urls_for_display(url, keep_fragment=True) == expected
    assert "SECRETVAL" not in redact_url(url) and "SECRETVAL" not in redact_urls_in_text(url)
    assert secret_query_parameter(query) == "[REDACTED]"


def test_path_matrix_literal_and_encoded_are_masked_for_both_sinks_and_doors() -> None:
    """Kills mutant: a path matrix parameter is not routed through the component closure."""
    literal = "https://e.test/p;token=SECRETVAL"
    encoded = "https://e.test/p%3Btoken%3DSECRETVAL"
    mixed = "https://e.test/p;token%3DSECRETVAL"
    for sink in _SINKS:
        assert redact_url(literal, sink=sink) == "https://e.test/p;token=[REDACTED]"
        assert redact_url(encoded, sink=sink) == "https://e.test/[REDACTED]"
        assert redact_url(mixed, sink=sink) == "https://e.test/[REDACTED]"
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(literal, keep_fragment=True) == "https://e.test/p;token=[REDACTED]"
        assert door(encoded, keep_fragment=True) == "https://e.test/[REDACTED]"
        assert door(mixed, keep_fragment=True) == "https://e.test/[REDACTED]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("logged /p;token=SECRETVAL here", "logged /p;token=[REDACTED] here"),
        ("logged /p%3Btoken%3DSECRETVAL here", "logged /[REDACTED] here"),
        ("logged p%3Btoken%3DSECRETVAL here", "logged [REDACTED] here"),
    ],
)
def test_free_text_path_matrix_encoded_or_literal_is_masked(text: str, expected: str) -> None:
    """Kills mutant: encoded path pairs in prose escape the free-text component scan."""
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(text, keep_fragment=True) == expected
        assert "SECRETVAL" not in door(text, keep_fragment=True)


@pytest.mark.parametrize(
    ("fragment", "tail"),
    [
        ("next=%253Ftoken%253DSECRETVAL", "#[REDACTED]"),
        ("token%3DSECRETVAL", "#[REDACTED]"),
        ("p;token=SECRETVAL", "#p;token=[REDACTED]"),
        ("p%3Btoken%3DSECRETVAL", "#[REDACTED]"),
    ],
)
def test_fragment_component_masks_encoded_and_matrix_pairs(fragment: str, tail: str) -> None:
    """Kills mutant: a kept fragment is masked by its own component predicate."""
    url = f"https://e.test/p#{fragment}"
    for sink in _SINKS:
        assert redact_url(url, keep_fragment=True, sink=sink) == f"https://e.test/p{tail}"
        assert redact_url(url, sink=sink) == "https://e.test/p"
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(url, keep_fragment=True) == f"https://e.test/p{tail}"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("token;=SECRETVAL", "token;=[REDACTED]"),
        ("token;%3DSECRETVAL", "[REDACTED]"),
        ("token%3B=SECRETVAL", "[REDACTED]"),
        ("ke%79=abc", "ke%79=[REDACTED]"),
        ("%74oken=abc", "%74oken=[REDACTED]"),
    ],
)
def test_semicolon_names_and_stable_encoded_names_mask_exactly(query: str, expected: str) -> None:
    """Kills mutant: splitting a name semicolon or re-encoding a stable encoded name."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == f"https://e.test/p?{expected}"


def test_unstable_closure_past_the_bound_fails_closed_whole() -> None:
    """Kills mutant: dropping stability check returns a quiet unstable query raw."""
    unstable = "https://e.test/p?q=%2525252520"
    stable = "https://e.test/p?q=%2520"
    for sink in _SINKS:
        assert redact_url(unstable, sink=sink) == "https://e.test/p?[REDACTED]"
        assert redact_url(stable, sink=sink) == stable
    assert secret_query_parameter("q=%2525252520") == "[REDACTED]"
    assert secret_query_parameter("q=%2520") is None


def test_parse_qsl_name_structure_disagreement_fails_closed_whole() -> None:
    """Kills mutant: parse_qsl of raw and once-decoded state disagree without check."""
    url = "https://e.test/p?%2574oken=abc"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == "https://e.test/p?[REDACTED]"
    assert secret_query_parameter("%2574oken=abc") == "[REDACTED]"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("token=SECRET", "token"),
        ("q=hello&token=SECRET", "token"),
        ("ke%79=abc", "ke%79"),
        ("token;=SECRET", "token;"),
        ("q=hello&page=2", None),
        ("next=%253Ftoken%253DSECRETVAL", "[REDACTED]"),
        ("x%3Btoken%3DSECRETVAL=1", "[REDACTED]"),
        ("q=a%3Dtoken%3DSECRETVAL", "[REDACTED]"),
        ("a=1&amp;token&=SECRETVAL", "[REDACTED]"),
    ],
)
def test_secret_query_parameter_shares_the_component_predicate(query: str, expected: str | None) -> None:
    """Kills mutant: an admission-only predicate disagrees with redaction on a query."""
    assert secret_query_parameter(query) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://e.test/p?next=%253Ftoken%253DSECRETVAL",
        "https://e.test/p?x%3Btoken%3DSECRETVAL=1",
        "https://e.test/p?q=a%3Dtoken%3DSECRETVAL",
        "https://e.test/p;token=SECRETVAL",
        "https://e.test/p%3Btoken%3DSECRETVAL",
        "https://e.test/p#next=%253Ftoken%253DSECRETVAL",
        "https://e.test/p?a=1&amp;token&=SECRETVAL",
        "https://e.test/p?token;=SECRETVAL",
        "https://e.test/p?q=%2520",
        "https://e.test/p?q=hello&flag&page=2",
    ],
)
def test_redaction_is_idempotent_across_sinks_and_fragment_modes(url: str) -> None:
    """Kills mutant: a second pass changes a masked component or re-masks a marker."""
    for sink in _SINKS:
        for keep_fragment in (False, True):
            once = redact_url(url, sink=sink, keep_fragment=keep_fragment)
            assert redact_url(once, sink=sink, keep_fragment=keep_fragment) == once
    for door in (redact_urls_in_text, mask_urls_for_display):
        once = door(url, keep_fragment=True)
        assert door(once, keep_fragment=True) == once


@pytest.mark.parametrize("suffix", ["", "token"])
def test_public_is_secret_name_work_count_is_linear_and_observed(suffix: str) -> None:
    """Kills mutant: a public wrapper that loses the instrumented text subclass."""
    value = "%z" * 24 + suffix
    single = ProbedText(value)
    assert public_is_secret_name(single, sink=NameSink.CALLER_VISIBLE) is bool(suffix)
    doubled = ProbedText(value * 2)
    assert public_is_secret_name(doubled, sink=NameSink.LOG) is bool(suffix)
    assert_linear_work(sum(single.probes), sum(doubled.probes), len(doubled))
