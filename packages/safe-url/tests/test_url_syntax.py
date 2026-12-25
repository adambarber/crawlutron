"""Typed URL syntax parser and redaction outcome tests (#2455)."""

from __future__ import annotations

import pytest

from safe_url._url_syntax import (
    ParsedReference,
    ReferenceKind,
    RefusedReference,
    UnparseableReason,
    decode_states,
    parse_authority,
    parse_reference,
    run_hostport_trouble,
    strip_userinfo,
    written_userinfo,
)
from safe_url.redaction_outcome import (
    CredentialFinding,
    MaskedProjection,
    MaskReason,
    QuietProjection,
    RefusedProjection,
    UrlPart,
)
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import credential_finding, mask_urls_for_display, redact_url, redact_urls_in_text


@pytest.mark.parametrize(
    ("raw", "kind"),
    [
        ("https://example.com/a?b=1#c", ReferenceKind.ABSOLUTE),
        ("HTTPS://Example.COM/a", ReferenceKind.ABSOLUTE),
        ("//cdn.example/a", ReferenceKind.NETWORK_PATH),
        ("[::1]:8080/@user", ReferenceKind.AUTHORITY_FORM),
        ("/p", ReferenceKind.RELATIVE),
        ("./p", ReferenceKind.RELATIVE),
        ("../p", ReferenceKind.RELATIVE),
        ("?q=1", ReferenceKind.RELATIVE),
        ("#frag", ReferenceKind.RELATIVE),
    ],
)
def test_parse_reference_decision_table_is_exact(raw: str, kind: ReferenceKind) -> None:
    """Kills mutant: scheme/slash/relative decision arms altered or URL-looking text accepted."""
    parsed = parse_reference(raw, allow_bare=False)
    assert isinstance(parsed, ParsedReference)
    assert parsed.kind is kind


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("notaurl?token=SECRET", UnparseableReason.NOT_A_REFERENCE),
        ("tw.jpg", UnparseableReason.NOT_A_REFERENCE),
        ("", UnparseableReason.NOT_A_REFERENCE),
        ("https:///x", UnparseableReason.MALFORMED),
        ("https:////x", UnparseableReason.MALFORMED),
        ("//", UnparseableReason.MALFORMED),
        ("///", UnparseableReason.MALFORMED),
        ("https://[bad", UnparseableReason.MALFORMED),
        ("https://host:abc/x", UnparseableReason.MALFORMED),
        ("[::1", UnparseableReason.MALFORMED),
        ("not a url", UnparseableReason.CONTROL_BEARING),
        ("https://e.test/p\x01", UnparseableReason.CONTROL_BEARING),
    ],
)
def test_parse_reference_refusals_carry_the_typed_reason(raw: str, reason: UnparseableReason) -> None:
    """Kills mutant: NOT_URL conflation or malformed/control/bare refusals mapped quiet."""
    refused = parse_reference(raw, allow_bare=False)
    assert isinstance(refused, RefusedReference)
    assert refused.reason is reason
    assert refused.raw == raw


_CONTROL_ROSTER = (
    " ",
    "\t",
    "\n",
    "\r",
    "\x01",
    "\x7f",
    "\x81",
    "\u0085",
    "\u00a0",
    "\u2003",
    "\u3000",
    "\u2028",
)


@pytest.mark.parametrize("bad", _CONTROL_ROSTER)
def test_parse_reference_refuses_every_control_char_in_every_position(bad: str) -> None:
    """Kills mutant: one _has_control arm narrower than the whitespace/C0/DEL/C1 roster."""
    rows = (
        f"https://{bad}example.test/",
        f"https://example.test/{bad}x",
        f"https://example.test/p?q=1{bad}x",
        f"https://example.test/p#x{bad}",
        f"https://u{bad}:p@host.test/x",
    )
    for raw in rows:
        refused = parse_reference(raw, allow_bare=False)
        assert isinstance(refused, RefusedReference), (raw, bad)
        assert refused.reason is UnparseableReason.CONTROL_BEARING, (raw, bad)


def test_non_ascii_scheme_character_is_not_a_scheme() -> None:
    """Kills mutant: non-ASCII scheme chars accepted by the scheme scanner."""
    parsed = parse_reference("https\u00e9://host/x", allow_bare=True)
    assert isinstance(parsed, ParsedReference)
    assert parsed.kind is ReferenceKind.RELATIVE
    refused = parse_reference("https\u00e9://host/x", allow_bare=False)
    assert isinstance(refused, RefusedReference)
    assert refused.reason is UnparseableReason.NOT_A_REFERENCE


def test_nonconvergent_hostport_encoding_is_trouble() -> None:
    """Kills mutant: an unconverged hostport decode state accepted as quiet."""
    deep = "%3Ftoken%3DSECRET"
    for _ in range(19):
        deep = deep.replace("%", "%25")
    assert decode_states(f"host;next={deep}")[1] is False
    assert run_hostport_trouble(f"host;next={deep}") is True


