"""Bounded decode closure for URL components (#2435).

Every component is decoded through ``unquote_plus``/``unquote``/``html.unescape`` up
to four rounds; an unstable or structurally changed closure masks the whole component.
"""

from __future__ import annotations

import pytest

from crawlutron.console import redacted_text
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
    "a=1;%2574oken=2",
    "page=2&%2574oken",
)


def _assert_both_doors(url: str, expected: str, *, keep: bool = False) -> None:
    """Assert both sinks and both text doors yield one exact masked form."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == expected
        if keep:
            assert redact_url(url, keep_fragment=True, sink=sink) == expected
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(url, keep_fragment=True) == expected


@pytest.mark.parametrize("query", _WHOLE_QUERY_LEAKS)
def test_a_failing_closure_masks_the_whole_query_for_both_sinks_and_doors(query: str) -> None:
    """Kills mutant: partial pair masking leaves a nested or entity-shifted secret tail."""
    url = f"https://e.test/p?{query}"
    expected = "https://e.test/p?[REDACTED]"
    _assert_both_doors(url, expected, keep=True)
    assert redact_url(expected) == expected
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


def test_exact_bound_stable_closure_returns_raw_for_both_sinks_and_doors() -> None:
    """Kills mutant: exact-bound stabilisation treated as unstable fail-closed."""
    url = "https://e.test/p?q=%25252520"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == url
    assert redact_urls_in_text(url, keep_fragment=True) == url
    assert mask_urls_for_display(url, keep_fragment=True) == url
    assert secret_query_parameter("q=%25252520") is None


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
    ("url", "expected"),
    [
        ("https://user:pass@[::1;token=SECRETVAL", "https://[REDACTED]@[::1;token=[REDACTED]"),
        ("https://[::1;token=SECRETVAL", "https://[::1;token=[REDACTED]"),
        ("https://user:pass@[::1&token=SECRETVAL", "https://[REDACTED]@[::1&token=[REDACTED]"),
        ("https://host;token=SECRETVAL", "https://host;token=[REDACTED]"),
        ("https://user:pass@host;token=SECRETVAL/p", "https://[REDACTED]@host;token=[REDACTED]/p"),
        ("https://host;token%3DSECRETVAL", "https://[REDACTED]"),
        ("https://user:pass@host;token%3DSECRETVAL/p", "https://[REDACTED]@[REDACTED]/p"),
        ("https://[::1&token=SECRETVAL", "https://[::1&token=[REDACTED]"),
        ("https://host;code=9", "https://host;code=[REDACTED]"),
        (
            "https://user:pass@host;token=SECRETVAL/p?q=1",
            "https://[REDACTED]@host;token=[REDACTED]/p?q=1",
        ),
        ("//[REDACTED]@[::1;token=SECRETVAL", "//[REDACTED]@[::1;token=[REDACTED]"),
    ],
)
def test_authority_pair_syntax_masks_through_component_door(url: str, expected: str) -> None:
    """Kills mutant: authority/netloc escaping the component chokepoint."""
    assert "SECRETVAL" not in expected
    _assert_both_doors(url, expected, keep=True)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("//[::1?token=SECRETVAL", "//[::1?token=[REDACTED]"),
        ("//user:pass@[::1/p?token=SECRETVAL", "//[REDACTED]@[::1/p?token=[REDACTED]"),
        ("//[::1;token=SECRETVAL", "//[::1;token=[REDACTED]"),
        ("//a[b?token=SECRETVAL", "//a[b?token=[REDACTED]"),
        ("//a[b/p?token=SECRETVAL", "//a[b/p?token=[REDACTED]"),
    ],
)
def test_protocol_relative_unparseable_runs_same_predicate(url: str, expected: str) -> None:
    """Kills mutant: unknown/unparseable // trusting input or formatting a fake scheme."""
    assert "SECRETVAL" not in expected
    _assert_both_doors(url, expected)
    assert redact_url("<unparseable-url>") == "<unparseable-url>"


