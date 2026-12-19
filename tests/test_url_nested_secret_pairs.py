"""#2386: recursively nested secret pairs fail closed at every redaction door.

A secret pair hidden behind a query name or an encoded value is still a secret pair;
masking must reach every nesting depth without rewriting quiet nested values.
"""

from __future__ import annotations

from urllib.parse import unquote

import pytest

from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER, NameSink
from safe_url.url_redaction import (
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
    secret_query_parameter,
)
from tests._nested_secret_fixtures import (
    INVALID_UTF8_ESCAPES,
    MALFORMED_QUIET_QUERIES,
    MALFORMED_SECRET_QUERIES,
    MASKED_VALUE_TAILS,
    NESTED_SECRET_SHAPES,
    PERCENT_INSERTION_QUERIES,
    PUNCTUATION_LEAK_CASES,
    QUIET_CANONICAL_QUERY,
    QUIET_QUERIES,
    expected_secret_name,
    punctuation_leak_queries,
)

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


def _assert_quiet_at_redaction_doors(url: str, query: str) -> None:
    """Assert a quiet input stays byte-identical at every redaction door."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == url, (query, sink)
    assert redact_urls_in_text(url) == url
    assert mask_urls_for_display(url) == url
    assert secret_query_parameter(query) is None


def _expected_punctuation_url(prefix: str, name: str, query: str) -> str:
    """The exact redacted URL for one punctuation-prefixed secret query."""
    if prefix == "#":
        return f"https://e.test/p?{query.split('#', 1)[0]}"
    if query.startswith("q="):
        decoded = unquote(prefix)
        if decoded == "#":
            decoded = "%23"
        return f"https://e.test/p?q=a{decoded}{name}=[REDACTED]"
    return f"https://e.test/p?x{prefix}{name}=[REDACTED]"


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
    _assert_quiet_at_redaction_doors(url, query)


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


@pytest.mark.parametrize(("prefix", "name"), PUNCTUATION_LEAK_CASES)
def test_punctuation_prefixed_secret_names_mask_at_every_redaction_door(prefix, name):
    """Kills mutant: a hand-typed separator list narrower than the punctuation class (#2386)."""
    for query in punctuation_leak_queries(prefix, name):
        url = f"https://e.test/p?{query}"
        expected = _expected_punctuation_url(prefix, name, query)
        for sink in _SINKS:
            assert redact_url(url, sink=sink) == expected, (query, sink)
        if prefix in {'"', "'", "<", "\\", "^", "`", "{", "|", "}"}:
            text_expected = f"https://e.test/p?{query.split(prefix, 1)[0]}[REDACTED]"
        else:
            text_expected = expected
        assert redact_urls_in_text(url) == text_expected
        assert mask_urls_for_display(url) == text_expected
        assert redact_urls_in_text(f"see {url} ok") == f"see {text_expected} ok"
        assert mask_urls_for_display(f"see {url} ok") == f"see {text_expected} ok"


@pytest.mark.parametrize("query", QUIET_QUERIES)
def test_quiet_punctuation_prefixes_stay_byte_identical_at_redaction_doors(query):
    """Quiet rows: benign slash/colon/matrix prefixes are never rewritten."""
    url = f"https://e.test/p?{query}"
    _assert_quiet_at_redaction_doors(url, query)
    assert redact_urls_in_text(f"see {url} ok") == f"see {url} ok"
    assert mask_urls_for_display(f"see {url} ok") == f"see {url} ok"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p/x%3Dtoken%3DSECVAL7", "https://e.test/[REDACTED]"),
        ("https://e.test/p/x=token=SECVAL7", "https://e.test/[REDACTED]"),
        ("https://e.test/p%5Ckey%3DSECVAL7", "https://e.test/[REDACTED]"),
        ("https://e.test/p%2Ctoken%3DSECVAL7", "https://e.test/[REDACTED]"),
        ("https://[bad%3Dtoken%3DSECVAL7", "https://[REDACTED]"),
    ],
)
def test_markerless_secret_pairs_mask_in_paths_and_unparseable_urls(url, expected):
    """Kills mutant: token scanning relying only on ?&#; pair markers (#2386)."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == expected, (url, sink)
    assert redact_urls_in_text(url) == expected
    assert mask_urls_for_display(url) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/p/x=token=SECVAL7", "[REDACTED]"),
        ("/p%5Ctoken%3DSECVAL7", "[REDACTED]"),
        ("/p%2Ctoken%3DSECVAL7", "[REDACTED]"),
        ("logged /p%3Dtoken%3DSECVAL7 here", "logged [REDACTED] here"),
        ("logged /p%5Ckey%3DSECVAL7 here", "logged [REDACTED] here"),
        ("https://[bad%3Dtoken%3DSECVAL7", "https://[REDACTED]"),
    ],
)
def test_markerless_secret_pairs_mask_in_free_text_and_display(text, expected):
    """Kills mutant: the shared free-text token door missing markerless pairs (#2386)."""
    assert redact_urls_in_text(text) == expected
    assert mask_urls_for_display(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "/p%3Dmode%3Dgrid",
        "/p/mode=grid",
        "/p%5Cmode%3Dgrid",
        "logged /p%3Dmode%3Dgrid here",
    ],
)
def test_quiet_markerless_pairs_in_free_text_stay_byte_identical(text):
    """Quiet rows: ordinary markerless nested values stay byte-identical at both text doors."""
    assert redact_urls_in_text(text) == text
    assert mask_urls_for_display(text) == text


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p;token=SECVAL7", "https://e.test/p;token=[REDACTED]"),
        ("https://e.test/p?token=SECVAL7", "https://e.test/p?token=[REDACTED]"),
    ],
)
def test_semicolon_and_query_marker_rows_stay_red(url, expected):
    """Behavior guard: the markerless rows do not weaken the existing ;/? pair scan."""
    assert redact_url(url) == expected
    assert redact_urls_in_text(url) == expected
    assert mask_urls_for_display(url) == expected


