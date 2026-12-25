"""Identity, name normalization, and text state-machine hostile matrix (#2435, #2386)."""

from __future__ import annotations

import pytest

from safe_url import HostPolicy
from safe_url.redaction_outcome import (
    CredentialFinding,
    MaskedProjection,
    QuietProjection,
    RefusedProjection,
)
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER, NameSink, is_secret_name
from safe_url.secret_pairs import PairCandidate, PairKind
from safe_url.text_spans import Separator
from safe_url.url_admission import Accepted, FindingRefusal, LiteralRefusal, admit_checked_url
from safe_url.url_identity import (
    CandidateLocation,
    CanonicalReference,
    IdentityForm,
    UrlIdentity,
    WrittenReference,
)
from safe_url.url_redaction import (
    credential_finding,
    mask_urls_for_display,
    project_url,
    redact_url,
    redact_urls_in_text,
)

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_POLICY = HostPolicy.unrestricted()
_PUNCTUATION_NAMES = (
    "to;ken",
    "to/ken",
    "to?ken",
    "to\u00b7ken",
    "to\u2022ken",
    "to\u2014ken",
    "to\ud55cken",
    "to\uff05ken",
    "token\u00e9",
    "to\u00a0ken",
)


def _spellings(name: str) -> tuple[str, ...]:
    middle = max(1, len(name) // 2)
    top, tail = name[:middle], name[middle:]
    return (
        name,
        f"{name}%",
        f"%{name}",
        f"{top};{tail}",
        f"{top}/{tail}",
        f"{top}?{tail}",
        f"{top}\u00b7{tail}",
        f"{top}\u2022{tail}",
        f"{top}\u2014{tail}",
        f"{top}\ud55c{tail}",
        f"{top}\uff05{tail}",
        f"{name}\u00e9",
        f"{top}\u00a0{tail}",
    )


@pytest.mark.parametrize("name", sorted(SECRET_NAME_ROSTER))
def test_roster_spelling_position_sink_matrix_masks_or_refuses_everywhere(name: str) -> None:
    """Kills mutant: any punctuation/unicode/encoding spelling or position bypassing the name predicate."""
    for spelling in _spellings(name):
        for sink in _SINKS:
            assert is_secret_name(spelling, sink=sink) is True, (spelling, sink)
            for url in (
                f"https://e.test/p;{spelling}=SECRET",
                f"https://e.test/p?{spelling}=SECRET",
                f"https://e.test/p#{spelling}=SECRET",
            ):
                assert credential_finding(url, sink=sink) is not None, (url, sink)
                projection = project_url(url, keep_fragment=True, sink=sink)
                assert projection.is_quiet is False, (url, sink, projection)
                assert isinstance(projection, (MaskedProjection, RefusedProjection))
                outcome = admit_checked_url(url, policy=_POLICY, sink=sink)
                assert isinstance(outcome, FindingRefusal), (url, sink, outcome)
                text = f"see {spelling}=SECRET now"
                assert redact_urls_in_text(text) == "see [REDACTED] now", (text, sink)
                assert mask_urls_for_display(text) == "see [REDACTED] now", (text, sink)


@pytest.mark.parametrize("name", _PUNCTUATION_NAMES)
def test_punctuation_and_unicode_separator_spellings_are_secret_and_refused(name: str) -> None:
    """Kills mutant: splitting candidate names on punctuation before the shared opinion."""
    for sink in _SINKS:
        assert is_secret_name(name, sink=sink) is True
    raw = f"https://e.test/p?{name}=SECRET"
    assert project_url(raw, keep_fragment=True).is_quiet is False
    assert credential_finding(raw) is not None
    assert admit_checked_url(raw, policy=_POLICY).__class__.__name__ == "FindingRefusal"


def test_identity_forms_and_canonical_reference_are_typed() -> None:
    """Kills mutant: untyped identity/form records or a policy-bearing canonical form."""
    identity = UrlIdentity.of("HTTPS://Example.COM/a/../b?z=1&a=2#frag")
    assert isinstance(identity.written, WrittenReference)
    assert isinstance(identity.canonical, CanonicalReference)
    assert identity.canonical.scheme == "https"
    assert identity.canonical.path == "/b"
    assert identity.canonical.query == "z=1&a=2"
    assert identity.canonical.fragment == "frag"
    assert {form.value for form in IdentityForm} == {"written", "canonical"}
    candidate = PairCandidate(
        kind=PairKind.SEPARATED,
        name="token",
        value="SECRET",
        separator=Separator.COLON,
        offset=0,
    )
    assert candidate.kind is PairKind.SEPARATED and candidate.name == "token"
    assert CandidateLocation.QUERY.value == "query"


@pytest.mark.parametrize(
    ("text", "expected", "keep"),
    [
        ("token = SECRET", "[REDACTED]", False),
        ("token=S3C R3T9", "[REDACTED]", False),
        ("to\u00a0ken", "[REDACTED]", False),
        ("to\u00a0ken=SECRET", "[REDACTED]", False),
        ("token=SECRET\nnext", "[REDACTED]\nnext", False),
        ("@evil.com", "@evil.com", False),
        ("%23page%3D2", "%23page%3D2", False),
        ("#page=2", "#page=2", False),
        ("/p#page=2", "/p#page=2", False),
        ("/p#page=2", "/p#page=2", True),
        ("https://e.test/p#page=2", "https://e.test/p#page=2", False),
        ("user:secret @host", "[REDACTED]@host", False),
        ("https://user:hunter2 word@host/x", "https://[REDACTED]@host/x", False),
        ("?token= SECRET", "[REDACTED]", False),
    ],
)
def test_text_state_machine_rows_preserve_quiet_bytes_and_mask_pairs(
    text: str, expected: str, keep: bool
) -> None:
    """Kills mutant: NBSP gap split, record leak, fragment drop, or userinfo span loss.

    The bare ``@evil.com`` quiet row is owned here after the deleted mask oracle rows.
    """
    assert redact_urls_in_text(text, keep_fragment=keep) == expected.replace("\n", "\\n")
    assert mask_urls_for_display(text, keep_fragment=keep) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("prefix token= VALUE", "prefix [REDACTED]"),
        ("prefix token = VALUE", "prefix [REDACTED]"),
        ("prefix token=  VALUE", "prefix [REDACTED]"),
        ("prefix token=\tVALUE", "prefix [REDACTED]"),
        ("prefix token=\u00a0VALUE", "prefix [REDACTED]"),
        ("prefix token=\u00a0 VALUE", "prefix [REDACTED]"),
        ("prefix token\u00a0= VALUE", "prefix [REDACTED]"),
        ("prefix token =\u00a0VALUE", "prefix [REDACTED]"),
        ("prefix token =\u00a0VALUE next", "prefix [REDACTED] next"),
        ("prefix token =VALUE next", "prefix [REDACTED] next"),
        ("prefix token\u00a0 =\u00a0VALUE", "prefix [REDACTED]"),
        ("prefix token = \t VALUE", "prefix [REDACTED]"),
        ("prefix token= VALUE next", "prefix [REDACTED] next"),
        ("prefix token= a token= b", "prefix [REDACTED] [REDACTED]"),
        ("prefix token = a token = b", "prefix [REDACTED] [REDACTED]"),
        ("prefix token=, next", "prefix [REDACTED] next"),
        ("token= a token= b", "[REDACTED] [REDACTED]"),
        ("token = a token = b", "[REDACTED] [REDACTED]"),
        ('prefix token= "VALUE" next', "prefix [REDACTED] next"),
        ("prefix token = (VALUE) next", "prefix [REDACTED] next"),
        ("prefix token= https://e.test/x?token=SECRET next", "prefix [REDACTED] next"),
        ("prefix api_key= VALUE", "prefix [REDACTED]"),
        ("prefix api_key = VALUE", "prefix [REDACTED]"),
        ('prefix "token=" VALUE', "prefix [REDACTED]"),
        ('prefix "token=" VALUE next', "prefix [REDACTED] next"),
    ],
)
def test_secret_open_pairs_consume_and_mask_the_following_value_token(text: str, expected: str) -> None:
    """Kills M33 open-pair consumption, M34 CONSUMING_VALUE append, M35 split, M36 NBSP, M37 quote."""
    assert redact_urls_in_text(text, escape_controls=False) == expected
    assert mask_urls_for_display(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("prefix page= 2", "prefix page= 2"),
        ("prefix page = 2", "prefix page = 2"),
        ("prefix page\t=\t2", "prefix page\t=\t2"),
        ("prefix page =\u00a0 2", "prefix page =\u00a0 2"),
        ("prefix page=\u00a0VALUE", "prefix page=\u00a0VALUE"),
        ("prefix page= , next", "prefix page= , next"),
        ("prefix page= ; next", "prefix page= ; next"),
        ("prefix page= 2, next", "prefix page= 2, next"),
        ('prefix page= "2" next', 'prefix page= "2" next'),
        ("prefix page= https://e.test/x next", "prefix page= https://e.test/x next"),
        ("prefix page= https://e.test/x?token=SECRET next", "prefix page= [REDACTED] next"),
        ("prefix token= ", "prefix [REDACTED] "),
        ("prefix token=  ", "prefix [REDACTED]  "),
        ("token= ", "[REDACTED] "),
        ("prefix token=\nVALUE", "prefix [REDACTED]\nVALUE"),
        ("prefix token= \nnext", "prefix [REDACTED] \nnext"),
        ("token = SECRET", "[REDACTED]"),
        ("token=S3C R3T9", "[REDACTED]"),
    ],
)
def test_quiet_and_empty_pair_shapes_preserve_following_tokens_byte_identically(
    text: str, expected: str
) -> None:
    """Kills M38 record-break/quiet-pair guard and M39 trailing-gap guard mutants."""
    assert redact_urls_in_text(text, escape_controls=False) == expected
    assert mask_urls_for_display(text) == expected


