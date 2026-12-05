"""One secret-name opinion: exact segments for callers, substrings for logs (#1951)."""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import SecretStr

from crawlutron.models.credential import Credential
from safe_url.secret_name_opinion import SECRET_NAME_ROSTER, NameSink, is_secret_name, name_segments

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


def test_a_fullwidth_secret_name_is_folded_to_ascii() -> None:
    """Compatibility forms are the same name: fullwidth letters are not a bypass (#1948)."""
    fullwidth = "\uff50\uff41\uff53\uff53\uff57\uff4f\uff52\uff44"
    assert is_secret_name(fullwidth, sink=NameSink.CALLER_VISIBLE) is True


def test_a_homoglyph_secret_name_is_secret() -> None:
    """A lookalike codepoint has no NFKC fold, so it compares as an unknown letter (#1948)."""
    assert is_secret_name("p\u0430ssword", sink=NameSink.CALLER_VISIBLE) is True
    assert is_secret_name("p\u0430ssword", sink=NameSink.LOG) is True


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
