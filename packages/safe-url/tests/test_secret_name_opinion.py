"""One secret-name opinion: exact segments for callers, substrings for logs (#1951)."""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import SecretStr

from crawlutron.models.credential import Credential
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER, NameSink, is_secret_name, name_segments
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._malformed_matrix import (
    MALFORMED_FORMS,
    QUIET_NAMES,
    REPEATED_KINDS,
    ROSTER_NAMES,
    RepeatedKind,
    repeated_name,
)
from tests._probe_counters import ProbedText, assert_linear_work

_CALLER_VISIBLE_NAMES = (
    "pin",
    "cvv",
    "cvc",
    "ssn",
    "card_number",
    "key",
    "token",
    "password",
    "api_key",
    "private_key",
    "access_token",
)


def test_an_empty_name_is_not_secret_in_either_sink() -> None:
    """Empty segmentation is quiet for caller-visible data and log text."""
    assert is_secret_name("", sink=NameSink.CALLER_VISIBLE) is False
    assert is_secret_name("", sink=NameSink.LOG) is False


def test_the_name_is_split_on_case_and_separators() -> None:
    """Segmentation is one door: camelCase, snake_case and kebab-case all split."""
    assert name_segments("accessToken") == ("access", "token")
    assert name_segments("API-Key") == ("api", "key")
    assert name_segments("apikey") == ("apikey",)


@pytest.mark.parametrize("name", _CALLER_VISIBLE_NAMES)
def test_a_known_secret_name_is_secret_in_both_sinks(name: str) -> None:
    """Every name the caller-visible door masks is also masked in a log line."""
    assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name(name, sink=NameSink.LOG) is True


@pytest.mark.parametrize("name", ["zipcode", "design", "monkey", "author", "codec"])
def test_a_name_that_merely_contains_a_vocabulary_word_is_caller_visible_data(name: str) -> None:
    """Quiet row: substring matching is a log-text convenience, never a data verdict."""
    assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE) is False


def test_a_substring_vocabulary_word_still_masks_inside_a_log_name() -> None:
    """A log line masks anything carrying a vocabulary word, compound names included."""
    assert is_secret_name("zipcode", sink=NameSink.LOG) is True
    assert is_secret_name("deploy.token", sink=NameSink.LOG) is True


def test_a_fullwidth_secret_name_still_masks() -> None:
    """A non-ASCII letter matches any letter there, so fullwidth spelling is no bypass."""
    fullwidth = "\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44"
    assert is_secret_name(fullwidth, sink=NameSink.CALLER_VISIBLE) is True


def test_a_homoglyph_secret_name_is_secret() -> None:
    """A lookalike codepoint has no fold at all, so it compares as an unknown letter."""
    assert is_secret_name("p\u0430ssword", sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name("p\u0430ssword", sink=NameSink.LOG) is True


def test_a_homoglyph_of_a_short_roster_row_masks_by_design() -> None:
    """A 3-letter credential name's lookalike masks too: over-masking is fail-closed.

    A length floor would let ``pín`` through as caller-visible data while the pin it
    is spelled like stays secret, which is the fail-open direction.
    """
    assert is_secret_name("p\u00edn", sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name("p\u00edn", sink=NameSink.LOG) is True


@pytest.mark.parametrize("name", ["nombre", "\u540d\u524d", "n\u00famero", "zipcode"])
def test_a_non_ascii_name_outside_the_roster_stays_caller_visible(name: str) -> None:
    """Quiet row: unknown-letter matching must not withhold every non-ASCII name."""
    assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE) is False


def test_the_roster_covers_every_credential_field_the_door_judges() -> None:
    """The roster and Credential's rotated-secret names are one opinion (#659, #1951)."""
    for name, field in Credential.model_fields.items():
        candidates = (field.annotation, *get_args(field.annotation))
        if not any(isinstance(a, type) and issubclass(a, SecretStr) for a in candidates):
            continue
        assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE), f"{name!r} missing from the roster"


def test_a_roster_entry_is_a_shape_a_name_segment_can_match() -> None:
    """Every entry is lowercased and underscore-joined, so one segmentation rule serves both."""
    uppercased = sorted(entry for entry in SECRET_NAME_ROSTER if entry != entry.lower())
    assert uppercased == [], "a roster entry a name segment cannot reach verbatim"
    assert all(entry.replace("_", "").isalpha() for entry in SECRET_NAME_ROSTER)