@pytest.mark.parametrize(
    ("raw", "url_expected", "quiet", "finding_type", "refusal", "reason", "text_expected"),
    [
        (
            "https://e.test/img/a%20b.png",
            "https://e.test/img/a%20b.png",
            True,
            None,
            Accepted,
            None,
            "https://e.test/img/a%20b.png",
        ),
        (
            "https://e.test/a%20b.png?page=2",
            "https://e.test/a%20b.png?[REDACTED]",
            False,
            CredentialFinding,
            FindingRefusal,
            None,
            "[REDACTED]",
        ),
        (
            "img/a%20b.png",
            "<unparseable-url>",
            False,
            CredentialFinding,
            LiteralRefusal,
            "unsupported_scheme",
            "[REDACTED]",
        ),
        (
            "a%20b.png?page=2",
            "<unparseable-url>",
            False,
            CredentialFinding,
            LiteralRefusal,
            "unsupported_scheme",
            "[REDACTED]",
        ),
    ],
)
def test_decoded_space_absolute_and_relative_forms_have_four_exact_outcomes(
    raw: str,
    url_expected: str,
    quiet: bool,
    finding_type: type[object] | None,
    refusal: type[object],
    reason: str | None,
    text_expected: str,
) -> None:
    """Kills mutant: a decoded-space relative path or absolute query tail misread as quiet."""
    projection = project_url(raw, keep_fragment=True)
    assert projection.is_quiet is quiet
    assert projection.text == url_expected
    assert redact_url(raw, keep_fragment=True) == url_expected
    finding = credential_finding(raw)
    if finding_type is None:
        assert finding is None
    else:
        assert type(finding) is finding_type
    outcome = admit_checked_url(raw, policy=_POLICY)
    assert type(outcome) is refusal
    if reason is not None:
        assert isinstance(outcome, LiteralRefusal)
        assert outcome.reason == reason
    assert redact_urls_in_text(raw, keep_fragment=True) == text_expected
    assert mask_urls_for_display(raw, keep_fragment=True) == text_expected


