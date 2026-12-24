"""Colon, header, JSON/repr assignment grammar matrix for both text doors (#2435, #2386)."""

from __future__ import annotations

import pytest

from safe_url import redact_url
from safe_url.text_spans import AssignmentKind, AssignmentToken, Separator, parse_assignment_key
from safe_url.url_redaction import mask_urls_for_display, redact_urls_in_text
from tests._redaction_helpers import (
    assert_both_doors,
    assert_fresh_masked_idempotent,
    assert_quiet_text_doors,
)

_COLON_ROWS = (
    ("token: live-token", "[REDACTED]"),
    ("token = =", "[REDACTED]"),
    ("token: SECRET next", "[REDACTED]"),
    ("prefix token : SECRET", "prefix [REDACTED]"),
    ("token := SECRET", "[REDACTED]"),
    ("Authorization: Bearer SECRET", "[REDACTED]"),
    ("prefix Authorization: Bearer SECRET next", "prefix [REDACTED]"),
    ("proxy-authorization: Basic SECRET", "[REDACTED]"),
    ("token:live-token", "[REDACTED]"),
    ("token:=SECRET", "[REDACTED]"),
    ('prefix token: "VALUE ONE" next', "prefix [REDACTED] next"),
    ("prefix token: VALUE ONE next", "prefix [REDACTED]"),
)
_COLON_IDS = (
    "S1-colon-attached",
    "S6-fallback-exhausted",
    "S5-plain-tail-failclosed",
    "S2-colon-operator-token",
    "S9-colon-equals",
    "S1-header-authorization",
    "S5-header-tail-failclosed",
    "S1-proxy-authorization",
    "S1-colon-attached-no-space",
    "S9-colon-equals-attached",
    "S1-colon-wrapper-prose",
    "S5-colon-plain-prose",
)


@pytest.mark.parametrize(("text", "expected"), _COLON_ROWS, ids=_COLON_IDS)
def test_colon_header_plain_tail_and_separator_rows(text: str, expected: str) -> None:
    """Kills S1-colon, S2-colon-operator, S5-plain-tail, S6-fallback, S9-colon-equals."""
    assert_both_doors(text, expected)


_JSON_ROWS = (
    ('{"token": "live-token"}', "[REDACTED]"),
    ("{'token': 'live-token'}", "[REDACTED]"),
    ('{"password": "hunter2 two"}', "[REDACTED]"),
    ("{\u201ctoken\u201d: \u201clive-token\u201d}", "[REDACTED]"),
    ("{\u00abtoken\u00bb: \u00ablive-token\u00bb}", "[REDACTED]"),
    ("{ 'token' : 'live-token' }", "{ [REDACTED] }"),
    ('{ "token" : "live-token" }', "{ [REDACTED] }"),
    ('{"token": "live-token", "page": 2}', '[REDACTED] "page": 2}'),
    ('{"token":"VALUE ONE"}', "[REDACTED]"),
    ('"token":"live-token"', "[REDACTED]"),
)
_JSON_IDS = (
    "S4-json-container",
    "S3-single-quoted-key",
    "S4-json-multi-word",
    "S3-curly-quoted-key",
    "S3-guillemet-quoted-key",
    "S3-split-single-quoted-key",
    "S3-split-double-quoted-key",
    "S4-json-tail-preserved",
    "S4-json-attached-wrapper",
    "S3-quoted-attached-key",
)


@pytest.mark.parametrize(("text", "expected"), _JSON_ROWS, ids=_JSON_IDS)
def test_json_repr_container_quoted_key_and_pair_secret_rows(text: str, expected: str) -> None:
    """Kills S3-quoted-key-strip, S4-container-opener, S8-pair-secret, S1-colon."""
    assert_both_doors(text, expected)


_QUIET_ROWS = (
    "https://e.test/p?q=hello",
    "prefix https://e.test/p?q=hello now",
    "time: 12:30",
    "page: 2",
    "prefix page:2",
    "prefix time : 12:30",
    "note: hello",
    "prefix note : hello next",
)
_QUIET_IDS = (
    "S7-absolute-url-quiet",
    "S7-prefixed-url-quiet",
    "S1-time-quiet",
    "S1-page-quiet",
    "S1-attached-page-quiet",
    "S2-spaced-time-quiet",
    "S1-note-quiet",
    "S2-spaced-note-quiet",
)


@pytest.mark.parametrize("text", _QUIET_ROWS, ids=_QUIET_IDS)
def test_quiet_colon_time_url_and_note_rows_stay_byte_identical(text: str) -> None:
    """Kills S6-failclosed-fallback over-masking and S7-URL-scheme-split on quiet rows."""
    assert_both_doors(text, text)


