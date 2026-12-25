"""One fail-closed redaction chokepoint: components mask whole, tokens mask whole (#2386, #2435).

Every row pins an exact whole-string value for both sinks and every public door, so an
early terminator, a partial pair mask or an unparseable leak fails by value.
"""

from __future__ import annotations

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._redaction_helpers import assert_text as _assert_text
from tests._redaction_helpers import assert_url as _assert_url

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_TEXT_DOORS = (redact_urls_in_text, mask_urls_for_display)


# ---------------------------------------------------------------- URL components

_QUERY_SECRETS = (
    "token=SECRET",
    "q=hello&token=SECRET",
    "token=SECRET?tail",
    "token=SECRET?tail&page=2",
    "a=1&token=SECRET?tail",
    "q=token%3Dabc",
    "q=token%3Dabc+def",
    "q=a%3Dtoken%3DSECRET",
    "next=%253Ftoken%253DSECRET",
    "q=%2526token%253DSECRET",
    "x%3Btoken%3DSECRET=1",
    "a=1&amp;token&=SECRET",
    "a=1&equals;token=SECRET",
    "token;=SECRET",
    "token;%3DSECRET",
    "token%3B=SECRET",
    "ke%79=abc",
    "%74oken=abc",
    "&token;=x",
    "token;=x",
    "token=;x",
    "a=1;%2574oken=2",
    "page=2&%2574oken",
    "to%ken=abc",
    "%ztoken=abc",
    "a=1;page=2;token=SECRET",
    "token=SECRET#tail",
    "token=SECRET&page=2",
    "q=SECRET%3Ftoken%3Dabc",
)


@pytest.mark.parametrize("query", _QUERY_SECRETS)
def test_any_secret_or_ambiguous_query_field_masks_the_whole_query(query: str) -> None:
    """Kills mutant: partial per-pair masking that leaves a nested or encoded tail."""
    _assert_url(f"https://e.test/p?{query}", "https://e.test/p?[REDACTED]")
    _assert_text(f"https://e.test/p?{query}", "[REDACTED]")


@pytest.mark.parametrize(
    "query",
    [
        "q=hello%26world",
        "q=hello%3Dworld",
        "q=100%25",
        "q=%zz",
        "q=hello%2fworld",
        "a=b%26c=d",
        "q=a+b",
        "flag",
        "n=1%3B2",
        "v=%2526",
        "page=2",
        "q=hello&page=2",
        "page=%C3%A9%C3%A9a.b~c%3B",
        "page=a%26b",
        "p=a%3B",
        "p=%26",
        "q=%2520",
        "email=user@example.com",
    ],
)
def test_quiet_queries_are_returned_byte_identically(query: str) -> None:
    """Quiet contract (#1989): no secret name means no decode, split or re-encode."""
    url = f"https://e.test/p?{query}"
    _assert_url(url, url)
    _assert_text(url, url, keep=False)


@pytest.mark.parametrize(
    "path",
    [
        "p;token=SECRET",
        "p%3Btoken%3DSECRET",
        "p;token%3DSECRET",
        "p;ke%79=abc",
        "p/token=SECRET",
        "p/x;token=SECRET",
        "x/token=SECRET",
    ],
)
def test_a_path_secret_or_ambiguous_field_masks_the_whole_path(path: str) -> None:
    """Kills mutant: path matrix parameters and encoded pairs never scanned."""
    _assert_url(f"https://e.test/{path}", "https://e.test/[REDACTED]")
    _assert_text(f"https://e.test/{path}", "[REDACTED]")


