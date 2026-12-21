"""Nested percent depth/quiet convergence rows for the redaction chokepoint."""

from __future__ import annotations

import pytest

from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._redaction_helpers import assert_text as _assert_text
from tests._redaction_helpers import assert_url as _assert_url
from tests._redaction_helpers import nested_pair as _nested_pair


@pytest.mark.parametrize("depth", range(1, 13))
def test_nested_percent_depth_is_masked_at_every_depth_and_fails_closed(depth: int) -> None:
    """Kills mutant: a bounded decoder that stops before depth 12 or fails open."""
    url = f"https://e.test/p?{_nested_pair(depth)}"
    _assert_url(url, "https://e.test/p?[REDACTED]")
    _assert_text(url, "[REDACTED]")


@pytest.mark.parametrize("depth", range(1, 16))
def test_quiet_nested_percent_depth_converges_and_stays_byte_identical(depth: int) -> None:
    """Kills mutant: a decode budget below 15 turning quiet converged input into a mask."""
    value = "%3Fpage%3D2"
    for _ in range(depth - 1):
        value = value.replace("%", "%25")
    url = f"https://e.test/p?next={value}"
    _assert_url(url, url)
    _assert_text(url, url, keep=False)


def test_non_converged_fragment_and_free_text_tokens_fail_closed() -> None:
    """Kills mutant: non-converged fragments or free tokens passing through unchanged."""
    value = "%3Ftoken%3DSECRET"
    for _ in range(19):
        value = value.replace("%", "%25")
    assert redact_url(f"https://e.test/p#{value}") == "<unparseable-url>"
    assert redact_url(f"https://e.test/p#{value}", keep_fragment=True) == "<unparseable-url>"
    free = "next=" + value
    assert redact_urls_in_text(free) == "[REDACTED]"
    assert mask_urls_for_display(free) == "[REDACTED]"


def test_quiet_nested_percent_depth_16_fails_closed_conservatively() -> None:
    """Depth 16 quiet consumes the whole budget before confirmation; ambiguity is unparseable."""
    value = "%3Fpage%3D2"
    for _ in range(15):
        value = value.replace("%", "%25")
    url = f"https://e.test/p?next={value}"
    _assert_url(url, "<unparseable-url>")
    _assert_text(url, "[REDACTED]")


@pytest.mark.parametrize("depth", [17, 20, 24])
def test_non_converged_percent_depth_fails_unparseable_whole(depth: int) -> None:
    """Kills mutant: returning an unconverged state as if it were quiet."""
    url = f"https://e.test/p?{_nested_pair(depth)}"
    _assert_url(url, "<unparseable-url>")
    _assert_text(url, "[REDACTED]")