def test_protocol_relative_unparseable_fragment_and_mask_path_thread_settings() -> None:
    """Fragment and path flags apply through the same protocol-relative predicate."""
    url = "//[::1#token=SECRETVAL"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == "//[::1"
        assert redact_url(url, keep_fragment=True, sink=sink) == "//[::1#token=[REDACTED]"
    assert redact_urls_in_text(url, keep_fragment=True) == "//[::1#token=[REDACTED]"
    assert mask_urls_for_display(url, keep_fragment=True) == "//[::1#token=[REDACTED]"
    assert redact_url("//user:pass@[::1/p?token=SECRETVAL", mask_path=True) == (
        "//[REDACTED]@[::1/[REDACTED]"
    )
    assert redact_url("//[REDACTED]@[::1;token=SECRETVAL") == "//[REDACTED]@[::1;token=[REDACTED]"


@pytest.mark.parametrize(
    ("url", "text_log", "text_cv"),
    [
        ("https://host token=SECRETVAL", "https://host token=[REDACTED]", "https://host token=[REDACTED]"),
        (
            "https://host\ttoken=SECRETVAL",
            "https://host\\ttoken=[REDACTED]",
            "https://host\ttoken=[REDACTED]",
        ),
    ],
)
def test_authority_whitespace_forms_fail_closed_direct_and_mask_in_text(
    url: str, text_log: str, text_cv: str
) -> None:
    """Space/tab authority forms never leak through direct or text doors."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == "<unparseable-url>"
    assert redact_urls_in_text(url, keep_fragment=True) == text_log
    assert mask_urls_for_display(url, keep_fragment=True) == text_cv
    assert "SECRETVAL" not in text_log and "SECRETVAL" not in text_cv


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://host;page=2", "https://host;page=2"),
        ("https://user:pass@host;page=2/p", "https://[REDACTED]@host;page=2/p"),
        ("//[::1]/p;page=2", "//[::1]/p;page=2"),
    ],
)
def test_quiet_authority_controls_stay_byte_identical(url: str, expected: str) -> None:
    """Quiet authority pair controls survive both sinks and both doors."""
    _assert_both_doors(url, expected)


def test_invalid_scheme_unparseable_without_separator_returns_placeholder() -> None:
    """Kills mutant: dropping the unparseable scheme guard formats a non-scheme prefix."""
    assert redact_url("foo bar://[::1") == "<unparseable-url>"
    assert redact_url("not a url at all") == "<unparseable-url>"
    assert redact_url("notaurl?token=SECRETVAL") == "<unparseable-url>"


def test_log_escape_control_branch_is_exact() -> None:
    """Control bytes escape visibly on the log door and stay bytes on display."""
    text = "a" + chr(1) + "b"
    assert redact_urls_in_text(text) == "a\\x01b"
    assert mask_urls_for_display(text) == text


def test_valid_scheme_unparseable_without_tail_masks_authority() -> None:
    """Kills mutant: the no-tail unparseable branch leaks a valid scheme's authority."""
    expected = "https://[REDACTED]@[::1"
    for sink in _SINKS:
        assert redact_url("https://user:pass@[::1", sink=sink) == expected
    assert redact_urls_in_text("https://user:pass@[::1") == expected
    assert mask_urls_for_display("https://user:pass@[::1") == expected


