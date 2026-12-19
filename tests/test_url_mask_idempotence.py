"""#2386: redacting a URL twice is a no-op, and masking never injects a URL delimiter."""

from __future__ import annotations

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
from tests._nested_secret_fixtures import IDEMPOTENCE_QUERIES

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_DOORS = (redact_urls_in_text, mask_urls_for_display)


@pytest.mark.parametrize("query", IDEMPOTENCE_QUERIES)
def test_redact_url_is_idempotent_at_both_sinks(query):
    """Kills mutants: plus/space drift and #/%74oken rewrites on the second pass."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        once = redact_url(url, sink=sink)
        assert redact_url(once, sink=sink) == once, (query, sink, once)
        assert "SECVAL7" not in once and "abc" not in once, (query, sink, once)


@pytest.mark.parametrize("query", IDEMPOTENCE_QUERIES)
def test_redacted_output_injects_no_fragment_or_whitespace_delimiter(query):
    """Kills mutant: decoded nested values injecting a raw # or space into the URL."""
    url = f"https://e.test/p?{query}"
    for sink in _SINKS:
        once = redact_url(url, sink=sink)
        assert not any(char.isspace() for char in once), (query, sink, once)
        assert once.count("#") <= url.count("#"), (query, sink, once)
    for door in _DOORS:
        once = door(url)
        assert door(once) == once, (query, door, once)
        assert not any(char.isspace() for char in once), (query, door, once)
        assert once.count("#") <= url.count("#"), (query, door, once)


@pytest.mark.parametrize(
    "url",
    [
        "https://e.test/p/x%3Dtoken%3DSECVAL7",
        "https://e.test/p/x=token=SECVAL7",
        "https://e.test/p%5Ckey%3DSECVAL7",
        "https://[bad%3Dtoken%3DSECVAL7",
    ],
)
def test_path_and_unparseable_masking_is_idempotent(url):
    """Kills mutant: markerless fail-closed tokens drifting on a second redaction pass."""
    for sink in _SINKS:
        once = redact_url(url, sink=sink)
        assert redact_url(once, sink=sink) == once, (url, sink, once)