def test_parse_reference_preserves_written_scheme_case_and_slices() -> None:
    """Kills mutant: scheme lowercased or component slices re-encoded on parse."""
    parsed = parse_reference("HTTPS://Doc.Example/a/../b?z=1&a=2#frag", allow_bare=False)
    assert isinstance(parsed, ParsedReference)
    assert parsed.prefix == "HTTPS://"
    assert parsed.scheme_written == "HTTPS"
    assert parsed.authority is not None
    assert parsed.authority.raw == "Doc.Example"
    assert parsed.path == "/a/../b"
    assert parsed.query == "z=1&a=2"
    assert parsed.fragment == "frag"


def test_parse_reference_allow_bare_parses_path_and_fragment() -> None:
    """Kills mutant: metadata bare values refused instead of parsed as relative paths."""
    parsed = parse_reference("tw.jpg", allow_bare=True)
    assert isinstance(parsed, ParsedReference)
    assert parsed.kind is ReferenceKind.RELATIVE
    assert parsed.path == "tw.jpg"
    section = parse_reference("#section", allow_bare=True)
    assert isinstance(section, ParsedReference)
    assert section.fragment == "section"


@pytest.mark.parametrize(
    ("raw", "userinfo", "host", "port"),
    [
        ("user:pass@host:8443", "user:pass", "host", "8443"),
        ("@host", "", "host", None),
        ("[::1]:8080", None, "::1", "8080"),
        ("[::1]", None, "::1", None),
        ("host;page=2", None, "host;page=2", None),
        ("user:a@b@host:80", "user:a@b", "host", "80"),
    ],
)
def test_parse_authority_valid_shapes(raw: str, userinfo: str | None, host: str, port: str | None) -> None:
    """Kills mutant: last-at split, empty userinfo, bracketed close or numeric port parsing off."""
    authority = parse_authority(raw)
    assert authority.userinfo == userinfo
    assert authority.hostport is not None
    assert authority.hostport.host == host
    assert authority.hostport.port == port


@pytest.mark.parametrize(
    "raw",
    ["[::1", "[::1]abc", "[]", "host:abc", "host:", "::1", "host:1:2", "[::1]:x", ""],
)
def test_parse_authority_malformed_fails_closed(raw: str) -> None:
    """Kills mutant: malformed brackets, second colon or non-numeric port accepted as host."""
    assert parse_authority(raw).hostport is None


def test_run_hostport_trouble_scans_only_pair_shape() -> None:
    """Kills mutant: plain DNS labels or quiet matrix params treated as authority trouble."""
    assert run_hostport_trouble("host;page=2") is False
    assert run_hostport_trouble("token.example.com") is False
    assert run_hostport_trouble("host;token=SECRET") is True
    assert run_hostport_trouble("host;code=9") is True
    assert run_hostport_trouble("host;code=9", sink=NameSink.CALLER_VISIBLE) is False
    assert run_hostport_trouble("ho\x01st") is True


@pytest.mark.parametrize(
    "hostport",
    ("token:bad", "token:123:456", "token=1", "token;1", "token%3A1"),
)
def test_authority_non_structural_hostport_triggers_pair_scan_exact(hostport: str) -> None:
    """Non-structural hostports (bad/multi colon, =, ;, percent) trigger pair scan."""
    assert run_hostport_trouble(hostport) is True


@pytest.mark.parametrize(
    "hostport",
    ("token:123", "password:443", "token.example:8080", "[::1]:8080", "host;page=2"),
)
def test_authority_structural_hostport_residuals_are_quiet(hostport: str) -> None:
    """Valid HostPort host:numeric_port colon is structural and quiet residual."""
    assert run_hostport_trouble(hostport) is False
    assert run_hostport_trouble(hostport, sink=NameSink.CALLER_VISIBLE) is False


@pytest.mark.parametrize(
    "url",
    (
        "https://token:123/x",
        "https://password:443/x",
        "https://token.example:8080/p",
    ),
)
def test_authority_structural_hostport_urls_are_quiet_residual(url: str) -> None:
    """Structural host:numeric_port URLs stay byte-identical quiet residuals."""
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(url, keep_fragment=True, sink=sink) == url
    assert credential_finding(url) is None
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(url) == url


@pytest.mark.parametrize(
    ("url", "expected"),
    (
        ("https://token=1/x", "https://[REDACTED]/x"),
        ("https://token;1/x", "https://[REDACTED]/x"),
        ("https://token%3A1/x", "https://[REDACTED]/x"),
        ("https://token:bad/x", "<unparseable-url>"),
        ("https://token:123:456/x", "<unparseable-url>"),
    ),
)
def test_authority_trigger_red_rows_mask_url_and_text_doors(url: str, expected: str) -> None:
    """Authority trigger rows mask fail-closed through URL and text doors."""
    assert redact_url(url, keep_fragment=True) == expected
    assert credential_finding(url) is not None
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door(url) == "[REDACTED]"


