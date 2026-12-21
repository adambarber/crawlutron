"""Fail-closed admission parity: written + normalized checks through one shared door."""

from __future__ import annotations

import pytest

from crawlutron.models.webhook_target import WebhookTarget
from safe_url import HostPolicy, NormalizedUrl
from safe_url._url_syntax import UnparseableReason
from safe_url.redaction_outcome import CredentialFinding, UnparseableFinding
from safe_url.secret_name_opinion import NameSink
from safe_url.url_admission import (
    Accepted,
    FindingRefusal,
    LiteralRefusal,
    admission_refusal_message,
    admit_checked_url,
)
from safe_url.url_redaction import credential_finding, project_url, redact_url, redact_urls_in_text

_POLICY = HostPolicy.unrestricted()
_DETAIL = "webhook auth is policy credentials, never URL params"
_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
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


def _position_shapes(bad: str) -> tuple[str, ...]:
    return (
        f"https://{bad}receiver.example/hook",
        f"https://receiver.example{bad}/hook",
        f"https://rece{bad}iver.example/hook",
        f"https://receiver.example/{bad}hook",
        f"https://receiver.example/hook{bad}",
        f"https://receiver.example/ho{bad}ok",
        f"https://receiver.example/hook?{bad}q=hello",
        f"https://receiver.example/hook?q=hello{bad}",
        f"https://receiver.example/hook?q=he{bad}llo",
        f"https://receiver.example/hook#{bad}frag",
        f"https://receiver.example/hook#frag{bad}",
        f"https://receiver.example/hook#fr{bad}ag",
    )


def _base_refusal_literal(raw: str) -> str | None:
    try:
        NormalizedUrl(raw, policy=_POLICY)
    except ValueError as error:
        return str(error)
    return None


@pytest.mark.parametrize("bad", _CONTROL_ROSTER)
def test_every_control_char_in_every_position_is_refused_by_both_sinks(bad: str) -> None:
    """Kills M1 fail-open + M2 written check: base literals first, descriptive only newly refused."""
    for raw in _position_shapes(bad):
        literal = _base_refusal_literal(raw)
        for sink in _SINKS:
            outcome = admit_checked_url(raw, policy=_POLICY, sink=sink)
            if literal is not None:
                assert isinstance(outcome, LiteralRefusal), (bad, raw, sink, outcome)
                assert outcome.reason == literal, (raw, sink, outcome.reason)
            else:
                assert isinstance(outcome, FindingRefusal), (bad, raw, sink, outcome)
                finding = outcome.finding
                assert isinstance(finding, UnparseableFinding), (raw, sink, finding)
                assert finding.reason is UnparseableReason.CONTROL_BEARING
            direct = credential_finding(raw, sink=sink)
            assert isinstance(direct, UnparseableFinding)
            assert direct.reason is UnparseableReason.CONTROL_BEARING
            assert redact_url(raw, keep_fragment=True, sink=sink) == "<unparseable-url>"


def _assert_masked_and_refused(raw: str, expected: str) -> None:
    for sink in _SINKS:
        assert redact_url(raw, keep_fragment=True, sink=sink) == expected, (raw, sink)
    outcome = admit_checked_url(raw, policy=_POLICY)
    assert isinstance(outcome, FindingRefusal), raw
    finding = outcome.finding
    assert isinstance(finding, (CredentialFinding, UnparseableFinding))


def _webhook_refusal(raw: str, policy: HostPolicy = _POLICY) -> str:
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(raw, host_policy=policy)
    return str(caught.value)


@pytest.mark.parametrize("bad", _CONTROL_ROSTER)
def test_webhook_control_message_is_exact_for_every_position(bad: str) -> None:
    """Kills M4 formatter drift + M5 webhook bypass: exact base literal or shared message."""
    expected = "webhook URL carries whitespace or control characters and is refused; " + _DETAIL
    for raw in _position_shapes(bad):
        message = _webhook_refusal(raw)
        literal = _base_refusal_literal(raw)
        wanted = literal if literal is not None else expected
        assert message == wanted, (raw, message)
        assert raw not in message


@pytest.mark.parametrize(
    ("raw", "reason", "literal"),
    [
        ("notaurl", UnparseableReason.NOT_A_REFERENCE, "unsupported_scheme"),
        ("notaurl?q=hello", UnparseableReason.NOT_A_REFERENCE, "unsupported_scheme"),
        ("https://[bad", UnparseableReason.MALFORMED, "invalid_url"),
        ("https:///x", UnparseableReason.MALFORMED, "invalid_url"),
        ("https://host:abc/path", UnparseableReason.MALFORMED, "invalid_port"),
    ],
)
def test_not_a_reference_and_malformed_are_typed_and_never_quiet(
    raw: str, reason: UnparseableReason, literal: str
) -> None:
    """Kills M8 and M9: typed finding while base-refused inputs keep their base literals."""
    for sink in _SINKS:
        outcome = admit_checked_url(raw, policy=_POLICY, sink=sink)
        assert isinstance(outcome, LiteralRefusal), (raw, sink, outcome)
        assert outcome.reason == literal, (raw, sink, outcome.reason)
        finding = credential_finding(raw, sink=sink)
        assert isinstance(finding, UnparseableFinding)
        assert finding.reason is reason
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(raw, host_policy=_POLICY)
    assert str(caught.value) == literal, (raw, caught.value)


