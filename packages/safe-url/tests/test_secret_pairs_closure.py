"""Shared typed pair grammar closure matrix for URL and text redaction doors (#2455)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.secret_pairs import (
    PAIR_POLICIES,
    PairCandidate,
    PairContext,
    PairKind,
    PairScanPolicy,
    ValuelessRule,
    first_secret_pair,
    has_secret_pair,
    pair_candidates,
    path_pair_shape,
    tail_pair_name,
    trailing_separator,
)
from safe_url.text_delimiters import DELIMITERS, Separator
from safe_url.url_redaction import credential_finding, mask_urls_for_display, redact_url, redact_urls_in_text

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_URL_FIELD = PAIR_POLICIES[PairContext.URL_FIELD]
_AUTHORITY = PAIR_POLICIES[PairContext.AUTHORITY_FIELD]
_TEXT_TOKEN = PAIR_POLICIES[PairContext.TEXT_TOKEN]


def _assert_text_doors(url: str, expected: str) -> None:
    for door in (
        lambda value: redact_urls_in_text(value, keep_fragment=True, escape_controls=False),
        lambda value: mask_urls_for_display(value, keep_fragment=True),
    ):
        assert door(url) == expected, (url, door)


def _assert_masked(url: str, url_expected: str) -> None:
    for sink in _SINKS:
        assert redact_url(url, keep_fragment=True, sink=sink) == url_expected, (url, sink)
    assert credential_finding(url) is not None, url
    _assert_text_doors(url, "[REDACTED]")


def _assert_quiet_url(url: str) -> None:
    for sink in _SINKS:
        assert redact_url(url, keep_fragment=True, sink=sink) == url, (url, sink)
    assert credential_finding(url) is None, url
    _assert_text_doors(url, url)


def _assert_quiet_text(text: str) -> None:
    assert redact_urls_in_text(text, escape_controls=False) == text, text
    assert mask_urls_for_display(text) == text, text


def test_pair_types_policies_and_candidate_are_typed_and_frozen() -> None:
    """Kills mutant: stringly pair kind/context/rule or mutable candidate policy."""
    assert {kind.value for kind in PairKind} == {"separated", "valueless", "userinfo"}
    assert {ctx.value for ctx in PairContext} == {"url_field", "authority_field", "text_token"}
    assert {rule.value for rule in ValuelessRule} == {"any", "shaped", "none"}
    assert set(PAIR_POLICIES) == {PairContext.URL_FIELD, PairContext.AUTHORITY_FIELD, PairContext.TEXT_TOKEN}
    candidate = PairCandidate(PairKind.SEPARATED, "token", "SECRET", Separator.COLON, 2)
    policy = PairScanPolicy(PairContext.TEXT_TOKEN, ValuelessRule.SHAPED)
    assert pair_candidates("q=token:SECRET", policy=_URL_FIELD)[1] == candidate
    candidate_field, policy_field = "name", "valueless"
    with pytest.raises(FrozenInstanceError):
        setattr(candidate, candidate_field, "page")
    with pytest.raises(FrozenInstanceError):
        setattr(policy, policy_field, ValuelessRule.NONE)


@pytest.mark.parametrize(
    ("text", "names", "separators", "values", "offsets"),
    [
        (
            "q=token:SECRET",
            ("q", "token"),
            (Separator.EQUALS, Separator.COLON),
            ("token:SECRET", "SECRET"),
            (0, 2),
        ),
        (
            "token:SECRET=1",
            ("token", "SECRET"),
            (Separator.COLON, Separator.EQUALS),
            ("SECRET=1", "1"),
            (0, 6),
        ),
        (
            "q=hello:world",
            ("q", "hello"),
            (Separator.EQUALS, Separator.COLON),
            ("hello:world", "world"),
            (0, 2),
        ),
    ],
)
def test_pair_candidates_emit_names_before_every_run_and_never_the_value_tail(
    text: str,
    names: tuple[str, ...],
    separators: tuple[Separator, ...],
    values: tuple[str, ...],
    offsets: tuple[int, ...],
) -> None:
    """Kills M-F1-sep and M-F1-firstonly: dropping colon or emitting only the first name."""
    candidates = pair_candidates(text, policy=_URL_FIELD)
    assert tuple(candidate.kind for candidate in candidates) == (PairKind.SEPARATED,) * len(names)
    assert tuple(candidate.name for candidate in candidates) == names
    assert tuple(candidate.separator for candidate in candidates) == separators
    assert tuple(candidate.value for candidate in candidates) == values
    assert tuple(candidate.offset for candidate in candidates) == offsets
    assert "world" not in names


def test_valueless_rules_and_wrapper_stripping_are_context_specific() -> None:
    """Kills M-F1-valueless-text and M-F1-wrappers: wrapper/valueless rules not shared."""
    assert pair_candidates("token", policy=_URL_FIELD)[0] == PairCandidate(
        PairKind.VALUELESS, "token", None, None, 0
    )
    assert pair_candidates("token", policy=PairScanPolicy(PairContext.URL_FIELD, ValuelessRule.NONE)) == ()
    assert pair_candidates("token", policy=_TEXT_TOKEN) == ()
    assert pair_candidates("flag", policy=_TEXT_TOKEN) == ()
    assert pair_candidates("?token", policy=_TEXT_TOKEN)[0].kind is PairKind.VALUELESS
    assert pair_candidates('"token":SECRET', policy=_TEXT_TOKEN)[0].name == "token"
    assert pair_candidates("(token):SECRET", policy=_TEXT_TOKEN)[0].name == "token"
    assert pair_candidates('{"token":"SECRET"}', policy=_TEXT_TOKEN)[0].name == "token"


def test_path_shape_trailing_separator_and_tail_pair_name_helpers_are_exact() -> None:
    """Kills F5 path_valueless=False, trailing separator wrapper scan, tail field split drift."""
    assert [path_pair_shape(value) for value in ("p;x", "p=x", "p:x", "p&x", "p/token", "token", "")] == [
        True,
        True,
        True,
        True,
        False,
        False,
        False,
    ]
    assert trailing_separator("token:=") is Separator.COLON
    assert trailing_separator("token==") is Separator.EQUALS
    assert trailing_separator("token=") is Separator.EQUALS
    assert trailing_separator("token") is None
    assert trailing_separator("token=(a:") is None
    assert tail_pair_name("?token:", sink=NameSink.LOG) == "token"
    assert tail_pair_name("https://e.test/p/token-:", sink=NameSink.LOG) == "token"
    assert tail_pair_name("?token=1:", sink=NameSink.LOG) is None
    assert tail_pair_name("?page:", sink=NameSink.LOG) is None
    assert tail_pair_name("token", sink=NameSink.LOG) is None


@pytest.mark.parametrize(
    ("text", "policy", "secret"),
    [
        ("u:p@host", _TEXT_TOKEN, True),
        ("https://u:p@host", _TEXT_TOKEN, True),
        ("//user:pass@host/x", _TEXT_TOKEN, True),
        ("https://@host/x", _TEXT_TOKEN, False),
        ("https://token.example:8080/p", _TEXT_TOKEN, False),
        ("//[::1]:8080/@user", _TEXT_TOKEN, False),
        ("q=token:SECRET", _URL_FIELD, True),
        ("host;q=token:SECRET", _AUTHORITY, True),
        ("token", PairScanPolicy(PairContext.URL_FIELD, ValuelessRule.NONE), False),
    ],
)
def test_userinfo_scheme_exclusion_and_authority_context_are_exact(
    text: str, policy: PairScanPolicy, secret: bool
) -> None:
    """Kills M-F1-userinfo and M-F1-authority: scheme colon or host:port read as userinfo."""
    assert has_secret_pair(text, policy=policy) is secret, text


_URL_SECRET_ROWS = (
    ("https://e.test/p?q=token:S3CR3TXYZ", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=token%3AS3CR3TXYZ", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=token%253AS3CR3TXYZ", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=token&#58;S3CR3TXYZ", "<unparseable-url>"),
    ("https://e.test/p?q=token&colon;S3CR3TXYZ", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=token%25253AS3CR3TXYZ", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?token:SECRET=1", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=token:SECRET", "https://e.test/p?[REDACTED]"),
    ('https://e.test/p?q="token":SECRET', "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=(token):SECRET", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=token%3ASECRET", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=((token:SECRET))", "https://e.test/p?[REDACTED]"),
    ("https://e.test/p?q=((token%3ASECRET))", "https://e.test/p?[REDACTED]"),
    ("https://e.test/token:SECRET", "https://e.test/[REDACTED]"),
    ("https://e.test/token%3ASECRET", "https://e.test/[REDACTED]"),
    ("https://e.test/p;q=token:SECRET", "https://e.test/[REDACTED]"),
    ("https://e.test/p;token:SECRET", "https://e.test/[REDACTED]"),
    ("https://e.test/p;token", "https://e.test/[REDACTED]"),
    ("https://e.test/p&token", "https://e.test/[REDACTED]"),
    ("https://e.test/p;password", "https://e.test/[REDACTED]"),
    ("https://e.test/(token:SECRET)", "https://e.test/[REDACTED]"),
    ("https://e.test/p(token:SECRET", "https://e.test/[REDACTED]"),
    ("https://e.test/p#q=token:SECRET", "https://e.test/p#[REDACTED]"),
    ("https://e.test/p#token:SECRET", "https://e.test/p#[REDACTED]"),
    ("https://e.test/p#token%3ASECRET", "https://e.test/p#[REDACTED]"),
    ("https://token%3ASECRET@host/x", "https://[REDACTED]@host/x"),
    ("https://u:p@host/x", "https://[REDACTED]@host/x"),
    ("https://host;token=SECRET", "https://[REDACTED]"),
    ("https://host;token%3DSECRET", "https://[REDACTED]"),
    ("https://host;password", "https://[REDACTED]"),
    ("https://host;password/path", "https://[REDACTED]/path"),
    ("https://host;q=token%3ASECRET/x", "<unparseable-url>"),
    ("https://host;token:SECRET/x", "<unparseable-url>"),
)


@pytest.mark.parametrize(("url", "expected"), _URL_SECRET_ROWS)
def test_nested_colon_pair_matrix_masks_every_component_and_text_token(url: str, expected: str) -> None:
    """Kills F1 leak matrix: query/path/fragment/authority nesting, encodings, wrappers, valueless."""
    _assert_masked(url, expected)


@pytest.mark.parametrize(
    "url",
    [
        "https://e.test/p?q=hello",
        "https://e.test/p?q=token",
        "https://e.test/p?q=hello%26world",
        "https://e.test/p?q=100%25",
        "https://e.test/p?q=%zz",
        "https://e.test/p?q=hello&page=2",
        "https://e.test/token",
        "https://e.test/p/token",
        "https://e.test/p;page=2",
        "https://e.test/p#page=2",
        "https://e.test/p?q=code",
        "https://@host/x",
        "https://token.example:8080/p",
        "https://token.example.com/path?q=hello",
        "https://code.example.com/path?q=hello",
        "https://e.test/p?email=user@example.com",
    ],
)
def test_quiet_url_rows_stay_byte_identical_across_every_door(url: str) -> None:
    """Kills M-F1-quiet-url, M-F1-authority-guard and userinfo over-masking on quiet rows."""
    _assert_quiet_url(url)


@pytest.mark.parametrize(
    "text",
    [
        "email=user@example.com",
        "(https://e.test/token) = 5",
        "flag",
        "token",
        "?q=hello",
        "?q=token",
        "page=2",
    ],
)
def test_quiet_text_rows_stay_byte_identical_both_doors(text: str) -> None:
    """Kills M-F1-valueless-text and wrapper stripping over-masking quiet text tokens."""
    _assert_quiet_text(text)


@pytest.mark.parametrize("row", DELIMITERS)
def test_existing_wrapped_quiet_rows_stay_byte_identical(row) -> None:
    """Kills M-F1-wrappers: newly shared scanner changing wrapped quiet URL behavior."""
    opener, closer = row.opener, row.closer
    _assert_quiet_text(f"{opener}https://e.test/p?q=hello{closer}")
    _assert_quiet_text(f"{opener}https://e.test/token{closer}")
    _assert_quiet_text(f"{opener}https://e.test/token{closer} = 5")


def test_a_url_token_is_never_quieter_than_its_plain_text() -> None:
    """Kills M-F1-quiet-url: an early quiet-URL return skipping the shared text predicate."""
    token = "//e.test/%3ASECRET"
    for sink in _SINKS:
        assert redact_url(token, keep_fragment=True, sink=sink) == token
        assert credential_finding(token, sink=sink) is None
    assert redact_urls_in_text(token, keep_fragment=True, escape_controls=False) == "[REDACTED]"
    assert mask_urls_for_display(token, keep_fragment=True) == "[REDACTED]"


def test_delimiter_scan_is_mutable_slotted_and_clones_independently() -> None:
    """Kills M-F2-stack: per-character stack copying or dict-backed scan state."""
    from safe_url.text_delimiters import _DelimiterScan

    scan = _DelimiterScan()
    assert not hasattr(scan, "__dict__")
    stack = scan.stack
    scan.advance("(")
    scan.advance("[")
    assert scan.stack is stack and len(stack) == 2
    clone = scan.clone()
    assert clone.stack is not stack and list(clone.stack) == list(stack)
    scan.advance("]")
    assert scan.stack is stack and len(stack) == 1
    assert len(clone.stack) == 2
    scan.advance("]")
    assert scan.ambiguous is True


def test_first_secret_pair_returns_first_secret_or_none() -> None:
    """Kills M-F1-firstonly: skipping the first secret candidate or returning quiet names."""
    assert first_secret_pair("page=2&token:SECRET", policy=_URL_FIELD, sink=NameSink.LOG) == PairCandidate(
        PairKind.SEPARATED, "token", "SECRET", Separator.COLON, 0
    )
    assert first_secret_pair("page=2", policy=_URL_FIELD, sink=NameSink.LOG) is None
    assert first_secret_pair("q=code", policy=_URL_FIELD, sink=NameSink.CALLER_VISIBLE) is None