def test_well_formed_protocol_relative_masks_via_probe_scheme() -> None:
    """Quiet mutant: a valid schemeless URL stays schemeless while its secrets mask."""
    url = "//user:pass@host/p?token=SECRETVAL"
    expected = "//[REDACTED]@host/p?token=[REDACTED]"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == expected
    assert redact_url(url, mask_path=True) == "//[REDACTED]@host/[REDACTED]?token=[REDACTED]"
    assert redact_urls_in_text(url, keep_fragment=True) == expected
    assert mask_urls_for_display(url, keep_fragment=True) == expected
    assert redact_url(expected) == expected
    bracket = "//[::1]/p;token=SECRETVAL"
    assert redact_url(bracket) == "//[::1]/p;token=[REDACTED]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("token=SECRETVAL", "token=[REDACTED]"),
        ("password=SECRETVAL", "password=[REDACTED]"),
        ("api_key=SECRETVAL", "api_key=[REDACTED]"),
        ("secret=SECRETVAL", "secret=[REDACTED]"),
        ('{"error":"token=SECRETVAL"}', '{"error":"token=[REDACTED]"}'),
        ("logged /p%zztoken=SECRETVAL", "logged /p%zztoken=[REDACTED]"),
        ("/p/token=SECRETVAL", "/p/token=[REDACTED]"),
        ("token=SECRETVAL;page=2", "token=[REDACTED];page=2"),
        ("a=1;password=SECRETVAL;page=2", "a=1;password=[REDACTED];page=2"),
        (";password=SECRETVAL", ";password=[REDACTED]"),
        ("notaurl/token=SECRETVAL", "notaurl/token=[REDACTED]"),
        ("--base-url token=SECRETVAL", "--base-url token=[REDACTED]"),
    ],
)
def test_free_text_pair_forms_mask_in_both_sinks_and_doors(text: str, expected: str) -> None:
    """Kills mutant: free-text literal pairs and relative paths bypass the component door."""
    for sink in _SINKS:
        assert redacted_text(text, sink=sink) == expected
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(text, keep_fragment=True) == expected
        assert door(expected, keep_fragment=True) == expected
    assert "SECRETVAL" not in expected


@pytest.mark.parametrize(
    "text",
    ["page=2", "/p/q=hello", "hello", "a=1;page=2", '{"error":"page=2"}', "notaurl/p/q=hello"],
)
def test_quiet_free_text_tokens_stay_byte_identical(text: str) -> None:
    """Kills mutant: routing free-text tokens through components over-masks quiet text."""
    for sink in _SINKS:
        assert redacted_text(text, sink=sink) == text
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(text, keep_fragment=True) == text


@pytest.mark.parametrize(
    ("url", "dropped", "kept"),
    [
        ("https://host/p#sk_live_RAWVAL", "https://host/p", "https://host/p#sk_live_RAWVAL"),
        ("https://host/p#page=2", "https://host/p", "https://host/p#page=2"),
        ("https://[::1#page=2", "https://[::1", "https://[::1#page=2"),
        ("https://[::1#token=SECRETVAL", "https://[::1", "https://[::1#token=[REDACTED]"),
    ],
)
def test_fragment_default_drops_and_explicit_setting_threads_into_unparseable(
    url: str, dropped: str, kept: str
) -> None:
    """Kills mutant: default keep_fragment=True or a missing fragment flag in unparseable URLs."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == dropped
        assert redact_url(url, keep_fragment=True, sink=sink) == kept
        assert redacted_text(url, sink=sink) == dropped
        assert redacted_text(url, keep_fragment=True, sink=sink) == kept
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(url) == dropped
        assert door(url, keep_fragment=True) == kept


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "<a href=https://e.test/p?token=SECRETVAL>l</a>",
            "<a href=https://e.test/p?token=[REDACTED]</a>",
        ),
        ("see <https://e.test/p?token=SECRETVAL> ok", "see <https://e.test/p?token=[REDACTED] ok"),
        ("<https://e.test/p?token=SECRETVAL>", "<https://e.test/p?token=[REDACTED]"),
        ("visit https://e.test/p?q=hello now", "visit https://e.test/p?q=hello now"),
    ],
)
def test_url_spans_stop_at_tag_openers_like_base(text: str, expected: str) -> None:
    """Kills mutant: URL span swallowing a tag closer (</a>) or angle-bracket delimiter."""
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(text, keep_fragment=True) == expected
    for sink in _SINKS:
        assert redacted_text(text, sink=sink) == expected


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