def test_webhook_base_userinfo_literals_and_empty_userinfo_are_exact() -> None:
    """Empty userinfo is base-quiet; non-empty userinfo keeps the base literal."""
    rows = (
        ("https://user:pass@receiver.example/hook", "userinfo_refused"),
        ("https://user:secret @receiver.example/hook", "invalid_url"),
        ("https://user:sec ret@receiver.example/hook", "invalid_url"),
        ("https://u:p@receiver.example:bad/hook", "userinfo_refused"),
    )
    for raw, literal in rows:
        assert _webhook_refusal(raw) == literal, raw
        assert credential_finding(raw) is not None
    empty = "https://@receiver.example/hook"
    assert credential_finding(empty) is None
    assert redact_url(empty, keep_fragment=True) == empty
    outcome = admit_checked_url(empty, policy=_POLICY)
    assert isinstance(outcome, Accepted)
    assert outcome.url.raw == "https://receiver.example/hook"
    assert WebhookTarget.admit(empty, host_policy=_POLICY).delivery_url() == "https://receiver.example/hook"


def test_equivalence_invariant_written_and_canonical_agree_across_doors() -> None:
    """Equivalence: project quiet == both credential_finding calls quiet == admit iff finding."""
    rows = (
        "https://receiver.example/hook?q=hello",
        "https://receiver.example/hook?to;ken=SECRET",
        "https://receiver.example/hook?to?ken=SECRET",
        "https://receiver.example/hook?to%C2%B7ken=SECRET",
        "https://receiver.example/hook?token%C3%A9=SECRET",
        "https://receiver.example/hook?to%C2%A0ken=SECRET",
        "https://receiver.example/hook?token=SECRET",
    )
    for raw in rows:
        projection = project_url(raw, keep_fragment=True)
        written = credential_finding(raw)
        normalized = credential_finding(NormalizedUrl(raw, policy=_POLICY).raw)
        assert (projection.is_quiet, written is None, normalized is None) in {
            (True, True, True),
            (False, False, False),
        }, (raw, projection, written, normalized)
        outcome = admit_checked_url(raw, policy=_POLICY)
        assert isinstance(outcome, FindingRefusal) is (written is not None), raw


def test_written_quiet_semicolon_pair_masks_and_refuses_on_both_forms() -> None:
    """Kills the removed admission-only normalized re-check: one finding sees both forms."""
    raw = "https://receiver.example/hook?to;ken=SECRET"
    finding = credential_finding(raw)
    assert isinstance(finding, CredentialFinding)
    assert finding.part.value == "query"
    outcome = admit_checked_url(raw, policy=_POLICY)
    assert isinstance(outcome, FindingRefusal)
    assert admission_refusal_message("watch URL", outcome.finding) == (
        "watch URL query parameter '[REDACTED]' carries credential-shaped vocabulary and is refused"
    )
    assert _webhook_refusal(raw) == (
        "webhook URL query parameter '[REDACTED]' carries credential-shaped vocabulary"
        f" and is refused; {_DETAIL}"
    )


@pytest.mark.parametrize(
    "raw",
    [
        "https://receiver.example/hook?page=2",
        "https://receiver.example/hook?q=hello%26world",
        "https://receiver.example/hook?q=100%25",
        "https://receiver.example:8443/hook?q=hello",
        "https://[2606:4700:4700::1111]:8443/hook?q=hello",
    ],
)
def test_quiet_non_whitespace_urls_are_accepted_byte_identically(raw: str) -> None:
    """Quiet row: non-whitespace quiet values pass both checks with exact bytes."""
    for sink in _SINKS:
        outcome = admit_checked_url(raw, policy=_POLICY, sink=sink)
        assert isinstance(outcome, Accepted), (raw, sink, outcome)
        assert outcome.url.raw == raw
    assert WebhookTarget.admit(raw, host_policy=_POLICY).delivery_url() == raw


@pytest.mark.parametrize("raw", ["/p?q=hello", "?q=hello", "https://host:8443/@user", "https://[::1]/@user"])
def test_quiet_redaction_rows_stay_byte_identical_in_both_sinks(raw: str) -> None:
    """Quiet controls: relative/IPv6/host:port/query forms stay byte-identical."""
    for sink in _SINKS:
        assert redact_url(raw, sink=sink) == raw, (raw, sink)
    assert redact_urls_in_text(raw) == raw