_ASSIGNMENT_KEY_ROWS = (
    ("token=SECRET", AssignmentToken(AssignmentKind.ATTACHED, Separator.EQUALS, "token")),
    ("token:live-token", AssignmentToken(AssignmentKind.ATTACHED, Separator.COLON, "token")),
    ("token:=SECRET", AssignmentToken(AssignmentKind.ATTACHED, Separator.COLON, "token")),
    ("token==SECRET", AssignmentToken(AssignmentKind.ATTACHED, Separator.EQUALS, "token")),
    ("token==", AssignmentToken(AssignmentKind.OPEN, Separator.EQUALS, "token")),
    ("token:=", AssignmentToken(AssignmentKind.OPEN, Separator.COLON, "token")),
    ("=", AssignmentToken(AssignmentKind.OPEN, Separator.EQUALS, "")),
    (":", AssignmentToken(AssignmentKind.OPEN, Separator.COLON, "")),
    ("==", AssignmentToken(AssignmentKind.OPEN, Separator.EQUALS, "")),
    (":=", AssignmentToken(AssignmentKind.OPEN, Separator.COLON, "")),
    ("=VALUE", AssignmentToken(AssignmentKind.ATTACHED, Separator.EQUALS, "")),
    ('"token="', AssignmentToken(AssignmentKind.OPEN, Separator.EQUALS, "token")),
    ('("token=")', AssignmentToken(AssignmentKind.OPEN, Separator.EQUALS, "token")),
    ('(("token="))', AssignmentToken(AssignmentKind.OPEN, Separator.EQUALS, "token")),
    ('{"token":', AssignmentToken(AssignmentKind.OPEN, Separator.COLON, "token")),
    ("{\u201ctoken\u201d:", AssignmentToken(AssignmentKind.OPEN, Separator.COLON, "token")),
    ('{"token":"live-token"}', AssignmentToken(AssignmentKind.ATTACHED, Separator.COLON, "token")),
    ("{'token':'live-token'}", AssignmentToken(AssignmentKind.ATTACHED, Separator.COLON, "token")),
    ("page", AssignmentToken(AssignmentKind.NONE, None, "page")),
)
_ASSIGNMENT_KEY_IDS = (
    "equals-attached",
    "colon-attached",
    "colon-equals-attached",
    "double-equals-attached",
    "double-equals-open",
    "colon-equals-open",
    "equals-only",
    "colon-only",
    "double-equals-only",
    "colon-equals-only",
    "equals-leading-value",
    "quoted-open-key",
    "paren-quoted-open-key",
    "double-paren-quoted-open-key",
    "json-container-open-key",
    "curly-quoted-open-key",
    "json-container-attached",
    "single-quoted-container-attached",
    "plain-none",
)


@pytest.mark.parametrize(("token", "expected"), _ASSIGNMENT_KEY_ROWS, ids=_ASSIGNMENT_KEY_IDS)
def test_parse_assignment_key_returns_exact_typed_tokens(token: str, expected: AssignmentToken) -> None:
    """Kills S1-colon-separator, S2-separator-run, S3-quoted-key, S4-container, S9-colon-equals."""
    assert parse_assignment_key(token) == expected


@pytest.mark.parametrize(
    "url",
    (
        "https://e.test/p?token=SECRET",
        "https://e.test/p?q=hello",
        "https://e.test/p?token=",
        "/p?token=SECRET",
        "//host:8443/x",
    ),
)
def test_url_tokens_are_never_split_on_the_scheme_separator(url: str) -> None:
    """Kills S7-URL-scheme-guard mutant: scheme colon parsed as a header separator."""
    parsed = parse_assignment_key(url)
    assert parsed.kind is AssignmentKind.NONE
    assert parsed.separator is None


def test_readme_redaction_examples_are_pinned_exact_both_doors() -> None:
    """Kills README examples 99-101 drift and S4/S1 example regressions across both doors."""
    assert redact_url("https://x.test/p?token=abc&a=1") == "https://x.test/p?[REDACTED]"
    assert redact_url("https://x.test/p?q=hello%26world") == "https://x.test/p?q=hello%26world"
    assert redact_urls_in_text("see https://x.test/p?token=abc now") == "see [REDACTED] now"
    assert mask_urls_for_display("see https://x.test/p?token=abc now") == "see [REDACTED] now"
    assert redact_urls_in_text("https://x.test/p?token=abc&a=1") == "[REDACTED]"
    assert mask_urls_for_display("https://x.test/p?token=abc&a=1") == "[REDACTED]"
    quiet = "https://x.test/p?q=hello%26world"
    assert redact_urls_in_text(quiet) == quiet
    assert mask_urls_for_display(quiet) == quiet


_EDGE_ROWS = (
    ("token = https://e.test/p?token= SECRET next", "[REDACTED] next"),
    ("https://e.test/p?token=\u00a0 SECRET", "[REDACTED]"),
    ("(https://e.test/token)\u00a0 = 5", "(https://e.test/token)\u00a0 = 5"),
)


@pytest.mark.parametrize(
    ("text", "expected"),
    _EDGE_ROWS,
    ids=(
        "N12-open-pair-in-value",
        "M36-trailing-invisible-trim",
        "M36-trailing-invisible-wrapper-trim",
    ),
)
def test_open_pair_value_and_trailing_invisible_edge_rows(text: str, expected: str) -> None:
    """Kills N12-open-pair-in-value and M36-trailing-invisible-trim mutants."""
    assert_both_doors(text, expected)


def test_bare_at_evil_com_domain_quiet_reversal_row_and_docstring() -> None:
    """Quiet reversal: bare @evil.com is a benign email domain, not a credential span."""
    text = "@evil.com"
    assert redact_urls_in_text(text) == text
    assert mask_urls_for_display(text) == text


def test_masked_assignment_rows_are_idempotent_after_fresh_nonidentity_mask() -> None:
    """Kills ID1-identity-door and ID2-remask-marker on colon and JSON assignment rows."""
    secret_rows = [text for text, expected in _COLON_ROWS if expected != text]
    secret_rows.extend(text for text, expected in _JSON_ROWS if expected != text)
    assert_fresh_masked_idempotent(secret_rows)


def test_quiet_assignment_rows_are_byte_identical_both_doors() -> None:
    """Kills ID1-identity-door on quiet rows and S7 over-masking quiet URLs."""
    assert_quiet_text_doors(list(_QUIET_ROWS))


def test_parse_assignment_key_empty_token_is_none() -> None:
    """Kills mutant: an empty token fabricating an assignment kind."""
    assert parse_assignment_key("") == AssignmentToken(AssignmentKind.NONE, None, "")