@pytest.mark.parametrize(
    "path",
    [
        "docs/services/pricing",
        "p/q=hello",
        "p;page=2",
        "p/x;page=2",
        "img/a%20b.png",
        "pin/1",
        "@user",
    ],
)
def test_quiet_paths_are_returned_byte_identically(path: str) -> None:
    """Quiet row: ordinary paths and ordinary matrix params keep every byte."""
    url = f"https://e.test/{path}"
    _assert_url(url, url)
    _assert_text(url, url, keep=False)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:pass@host/x", "https://[REDACTED]@host/x"),
        ("https://@host/x", "https://@host/x"),
        ("https://user:pass@host;token=SECRET/x", "https://[REDACTED]/x"),
        ("https://host;token=SECRET", "https://[REDACTED]"),
        ("https://host;token%3DSECRET", "https://[REDACTED]"),
        ("https://host;ke%79=abc/p", "https://[REDACTED]/p"),
        ("https://user:pass@host;page=2/p", "https://[REDACTED]@host;page=2/p"),
        ("https://host;page=2", "https://host;page=2"),
        ("https://host/user:pass@evil/x", "https://host/[REDACTED]"),
        ("//user:pass@host/x?token=SECRET", "//[REDACTED]@host/x?[REDACTED]"),
        ("https://user%3ASECVAL9%40host/x", "https://[REDACTED]/x"),
        ("https://u%3Ap%40h/x", "https://[REDACTED]/x"),
        ("https://e.test/u%3Av%40h/x", "https://e.test/[REDACTED]"),
        ("https://user&colon;SECVAL9&commat;host/x", "https://[REDACTED]/x"),
        ("https://e.test/user&colon;pass&commat;host/x", "https://e.test/[REDACTED]"),
        ("https://host/u%3Av%40h/x", "https://host/[REDACTED]"),
        ("https://u:a;b@evil.example/x", "https://[REDACTED]@evil.example/x"),
        ("https://u:a&b@evil.example/x", "https://[REDACTED]@evil.example/x"),
        ("https://host/u:a;b@evil.example/x", "https://host/[REDACTED]"),
        ("https://host/u:a&b@evil.example/x", "https://host/[REDACTED]"),
        ("https://u%3Av%3Bx%40host.example/x", "https://[REDACTED]/x"),
        ("https://host/u%3Av%3Bx%40evil.example/x", "https://host/[REDACTED]"),
        ("https://u&colon;v&semi;x&commat;host.example/x", "https://[REDACTED]/x"),
        ("https://host/u&colon;v&semi;x&commat;evil.example/x", "https://host/[REDACTED]"),
        ("https://e.test/p?next=token=SECRET", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?a=1&next=token=SECRET&page=2", "https://e.test/p?[REDACTED]"),
        ("https://e.test/next=token=SECRET", "https://e.test/[REDACTED]"),
        ("https://host;next=token=SECRET/x", "https://[REDACTED]/x"),
        ("https://next=token=SECRET.example/x", "https://[REDACTED]/x"),
        ("https://e.test/p?u:a;b@evil=1", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?next=u:a;b@evil", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?next=u%3Av%3Bx%40evil", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?next=u&colon;v&semi;x&commat;evil", "https://e.test/p?[REDACTED]"),
        ("https://e.test/u:a;b@evil=1", "https://e.test/[REDACTED]"),
        ("https://e.test/u:v;x@evil=1", "https://e.test/[REDACTED]"),
        ("https://e.test/u%3Av%3Bx%40evil=1", "https://e.test/[REDACTED]"),
        ("https://e.test/u&colon;v&semi;x&commat;evil=1", "https://e.test/[REDACTED]"),
    ],
)
def test_authority_and_path_userinfo_rules_are_exact(url: str, expected: str) -> None:
    """Kills mutant: hostport pair syntax or path userinfo escaping the authority fence."""
    _assert_url(url, expected)


def test_authority_log_word_masks_in_log_sink_only() -> None:
    """Kills mutant: authority hostport bypassing the shared name predicate per sink."""
    assert redact_url("https://host;code=9") == "https://[REDACTED]"
    assert redact_url("https://host;code=9", sink=NameSink.CALLER_VISIBLE) == "https://host;code=9"