@pytest.mark.parametrize(
    ("query", "expected_url", "expected_secret"),
    [
        ("x%card_number=SECVAL7", "https://e.test/p?x%card_number=[REDACTED]", "x%card_number"),
        ("q=a%card_number=SECVAL7", "https://e.test/p?q=a%card_number=[REDACTED]", "a%card_number"),
        ("x%25cardnumber=SECVAL7", "https://e.test/p?x%25cardnumber=[REDACTED]", "x%cardnumber"),
        ("q=a%25card_number=SECVAL7", "https://e.test/p?q=a%card_number=[REDACTED]", "a%card_number"),
    ],
)
def test_malformed_percent_prefix_secret_names_mask(query, expected_url, expected_secret):
    """Kills mutant: invalid percent escapes corrupting the raw name before segmentation."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        redacted = redact_url(url, sink=sink)
        assert redacted == expected_url, (query, sink)
        assert redact_url(redacted, sink=sink) == expected_url, (query, sink)
    assert redact_urls_in_text(url) == expected_url
    assert mask_urls_for_display(url) == expected_url
    assert secret_query_parameter(query) == expected_secret


@pytest.mark.parametrize(
    "query",
    [
        "x%41%card_number=SECVAL7",
        "x%C3%A9%E2%82%AC%F0%9F%98%80%FF%E0%80%80%card_number=SECVAL7",
        "x%zz%card_number=SECVAL7",
    ],
)
def test_malformed_percent_decoding_preserves_utf8_and_literal_escapes(query):
    """Kills mutant: invalid UTF-8 percent escapes replaced, losing the secret name's spelling."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        once = redact_url(url, sink=sink)
        assert "SECVAL7" not in once, (query, sink, once)
        assert redact_url(once, sink=sink) == once


def test_over_cap_free_text_token_fails_closed_through_shared_parser():
    """Kills mutant: the shared unmasked-pair parser silently stopping at its depth cap."""
    deep = "a=" * 24 + "token=abc"
    assert redact_urls_in_text(f"logged {deep}") == "logged [REDACTED]"
    assert mask_urls_for_display(f"logged {deep}") == "logged [REDACTED]"