def test_literal_refusal_retains_normalized_url_reason() -> None:
    """Literal refusal retains the NormalizedUrl literal for the calling door."""
    policy = HostPolicy.from_strings("receiver.example", "blocked.example")
    outcome = admit_checked_url("https://blocked.example/hook", policy=policy)
    assert isinstance(outcome, LiteralRefusal)
    assert outcome.reason == "host_denied"
    assert _webhook_refusal("https://blocked.example/hook", policy) == "host_denied"
    scheme = admit_checked_url("ftp://receiver.example/hook", policy=_POLICY)
    assert isinstance(scheme, LiteralRefusal)
    assert scheme.reason == "unsupported_scheme"


def test_normalized_url_space_contract_is_unchanged_while_admission_is_fail_closed() -> None:
    """Explicit behavior decision: NormalizedUrl keeps its space contract, admission refuses."""
    assert NormalizedUrl("https://e.test/p?a=b c", policy=_POLICY).raw == "https://e.test/p?a=b+c"
    assert NormalizedUrl("https://e.test/p#frag ment", policy=_POLICY).raw == "https://e.test/p"
    assert NormalizedUrl("https://e.test/a b", policy=_POLICY).raw == "https://e.test/a b"
    for raw in ("https://e.test/p?a=b c", "https://e.test/p#frag ment", "https://e.test/a b"):
        outcome = admit_checked_url(raw, policy=_POLICY)
        assert isinstance(outcome, FindingRefusal), raw
        finding = outcome.finding
        assert isinstance(finding, UnparseableFinding)
        assert finding.reason is UnparseableReason.CONTROL_BEARING


async def test_watch_core_maps_typed_finding_and_literal_refusals_exactly(watch_store) -> None:
    """Kills M6 watch bypass: register_watch_core emits exact ValidationRefusal fields."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron.models.caller_identity import CallerIdentity
    from crawlutron.models.watch_create_request import WatchCreateRequest
    from crawlutron.service.errors import ValidationRefusal
    from crawlutron.service.watch_cores import register_watch_core

    rows = (
        (
            "https://watcher.example.com/feed?q=a b",
            "watch URL carries whitespace or control characters and is refused",
        ),
        (
            "https://watcher.example.com/feed?to;ken=SECRET",
            "watch URL query parameter '[REDACTED]' carries credential-shaped vocabulary and is refused",
        ),
        ("notaurl", "unsupported_scheme"),
        ("https://[bad", "invalid_url"),
        ("ftp://watcher.example.com/feed", "unsupported_scheme"),
    )
    for url, expected in rows:
        with pytest.raises(ValidationRefusal) as refused:
            await register_watch_core(
                WatchCreateRequest(url=url, interval_seconds=900),
                watch_store,
                CrawlerSettings.from_mapping({}),
                CallerIdentity(),
                interval_floor=60,
            )
        assert refused.value.code == "validation_error", url
        assert refused.value.message == "Request validation failed", url
        assert refused.value.details == {"errors": [{"msg": expected}]}, url
    assert await watch_store.alist_watches() == []


@pytest.mark.parametrize("name", ["tok\u200ben", "tok\u00aden", "tok\u2060en", "tok\u0301en"])
@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("https://host;{name}=SECRET/p", "https://[REDACTED]/p"),
        ("https://e.test/p;{name}=SECRET", "https://e.test/[REDACTED]"),
        ("https://e.test/p?{name}=SECRET", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p#{name}=SECRET", "https://e.test/p#[REDACTED]"),
    ],
    ids=["authority", "path", "query", "fragment"],
)
def test_unicode_padded_secret_names_mask_and_refuse_across_positions(
    name: str, template: str, expected: str
) -> None:
    """Kills M17: padded names match the roster through both sinks and admission."""
    _assert_masked_and_refused(template.format(name=name), expected)


_ENCODED_NAMES = ("%74oken", "to%3Bken", "token%41", "%2574oken", "tok&#x65;n")


@pytest.mark.parametrize("name", _ENCODED_NAMES)
@pytest.mark.parametrize(
    ("template", "position"),
    [
        ("https://host;{name}=SECRET/p", "authority"),
        ("https://e.test/p;{name}=SECRET", "path"),
        ("https://e.test/p?{name}=SECRET", "query"),
        ("https://e.test/p#{name}=SECRET", "fragment"),
    ],
)
def test_encoded_and_entity_secret_names_mask_and_refuse_across_positions(
    name: str, template: str, position: str
) -> None:
    """Kills M17/encoding rows: percent/entity names mask across every position and sink."""
    raw = template.format(name=name)
    expected = {
        "authority": "https://[REDACTED]/p",
        "path": "https://e.test/[REDACTED]",
        "query": "https://e.test/p?[REDACTED]",
        "fragment": "https://e.test/p#[REDACTED]",
    }[position]
    if "&#x" in name and position != "fragment":
        expected = "<unparseable-url>"
    _assert_masked_and_refused(raw, expected)