def test_decode_states_bounded_and_convergent() -> None:
    """Kills mutant: unbounded decode or a budget too small for depth 15."""
    quiet = "%3Fpage%3D2"
    for _ in range(14):
        quiet = quiet.replace("%", "%25")
    states, converged = decode_states(f"https://e.test/p?next={quiet}")
    assert converged is True
    assert states[-1] == "https://e.test/p?next=?page=2"
    deep = "%3Ftoken%3DSECRET"
    for _ in range(19):
        deep = deep.replace("%", "%25")
    states, converged = decode_states(f"https://e.test/p?next={deep}")
    assert converged is False
    assert len(states) == 17


@pytest.mark.parametrize(
    ("part", "label"),
    [
        (UrlPart.AUTHORITY, "authority"),
        (UrlPart.PATH, "path"),
        (UrlPart.QUERY, "query parameter"),
        (UrlPart.FRAGMENT, "fragment"),
    ],
)
def test_url_part_labels_are_one_table(part: UrlPart, label: str) -> None:
    """Kills mutant: path mislabeled as fragment in a refusal message."""
    assert part.label == label


def test_credential_finding_shown_returns_clean_name_or_marker() -> None:
    """Kills mutant: shown() always masking a clean name or echoing an ambiguous name."""
    assert CredentialFinding(UrlPart.QUERY, "token").shown() == "token"
    assert CredentialFinding(UrlPart.QUERY, None).shown() == "[REDACTED]"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://user:pass@host/x", "user:pass"),
        ("https://user:sec ret @host/x", "user:sec ret "),
        ("//user:pass@host/x", "user:pass"),
        ("https://user:pass@host:bad/x", "user:pass"),
        ("https://@host/x", ""),
        ("https://host/x", None),
        ("https://host:bad", None),
        ("https://u%3Ap%40host/x", None),
        ("[::1]:80/@user", None),
        ("/user:pass@host", None),
        ("https:///x", None),
    ],
)
def test_written_userinfo_lexes_the_authority_even_with_controls(raw: str, expected: str | None) -> None:
    """Kills mutant: raw userinfo check skipped once the control refusal fires first."""
    assert written_userinfo(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://user:secret@host:bad/x?q=1#f", "http://host:bad/x?q=1#f"),
        ("https://user:secret@host/path?q=1#f", "https://host/path?q=1#f"),
        ("https://user:secret @host", "https://host"),
        ("https://user:secret@host", "https://host"),
        ("https://host/path", "https://host/path"),
        ("[::1]:80/x", "[::1]:80/x"),
        ("https://host:bad", "https://host:bad"),
        ("/p?q=1", "/p?q=1"),
        ("user:secret@host:abc", "host:abc"),
        ("notaurl", "notaurl"),
    ],
)
def test_strip_userinfo_handles_parsed_and_refused_references(raw: str, expected: str) -> None:
    """Kills mutant: strip_userinfo returning refused/control/malformed raw userinfo."""
    assert strip_userinfo(raw) == expected


@pytest.mark.parametrize(
    ("outcome", "quiet", "unparseable", "masked"),
    [
        (QuietProjection("x"), True, False, False),
        (MaskedProjection("x", MaskReason.QUERY_SECRET), False, False, True),
        (RefusedProjection("x", MaskReason.CROSS_COMPONENT), False, True, True),
        (RefusedProjection("x", MaskReason.AMBIGUOUS_ENCODING), False, True, True),
        (RefusedProjection("x", MaskReason.MALFORMED), False, True, True),
        (RefusedProjection("x", MaskReason.NOT_A_REFERENCE), False, True, True),
        (RefusedProjection("x", MaskReason.CONTROL), False, True, True),
    ],
)
def test_url_projection_typed_properties(outcome, quiet: bool, unparseable: bool, masked: bool) -> None:
    """Kills mutant: unparseable/masked predicates reconstructed from rendered text."""
    assert outcome.is_quiet is quiet
    assert outcome.is_unparseable is unparseable
    assert outcome.masked is masked


def test_quiet_fragment_text_tokens_keep_every_byte() -> None:
    """Kills mutant: a text door dropping a quiet fragment token's bytes."""
    for door in (redact_urls_in_text, mask_urls_for_display):
        assert door("https://e.test/p#page=2") == "https://e.test/p#page=2"
        assert door("https://e.test/p#page=2", keep_fragment=True) == "https://e.test/p#page=2"
    assert redact_url("https://e.test/p#page=2", keep_fragment=True) == "https://e.test/p#page=2"