def _assert_masked_across_doors(raw: str) -> None:
    """Both sinks and all three redaction doors mask one raw malformed name."""
    assert is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name(raw, sink=NameSink.LOG) is True
    url = f"https://e.test/p?{raw}=CANARY"
    expected_url = f"https://e.test/p?{raw}=[REDACTED]"
    assert redact_url(url) == expected_url
    assert redact_url(url, sink=NameSink.CALLER_VISIBLE) == expected_url
    text = f"notaurl?{raw}=CANARY"
    expected_text = f"notaurl?{raw}=[REDACTED]"
    assert redact_urls_in_text(text, keep_fragment=True) == expected_text
    assert mask_urls_for_display(text, keep_fragment=True) == expected_text


@pytest.mark.parametrize("name", ROSTER_NAMES)
@pytest.mark.parametrize("form", MALFORMED_FORMS)
def test_every_roster_name_masks_in_every_malformed_percent_form(name: str, form: str) -> None:
    """Every roster name and malformed form masks across both sinks and all three doors."""
    _assert_masked_across_doors(form.format(name=name))


def _assert_quiet_in_both_sinks(raw: str) -> None:
    """One spelling stays quiet in both the caller-visible and log sinks."""
    assert is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is False
    assert is_secret_name(raw, sink=NameSink.LOG) is False


@pytest.mark.parametrize("name", QUIET_NAMES)
@pytest.mark.parametrize("form", MALFORMED_FORMS)
def test_quiet_names_in_malformed_percent_forms_stay_quiet(name: str, form: str) -> None:
    """Quiet mutant kill: stripping percent artifacts must not condemn ordinary names."""
    _assert_quiet_in_both_sinks(form.format(name=name))


_REPEATED_PAIRS = tuple((entry, kind) for entry in ROSTER_NAMES for kind in REPEATED_KINDS)


@pytest.mark.parametrize(("name", "kind"), _REPEATED_PAIRS)
def test_every_roster_name_masks_under_repeated_percent_artifacts(name: str, kind: RepeatedKind) -> None:
    """Every roster name and repeated kind masks at k=1..12 in both sinks and all doors."""
    for k in range(1, 13):
        _assert_masked_across_doors(repeated_name(name, kind, k))


@pytest.mark.parametrize("name", QUIET_NAMES)
@pytest.mark.parametrize("kind", REPEATED_KINDS)
def test_quiet_names_under_repeated_percent_artifacts_stay_quiet(name: str, kind: RepeatedKind) -> None:
    """Quiet counterparts stay quiet for every kind and depth k=1..12, both sinks."""
    for k in range(1, 13):
        raw = repeated_name(name, kind, k)
        assert is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is False
        assert is_secret_name(raw, sink=NameSink.LOG) is False
        assert redact_url(f"https://e.test/p?{raw}=CANARY") == f"https://e.test/p?{raw}=CANARY"


def test_unresolved_malformed_percent_work_budget_fails_closed() -> None:
    """Kills mutant: an exhausted bounded work budget must mask, never fail open."""
    _assert_masked_across_doors("%a\u00e9\u00e9" * 4)


@pytest.mark.parametrize("unit", ["%", "%z", "%%", "%zz", "%25z", "%z%zz", "%aéé", "é%a", "%a%zz-quiet"])
@pytest.mark.parametrize("suffix", ["", "q", "token"])
def test_is_secret_name_percent_work_count_is_linear(unit: str, suffix: str) -> None:
    """Total characters read stay linear and double-n ~2x, for quiet and secret names."""
    value = unit * 24 + suffix
    single = ProbedText(value)
    is_secret_name(single, sink=NameSink.CALLER_VISIBLE)
    doubled = ProbedText(value * 2)
    is_secret_name(doubled, sink=NameSink.LOG)
    assert_linear_work(sum(single.probes), sum(doubled.probes), len(doubled))


@pytest.mark.parametrize("spelling", ["pass\u00e9", "session\u00e9", "pass\u00c9", "PASS\u00c9"])
@pytest.mark.parametrize("template", ["{name}", "{name}%zz", "%z{name}"])
def test_non_ascii_letters_stay_inside_quiet_tokens(spelling: str, template: str) -> None:
    """Kills mutant: a non-ASCII letter must stay wildcard-inside-token, never a boundary."""
    _assert_quiet_in_both_sinks(template.format(name=spelling))