def test_url_representation_constants_typed_enums_are_closed() -> None:
    """Kills mutant: stringly token kinds, assignments, or segment kinds."""
    from safe_url.text_redaction import TokenKind as reexported_token_kind
    from safe_url.text_spans import AssignmentKind, SegmentKind, TokenKind

    assert {kind.value for kind in SegmentKind} == {"gap", "whitespace_token", "content"}
    assert {kind.value for kind in TokenKind} == {"url_reference", "plain"}
    assert {kind.value for kind in AssignmentKind} == {"none", "open", "attached"}
    assert reexported_token_kind is TokenKind


def test_quiet_compatibility_names_normalize_to_quiet_ascii() -> None:
    """Kills mutant: skipping NFKC lets non-ASCII compatibility letters wildcard-match a roster name."""
    for raw in ("\uff50\uff41\uff47\uff45", "\u1d56\u1d43\u1d4d\u1d49"):
        assert is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is False, raw
        assert is_secret_name(raw, sink=NameSink.LOG) is False, raw


@pytest.mark.parametrize(
    "url",
    (
        "https://e.test/p?to#ken=SECRET",
        "https://e.test/p?to#ken",
        "https://e.test/p#to?ken=SECRET",
    ),
)
def test_joined_tail_candidate_across_delimiters_is_found(url: str) -> None:
    """Kills mutant: delimiter-crossing name candidates dropped from request parsing."""
    assert credential_finding(url) is not None
    assert project_url(url, keep_fragment=True).is_quiet is False


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://e.test/p?token=SECRET", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?to%3Bken=SECRET", "https://e.test/p?[REDACTED]"),
        ("https://e.test/p?q=hello", "https://e.test/p?q=hello"),
    ],
)
def test_project_url_outcome_union_types_and_quiet_fragment_contract(url: str, expected: str) -> None:
    """Kills mutant: stringly outcome decisions or quiet bytes rewritten by the direct door."""
    projection = project_url(url, keep_fragment=True)
    assert isinstance(projection, (QuietProjection, MaskedProjection, RefusedProjection))
    assert projection.text == expected
    assert redact_url(url, keep_fragment=True) == expected