def test_fragment_is_dropped_by_default_and_masked_when_kept() -> None:
    """Kills mutant: default keep_fragment or partial fragment pairs."""
    assert redact_url("https://e.test/p#token=SECRET") == "https://e.test/p"
    assert redact_url("https://e.test/p#token=SECRET", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    assert (
        redact_url("https://e.test/p#next=token=SECRET", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    )
    assert redact_url("https://e.test/p#u:a;b@evil", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    assert redact_url("https://e.test/p#u:a;b@evil=1", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    assert (
        redact_url("https://e.test/p#u%3Av%3Bx%40evil=1", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    )
    assert redact_url("https://e.test/p#page=2", keep_fragment=True) == "https://e.test/p#page=2"
    assert redact_url("https://e.test/p#%zz", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    assert redact_url("https://e.test/p#tok&#x65;n", keep_fragment=True) == "https://e.test/p#[REDACTED]"
    _assert_text("https://e.test/p#token=SECRET", "[REDACTED]")
    _assert_text("https://e.test/p#page=2", "https://e.test/p#page=2", keep=True)
    _assert_text("https://e.test/p#page=2", "https://e.test/p#page=2", keep=False)


def test_path_only_secret_without_mask_path_is_a_named_residual() -> None:
    """NAMED RESIDUAL (PR #2455 P2-5): a path word without a secret name needs mask_path."""
    url = "https://e.test/sk_live_abc123/report"
    assert redact_url(url) == url
    assert redact_url(url, mask_path=True) == "https://e.test/[REDACTED]"


def test_direct_door_masks_entity_split_query_and_marks_whole_url_unparseable() -> None:
    """Kills mutant: an HTML entity hiding the fragment split leaves a secret in the URL."""
    url = "https://e.test/p?tok&#x65;n=SECRET"
    _assert_url(url, "<unparseable-url>")
    assert redact_url(url, keep_fragment=True) == "<unparseable-url>"
    _assert_text(url, "[REDACTED]")


@pytest.mark.parametrize(
    "url",
    [
        "https://e.test/p?q=%zz",
        "https://e.test/p?q=%25",
        "https://e.test/p?q=%2520",
        "https://e.test/p?q=100%25",
        "https://e.test/p?q=hello%26world",
    ],
)
def test_quiet_percent_forms_converge_and_stay_byte_identical(url: str) -> None:
    """Quiet convergence rows: stable percent forms return every byte."""
    _assert_url(url, url)
    _assert_text(url, url, keep=False)


@pytest.mark.parametrize(
    "url",
    [
        "not a url at all",
        "notaurl?token=SECRET",
        "https:///x",
        "https:////x",
        "https://///x",
        "///",
        "////",
        "/////",
        "//////",
        "//",
        "foo bar://x",
        "https://user:pass@[::1/path?token=SECRET",
        "https://e.test/p\x01token=x",
        "https://e.test/p with space",
    ],
)
def test_direct_door_fails_closed_on_unparseable_or_empty_netloc(url: str) -> None:
    """Kills mutant: fabricating a scheme, preserving empty-netloc slashes or parsing controls."""
    _assert_url(url, "<unparseable-url>")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/p?q=hello", "/p?q=hello"),
        ("./x?q=hello", "./x?q=hello"),
        ("../x?q=hello", "../x?q=hello"),
        ("?q=hello", "?q=hello"),
        ("#frag", ""),
        ("/p?token=SECRET", "/p?[REDACTED]"),
        ("?token=SECRET", "?[REDACTED]"),
        ("#token=SECRET", ""),
        ("//cdn.test/img.jpg?page=2", "//cdn.test/img.jpg?page=2"),
        ("//user:pass@host/x", "//[REDACTED]@host/x"),
    ],
)
def test_explicit_relative_and_protocol_relative_forms_are_accepted(url: str, expected: str) -> None:
    """Kills mutant: relative refs rejected as unparseable or protocol-relative losing its form."""
    _assert_url(url, expected)


def test_mask_path_masks_non_empty_path_and_keeps_root() -> None:
    """Kills mutant: dropping mask_path on direct door or over-masking the root path."""
    assert redact_url("https://host/path", mask_path=True) == "https://host/[REDACTED]"
    assert redact_url("https://host/", mask_path=True) == "https://host/"


# ---------------------------------------------------------------- whitespace-token text doors

_TEXT_SECRET_ROWS = (
    ("see https://e.test/p?token=SECRET now", "see [REDACTED] now"),
    ("https://e.test/p?token: SECRET next", "[REDACTED]"),
    ("https://e.test/p#token: SECRET next", "[REDACTED]"),
    ("https://e.test/p?page=2&token: SECRET next", "[REDACTED]"),
    ("/nonexistent/p;token=SECRETVAL: policy files", "[REDACTED]: policy files"),
    ("/nonexistent/p%3Btoken%3DSECRETVAL: policy files", "[REDACTED]: policy files"),
    ("/p?token-: SECRET", "[REDACTED]"),
    ("token=SECRET?tail", "[REDACTED]"),
    ("token=SECRET?tail&page=2", "[REDACTED]"),
    ("a=1&token=SECRET?tail&page=2", "[REDACTED]"),
    ("x/token=SECRET?tail", "[REDACTED]"),
    ("x#token=SECRET?tail", "[REDACTED]"),
    ("x?token=SECRET?tail", "[REDACTED]"),
    ("https://h/p?token=SECRET?tail", "[REDACTED]"),
    ('"https://h/p?token=SECRET", done', "[REDACTED] done"),
    ('{"error":"token=SECRET"}', "[REDACTED]"),
    ("token=SECRET&page=2", "[REDACTED]"),
    ("token=SECRET;page=2", "[REDACTED]"),
    ("/p%3Btoken%3DSECRET", "[REDACTED]"),
    ("notaurl?token=SECRET", "[REDACTED]"),
    ("notaurl/p;token=SECRET", "[REDACTED]"),
    ("a=1;token=SECRET", "[REDACTED]"),
    ("https://a.test/x?q=https://b.test/?token=SECRET", "[REDACTED]"),
    ("//user:pass@host/p?token=SECRET", "[REDACTED]"),
    ("user:secret@host/path", "[REDACTED]"),
    ("tok&#x65;n=SECRET", "[REDACTED]"),
    ("token=ab&#x3E;cd", "[REDACTED]"),
    ("token=abc%3Fdef", "[REDACTED]"),
    ("to%ken=SECRET", "[REDACTED]"),
    ("%ztoken=SECRET", "[REDACTED]"),
    ("%ztoken", "[REDACTED]"),
    ("&token;=x", "[REDACTED]"),
    ("token;=SECRET", "[REDACTED]"),
    ("token=;SECRET", "[REDACTED]"),
    ("<a href=https://e.test/p?token=SECRET>l</a>", "<a [REDACTED]"),
    ("///", "[REDACTED]"),
    ("////", "[REDACTED]"),
    ("/////", "[REDACTED]"),
    ("//////", "[REDACTED]"),
    ("https:///x", "[REDACTED]"),
    ("https:////x", "[REDACTED]"),
    ("//[::1?token=SECRET", "[REDACTED]"),
    ("https://user%3ASECVAL9%40host/x", "[REDACTED]"),
    ("https://u%3Ap%40h/x", "[REDACTED]"),
    ("https://e.test/u%3Av%40h/x", "[REDACTED]"),
    ("https://user&colon;SECVAL9&commat;host/x", "[REDACTED]"),
    ("https://e.test/user&colon;pass&commat;host/x", "[REDACTED]"),
    ("https://e.test/p?next=token=SECRET", "[REDACTED]"),
    ("https://e.test/p?a=1&next=token=SECRET&page=2", "[REDACTED]"),
    ("https://e.test/next=token=SECRET", "[REDACTED]"),
    ("https://u:a;b@evil.example/x", "[REDACTED]"),
    ("https://u:a&b@evil.example/x", "[REDACTED]"),
    ("https://host/u:a;b@evil.example/x", "[REDACTED]"),
    ("https://host/u:a&b@evil.example/x", "[REDACTED]"),
    ("https://u%3Av%3Bx%40host.example/x", "[REDACTED]"),
    ("https://host/u%3Av%3Bx%40evil.example/x", "[REDACTED]"),
    ("https://u&colon;v&semi;x&commat;host.example/x", "[REDACTED]"),
    ("https://host/u&colon;v&semi;x&commat;evil.example/x", "[REDACTED]"),
    ("https://e.test/p?u:a;b@evil=1", "[REDACTED]"),
    ("https://e.test/p?next=u:a;b@evil", "[REDACTED]"),
    ("https://e.test/p?next=u%3Av%3Bx%40evil", "[REDACTED]"),
    ("https://e.test/p?next=u&colon;v&semi;x&commat;evil", "[REDACTED]"),
    ("https://e.test/p#next=token=SECRET", "[REDACTED]"),
    ("https://e.test/p#u:a;b@evil=1", "[REDACTED]"),
    ("https://e.test/u:a;b@evil=1", "[REDACTED]"),
    ("https://e.test/u%3Av%3Bx%40evil=1", "[REDACTED]"),
    ("https://host;next=token=SECRET/x", "[REDACTED]"),
    ("https://next=token=SECRET.example/x", "[REDACTED]"),
)


@pytest.mark.parametrize(("text", "expected"), _TEXT_SECRET_ROWS)
def test_text_doors_replace_the_whole_whitespace_token_when_secret_or_ambiguous(
    text: str, expected: str
) -> None:
    """Kills mutant: a URL-span scanner leaving a tail or partial component in the token."""
    _assert_text(text, expected)


_QUIET_TEXT_ROWS = (
    "page=2",
    "/p/q=hello",
    "q=hello&page=2",
    "host;page=2",
    "//cdn.test/img.jpg?page=2",
    "user@example.com",
    "100%",
    "visit https://e.test/p?q=hello now",
    "<a href=https://e.test/p?q=hello>l</a>",
    '"https://h/p?q=hello", done',
    "a=1;page=2",
    "hello world",
    "q=hello%26world",
    "q=100%25",
    "q=%zz",
    "q=hello%2fworld",
    "page=%C3%A9%C3%A9a.b~c%3B",
    "line one\nhttp://host/p?q=hello\nline two",
)


@pytest.mark.parametrize("text", _QUIET_TEXT_ROWS)
def test_quiet_text_keeps_whitespace_and_bytes_except_log_controls(text: str) -> None:
    """Quiet contract: whitespace preserved, LOG escapes controls, display keeps bytes."""
    logged = redact_urls_in_text(text)
    display = mask_urls_for_display(text)
    assert display == text
    expected_log = text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    assert logged == expected_log


def test_whitespace_only_and_empty_text_round_trip() -> None:
    """Kills mutant: token splitting dropping or rewriting the whitespace envelope."""
    for text in ("", " ", "  \t\n  ", "\r\n"):
        assert redact_urls_in_text(text) == (
            text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
        )
        assert mask_urls_for_display(text) == text


def test_log_door_still_escapes_controls_and_line_boundaries() -> None:
    """Kills mutant: dropping _log_safe from the LOG door when the parser was deleted."""
    hostile = "a\nb\rc\td\x00e\x1ff\x7fg\x85h\u2028i\u2029j"
    safe = redact_urls_in_text(hostile)
    assert safe == "a\\nb\\rc\\td\\x00e\\x1ff\\x7fg\\x85h\\u2028i\\u2029j"
    assert mask_urls_for_display(hostile) == hostile


def test_text_doors_are_idempotent_across_secret_and_quiet_rows() -> None:
    """Kills mutant: a second pass degrading a marker or re-masking a quiet token."""
    rows = (*(text for text, _expected in _TEXT_SECRET_ROWS), *_QUIET_TEXT_ROWS)
    for text in rows:
        for door in _TEXT_DOORS:
            once = door(text, keep_fragment=True)
            assert door(once, keep_fragment=True) == once, (text, door)


def test_direct_url_doors_are_idempotent_across_both_sinks_and_fragment_modes() -> None:
    """Kills mutant: a masked component re-entering the scanner and changing shape."""
    rows = (
        "https://e.test/p?token=SECRET",
        "https://e.test/p?q=token%3Dabc",
        "https://e.test/p;token=SECRET",
        "https://user:pass@host/x",
        "https://host;token=SECRET",
        "https://e.test/p#token=SECRET",
        "https://e.test/p?q=hello",
        "https://e.test/p?q=100%25",
    )
    for url in rows:
        for sink in _SINKS:
            for keep in (False, True):
                once = redact_url(url, sink=sink, keep_fragment=keep)
                assert redact_url(once, sink=sink, keep_fragment=keep) == once, (url, sink, keep)


@pytest.mark.parametrize(
    "url", ["https://e.test/p?[REDACTED]", "https://[REDACTED]@h/x", "https://e.test/[REDACTED]"]
)
def test_literal_marker_input_is_not_trusted_and_stays_idempotent(url: str) -> None:
    """Kills mutant: a branch that trusts an attacker's literal marker to skip scanning."""
    for sink in _SINKS:
        once = redact_url(url, sink=sink, keep_fragment=True)
        assert redact_url(once, sink=sink, keep_fragment=True) == once
    text = f"see {url} now"
    once_text = redact_urls_in_text(text, keep_fragment=True)
    assert redact_urls_in_text(once_text, keep_fragment=True) == once_text
