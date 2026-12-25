"""Failure-matrix rows for the typed redaction outcome doors (#2435, #2386)."""

from __future__ import annotations

import pytest

from safe_url._url_syntax import ParsedReference, RefusedReference, UnparseableReason, parse_reference
from safe_url.redaction_outcome import (
    CredentialFinding,
    MaskReason,
    UnparseableFinding,
    UrlPart,
    contains_redacted_marker,
)
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    credential_finding,
    mask_urls_for_display,
    project_url,
    redact_url,
    redact_urls_in_text,
)

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)


@pytest.mark.parametrize(
    "url",
    [
        "https://e.test/p?q=hello",
        "https://e.test:8443/@user",
        "https://e.test:8443/p?email=user@example.com",
        "https://[2606:4700:4700::1111]/@user",
        "//[::1]:8080/@user",
        "//[::1]/@user",
        "[::1]:8080/@user",
        "https://host;page=2",
        "https://e.test/a/../b?z=1&a=2",
        "https://e.test/%2Fpath",
    ],
)
def test_failure_matrix_quiet_urls_are_byte_identical(url: str) -> None:
    """Kills mutant: host:port or IPv6 authority colons read as userinfo."""
    for sink in _SINKS:
        projection = project_url(url, sink=sink)
        assert projection.is_quiet is True
        assert projection.text == url
        assert redact_url(url, sink=sink) == url
    assert redact_urls_in_text(url) == url
    assert mask_urls_for_display(url) == url
    assert credential_finding(url) is None