@pytest.mark.parametrize("query", MALFORMED_SECRET_QUERIES)
def test_normalized_url_malformed_percent_secret_names_stay_masked_at_every_door(query):
    """Kills mutant: parse_qsl replacement corrupting malformed UTF-8 secret names (#2386)."""
    from crawlutron.models.watch_state import WatchState

    raw_url = NormalizedUrl(f"https://e.test/p?{query}", policy=HostPolicy.unrestricted()).raw
    assert raw_url == f"https://e.test/p?{query}"
    redacted_query = query[: -len("SECVAL7")] + "[REDACTED]"
    expected_url = f"https://e.test/p?{redacted_query}"
    for sink in _SINKS:
        assert redact_url(raw_url, sink=sink) == expected_url, (query, sink)
    assert redact_urls_in_text(raw_url) == expected_url
    assert mask_urls_for_display(raw_url) == expected_url
    watch = WatchState(
        watch_id="w1",
        url=raw_url,
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    assert watch.redacted_url() == expected_url
    assert repr(watch) == repr(
        WatchState(
            watch_id="w1",
            url=expected_url,
            interval_seconds=60,
            next_check_at=1.0,
            created_at=0.0,
            updated_at=0.0,
        )
    )
    expected_secret = expected_secret_name(query)
    assert secret_query_parameter(query) == expected_secret
    expected_target = f"https://e.test/[REDACTED]?{redacted_query}"
    _assert_webhook_refused(query, expected_secret, expected_target)


@pytest.mark.parametrize("query", MALFORMED_QUIET_QUERIES)
def test_normalized_url_quiet_malformed_queries_stay_byte_identical(query):
    """Quiet rows: benign malformed-percent queries admit and redact byte-identically."""
    url = f"https://e.test/p?{query}"
    assert NormalizedUrl(url, policy=HostPolicy.unrestricted()).raw == (
        f"https://e.test/p?{QUIET_CANONICAL_QUERY[query]}"
    )
    _assert_quiet_at_redaction_doors(url, query)


@pytest.mark.parametrize("tail", MASKED_VALUE_TAILS)
def test_already_masked_value_with_tail_fails_closed_at_every_redaction_door(tail):
    """Kills mutant: prefix skip accepting [REDACTED] plus delimiter plus secret (#2386)."""
    path = f"/p/token=[REDACTED]{tail}SECVAL7"
    url = f"https://e.test{path}"
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == "https://e.test/[REDACTED]"
        assert redact_url("https://e.test/[REDACTED]", sink=sink) == "https://e.test/[REDACTED]"
    fragment = f"https://e.test/p#token=[REDACTED]{tail}SECVAL7"
    fragment_expected = (
        "https://e.test/p#[REDACTED]"
        if tail in {"}", ">", '"', "'", "|", "`", "{", "\\", "^"}
        else "https://e.test/p#token=[REDACTED]"
    )
    for sink in _SINKS:
        assert redact_url(fragment, keep_fragment=True, sink=sink) == fragment_expected
    unparseable = f"https://[bad/token=[REDACTED]{tail}SECVAL7"
    for sink in _SINKS:
        assert redact_url(unparseable, sink=sink) == "https://[bad/[REDACTED]"
    assert redact_urls_in_text(path) == "[REDACTED]"
    assert mask_urls_for_display(path) == "[REDACTED]"
    text_url_expected = (
        "[REDACTED]" if tail in {"}", '"', "'", "|", "`", "{", "\\", "^"} else "https://e.test/[REDACTED]"
    )
    assert redact_urls_in_text(url) == text_url_expected
    assert mask_urls_for_display(url) == text_url_expected
    assert redact_urls_in_text(f"logged {path} here") == "logged [REDACTED] here"
    assert mask_urls_for_display(f"logged {path} here") == "logged [REDACTED] here"
    unparseable_expected = (
        "[REDACTED]" if tail in {"}", '"', "'", "|", "`", "{", "\\", "^"} else "https://[bad/[REDACTED]"
    )
    assert redact_urls_in_text(unparseable) == unparseable_expected
    assert mask_urls_for_display(unparseable) == unparseable_expected


@pytest.mark.parametrize("escape", INVALID_UTF8_ESCAPES)
def test_invalid_utf8_escape_insertion_cannot_hide_any_roster_secret(escape):
    """Kills mutant: malformed escape decoding losing a roster name in either insertion (#2386)."""
    for name in sorted(SECRET_NAME_ROSTER):
        middle = len(name) // 2
        for query in (
            f"x{escape}{name}=SECVAL7",
            f"{name[:middle]}{escape}{name[middle:]}=SECVAL7",
        ):
            url = f"https://e.test/p?{query}"
            raw_name = query.rsplit("=", 1)[0]
            expected_url = f"https://e.test/p?{raw_name}=[REDACTED]"
            raw_url = NormalizedUrl(url, policy=HostPolicy.unrestricted()).raw
            assert raw_url == url, (name, escape, query, raw_url)
            assert secret_query_parameter(query) == raw_name, (name, escape, query)
            for sink in _SINKS:
                assert redact_url(raw_url, sink=sink) == expected_url, (name, escape, query, sink)
            assert redact_urls_in_text(raw_url) == expected_url, (name, escape, query)
            assert mask_urls_for_display(raw_url) == expected_url, (name, escape, query)


def test_percent_insertion_matrix_masks_both_sinks_admission_and_projections():
    """Kills mutant malformed-variant-drop-percent-off across every roster insertion (#2386)."""
    for query in PERCENT_INSERTION_QUERIES:
        raw_name = query.rsplit("=", 1)[0]
        expected_url = f"https://e.test/p?{raw_name}=[REDACTED]"
        assert secret_query_parameter(query) == raw_name
        for sink in _SINKS:
            assert redact_url(f"https://e.test/p?{query}", sink=sink) == expected_url, (query, sink)
        assert redact_urls_in_text(f"https://e.test/p?{query}") == expected_url, query
        assert mask_urls_for_display(f"https://e.test/p?{query}") == expected_url, query
        expected_target = f"https://e.test/[REDACTED]?{raw_name}=[REDACTED]"
        _assert_webhook_refused(query, raw_name, expected_target)


def _assert_webhook_refused(query: str, expected_secret: str, expected_target: str) -> None:
    """Assert WebhookTarget projections and exact refusal message for one query."""
    from crawlutron.models.webhook_target import WebhookTarget

    target = WebhookTarget(
        target=NormalizedUrl(f"https://e.test/hook?{query}", policy=HostPolicy.unrestricted())
    )
    assert target.redacted() == expected_target
    assert str(target) == expected_target
    assert repr(target) == f"WebhookTarget({expected_target!r})"
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(f"https://e.test/hook?{query}", host_policy=HostPolicy.unrestricted())
    assert str(caught.value) == (
        f"webhook URL query parameter {expected_secret!r} carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    )


@pytest.mark.parametrize(
    ("envelope", "log_expected", "display_expected"),
    [
        (
            '{"error":"cannot reach https://h/?token=SECVAL7"}',
            '{"error":"cannot reach https://h/?token=[REDACTED]"}',
            '{"error":"cannot reach https://h/?token=[REDACTED]"}',
        ),
        (
            '"https://h/?token=SECVAL7", done',
            '"https://h/?token=[REDACTED]", done',
            '"https://h/?token=[REDACTED]", done',
        ),
        (
            '{"a":"//u:p@h/x?token=SECVAL7"}',
            '{"a":"//[REDACTED]@h/x?token=[REDACTED]"}',
            '{"a":"//[REDACTED]@h/x?token=[REDACTED]"}',
        ),
        ('<a href="https://e.test/p?token=SECVAL7">x</a>', "<a [REDACTED]", "<a [REDACTED]"),
        (
            "<p>line one</p>\n<a href='https://e.test/x?token=SECVAL7'>l</a>",
            "<p>line one</p>\\n<a [REDACTED]",
            "<p>line one</p>\n<a [REDACTED]",
        ),
    ],
)
def test_html_and_json_envelopes_mask_and_stay_idempotent(envelope, log_expected, display_expected):
    """Exact envelope rows: benign JSON survives; content-bearing HTML fail-closes idempotently."""
    for door, expected in (
        (redact_urls_in_text, log_expected),
        (mask_urls_for_display, display_expected),
    ):
        once = door(envelope)
        assert once == expected, (door, once)
        assert door(once) == expected, (door, once)