@pytest.mark.parametrize("spelling", ["p\u00c1ssword", "api\u00c9key"])
@pytest.mark.parametrize("template", ["{name}", "{name}%zz", "%z{name}"])
def test_non_ascii_uppercase_inside_a_roster_name_still_masks(spelling: str, template: str) -> None:
    """Kills mutant: Unicode case must not split a wildcard token at an ASCII hump."""
    _assert_masked_across_doors(template.format(name=spelling))


@pytest.mark.parametrize("spelling", ["x/token", "x;token", "x:token", "x?token", "x#token", "x-token"])
def test_every_non_alphanumeric_ascii_is_a_boundary(spelling: str) -> None:
    """Kills mutant: only a hand-picked punctuation list creates segment boundaries."""
    assert is_secret_name(spelling, sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name(spelling, sink=NameSink.LOG) is True


@pytest.mark.parametrize("spelling", ["access\u00e9token", "api\u00e9key"])
@pytest.mark.parametrize("template", ["{name}", "{name}%zz", "%z{name}"])
def test_non_ascii_inside_a_roster_underscore_still_masks(spelling: str, template: str) -> None:
    """Kills mutant: dropping non-ASCII wildcard matching inside a roster underscore."""
    raw = template.format(name=spelling)
    assert is_secret_name(raw, sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name(raw, sink=NameSink.LOG) is True


@pytest.mark.parametrize(
    ("name", "expected"),
    [("accessToken", True), ("API-Key", True), ("access_token", True), ("pageSize", False)],
)
def test_camel_and_punctuation_spellings_follow_the_shared_segmentation(name: str, expected: bool) -> None:
    """DP canonicalization keeps camel humps and punctuation splitting identical to name_segments."""
    assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE) is expected
    assert is_secret_name(name, sink=NameSink.LOG) is expected


@pytest.mark.parametrize(
    ("spelling", "template"),
    [
        ("accessToken", "{name}%zz"),
        ("accessToken", "%z{name}"),
        ("accessToken", "%z" * 6 + "{name}"),
        ("API-Key", "{name}%"),
        ("API-Key", "%zz{name}"),
    ],
)
def test_camel_and_punctuation_malformed_percent_rows_mask(spelling: str, template: str) -> None:
    """Kills mutant: dropping the DP camel-hump/separator canonicalization."""
    _assert_masked_across_doors(template.format(name=spelling))


@pytest.mark.parametrize(
    ("spelling", "template"),
    [
        ("p\u0430ssword", "{name}%zz"),
        ("p\u0430ssword", "%zz{name}"),
        ("p\u0430ssword", "%z" * 6 + "{name}"),
        ("p\u00edn", "{name}%"),
        ("p\u00edn", "%{name}"),
    ],
)
def test_non_ascii_malformed_percent_rows_mask(spelling: str, template: str) -> None:
    """Kills mutant: dropping non-ASCII wildcard matching in the DP matcher."""
    _assert_masked_across_doors(template.format(name=spelling))


@pytest.mark.parametrize("spelling", ["n\u00famero", "p\u00e1gina", "n\u00e1n"])
@pytest.mark.parametrize("template", ["{name}%zz", "%z{name}", "%z" * 6 + "{name}"])
def test_non_ascii_quiet_malformed_percent_rows_stay_quiet(spelling: str, template: str) -> None:
    """Quiet non-ASCII spellings stay quiet through the wildcard DP path."""
    _assert_quiet_in_both_sinks(template.format(name=spelling))


def test_code_and_zipcode_are_deliberate_log_only_overmasks() -> None:
    """Pinned vocabulary: LOG's substring door over-masks code/zipcode; data fields keep them."""
    for name, value in (("code", "CANARY"), ("zipcode", "90210")):
        assert is_secret_name(name, sink=NameSink.LOG) is True
        assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE) is False
        url = f"https://e.test/p?{name}={value}"
        assert redact_url(url, sink=NameSink.CALLER_VISIBLE) == url
        assert redact_url(url) == f"https://e.test/p?{name}=[REDACTED]"