def test_failure_matrix_quiet_fragment_survives_when_kept() -> None:
    """Kills mutant: a quiet fragment dropped or rewritten under keep_fragment=True."""
    url = "https://e.test/p?page=2#section"
    assert redact_url(url) == "https://e.test/p?page=2"
    assert redact_url(url, keep_fragment=True) == url
    assert redact_urls_in_text(url, keep_fragment=True) == url
    assert mask_urls_for_display(url, keep_fragment=True) == url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://e.test:8443/@user?token=SECRET",
            "https://e.test:8443/@user?[REDACTED]",
        ),
        (
            "https://[::1]:8443/@user?token=SECRET",
            "https://[::1]:8443/@user?[REDACTED]",
        ),
    ],
)
def test_failure_matrix_boundary_host_port_with_userinfo_and_query_secret(url: str, expected: str) -> None:
    """Kills mutant: quiet host:port masks lost once a sibling query secret exists."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == expected
    assert redact_urls_in_text(url) == "[REDACTED]"


def test_failure_matrix_boundary_ipv6_fragment_secret_keeps_authority() -> None:
    """Kills mutant: IPv6 authority colons misread as userinfo with a kept fragment."""
    url = "https://[::1]/@user#token=SECRET"
    assert redact_url(url, keep_fragment=True) == "https://[::1]/@user#[REDACTED]"
    assert redact_url(url) == "https://[::1]/@user"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/u%3Av%40h/x", "https://e.test/[REDACTED]"),
        ("https://user&colon;SECVAL9&commat;host/x", "https://[REDACTED]/x"),
        ("https://e.test/p?u:a;b@evil=1", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?tok&#x65;n=SECRET", "<unparseable-url>"),
    ],
)
def test_failure_matrix_hostile_exact_redactions(url: str, expected: str) -> None:
    """Kills mutant: encoded entity or same-component userinfo escaping its component mask."""
    assert redact_url(url, keep_fragment=True) == expected
    assert redact_urls_in_text(url) == "[REDACTED]"
    assert mask_urls_for_display(url) == "[REDACTED]"


@pytest.mark.parametrize(
    ("url", "reason", "part"),
    [
        ("https://e.test/p?q=hello", MaskReason.QUIET, None),
        ("https://user:pass@e.test/p", MaskReason.USERINFO, UrlPart.AUTHORITY),
        ("https://host;token=SECRET/p", MaskReason.AUTHORITY_PAIR, UrlPart.AUTHORITY),
        ("https://e.test/p;token=SECRET", MaskReason.PATH_SECRET, UrlPart.PATH),
        ("https://e.test/p?token=SECRET", MaskReason.QUERY_SECRET, UrlPart.QUERY),
        ("https://e.test/p#token=SECRET", MaskReason.FRAGMENT_SECRET, UrlPart.FRAGMENT),
        ("https://host/u:CANARY7?@evil.example/x", MaskReason.CROSS_COMPONENT, UrlPart.PATH),
        ("https://e.test/p?tok&#x65;n=SECRET", MaskReason.AMBIGUOUS_ENCODING, None),
        ("https://[bad", MaskReason.MALFORMED, None),
        ("notaurl?token=SECRET", MaskReason.NOT_A_REFERENCE, None),
        ("https://e.test/p with space", MaskReason.CONTROL, None),
    ],
)
def test_each_mask_reason_is_reached_through_project_url(
    url: str, reason: MaskReason, part: UrlPart | None
) -> None:
    """Kills mutant: any reason arm unreachable or classified from rendered text."""
    projection = project_url(url, keep_fragment=True)
    assert projection.reason is reason
    if part is None:
        assert projection.finding is None
    else:
        assert isinstance(projection.finding, CredentialFinding)
        assert projection.finding.part is part


@pytest.mark.parametrize(
    ("value", "expected_part", "expected_shown"),
    [
        ("https://e.test/p?token=SECRET", UrlPart.QUERY, "token"),
        ("https://e.test/p?token", UrlPart.QUERY, "token"),
        ("https://e.test/p;api_key=SECRET", UrlPart.PATH, "[REDACTED]"),
        ("token=SECRET", UrlPart.QUERY, "token"),
        ("https://e.test/x?page=2", None, None),
        ("#/token=SECRET", UrlPart.FRAGMENT, "[REDACTED]"),
        ("/token=SECRET", UrlPart.PATH, "[REDACTED]"),
    ],
)
def test_credential_finding_uses_component_precedence(
    value: str, expected_part: UrlPart | None, expected_shown: str | None
) -> None:
    """Kills mutant: admission short-circuit or component precedence drifting from redaction."""
    finding = credential_finding(value)
    if expected_part is None:
        assert finding is None
    else:
        assert isinstance(finding, CredentialFinding)
        assert (finding.part, finding.shown()) == (expected_part, expected_shown)


def test_reference_kind_is_typed_for_control_and_bare_text() -> None:
    """Kills mutant: control/bare text kept as a parseable reference kind."""
    bare = parse_reference("not a url", allow_bare=False)
    assert isinstance(bare, RefusedReference)
    assert bare.reason is UnparseableReason.CONTROL_BEARING
    loose = parse_reference("not a url", allow_bare=True)
    assert isinstance(loose, RefusedReference)
    assert loose.reason is UnparseableReason.CONTROL_BEARING
    path = parse_reference("tw.jpg", allow_bare=True)
    assert isinstance(path, ParsedReference)


def test_unparseable_finding_and_marker_predicate_are_package_local() -> None:
    """Kills mutant: unparseable finding or marker predicate collapsing into bare strings."""
    finding = UnparseableFinding(UnparseableReason.MALFORMED)
    assert finding.reason is UnparseableReason.MALFORMED
    assert contains_redacted_marker("x[REDACTED]y") is True
    assert contains_redacted_marker("quiet") is False


def test_text_doors_recover_trailing_punctuation_and_expose_escape_controls() -> None:
    """Kills M10 token recovery: a trailing quote/bracket leaves a quiet URL quiet."""
    assert redact_urls_in_text("https://host:80)") == "https://host:80)"
    assert mask_urls_for_display("https://host:80)") == "https://host:80)"
    assert redact_urls_in_text("a\ntoken=SECRET", escape_controls=False) == "a\n[REDACTED]"
    assert redact_urls_in_text("?token=") == "[REDACTED]"
    assert redact_urls_in_text("next=token= SECRET") == "[REDACTED]"
    assert redact_urls_in_text("token=SECRET&page= NEXT") == "[REDACTED]"
    assert redact_urls_in_text(": :a @@") == "[REDACTED]@"
    assert redact_urls_in_text("//user:secret @host/x") == "//[REDACTED]@host/x"
    assert redact_urls_in_text("x user:secret @host") == "x [REDACTED]@host"
    assert redact_urls_in_text("see https://user:hunter2 word@host/x now") == (
        "see https://[REDACTED]@host/x now"
    )
    assert redact_url("https://host%20name/path?token=SECRET") == "https://[REDACTED]/path?[REDACTED]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("'p'.'://x':", "'p'.'://x':"),
        ("'p'.'https:///x':", "'p'.'[REDACTED]':"),
        ("'p'.'https://e.test/p?q=hello':", "'p'.'https://e.test/p?q=hello':"),
        ("'p'.'https://user:pw@host/x':", "'p'.'https://[REDACTED]@host/x':"),
        ("'p'.'https://e.test/p?token=SECRET':", "'p'.'https://e.test/p?[REDACTED]':"),
    ],
)
def test_quoted_dotted_field_path_embedded_urls_mask_only_the_url(text: str, expected: str) -> None:
    """Kills mutants: malformed scheme handling and unparseable embedded URL fallback."""
    assert mask_urls_for_display(text) == expected
    assert redact_urls_in_text(text, escape_controls=False) == expected
