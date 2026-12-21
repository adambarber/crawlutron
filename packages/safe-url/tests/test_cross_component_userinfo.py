"""Cross-component userinfo shape rows for the one redaction chokepoint (PR #2455 round 4)."""

from __future__ import annotations

import pytest

from safe_url._url_syntax import UnparseableReason
from safe_url.redaction_outcome import CredentialFinding, UnparseableFinding
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    credential_finding,
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)

_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_TEXT_DOORS = (redact_urls_in_text, mask_urls_for_display)

_CROSS_ROWS = (
    "https://host/u:CANARY7?@evil.example/x",
    "https://host/u:CANARY7#@evil.example/x",
    "https://host?u:CANARY7#@evil.example",
    "https://u:CANARY7?@evil.example/x",
    "https://u:CANARY7/@evil.example/x",
    "https://host/u%3ACANARY7?v%40evil.example/x",
    "https://host/u&colon;CANARY7?v&commat;evil.example/x",
    "https://u&colon;CANARY7?&commat;evil.example/x",
    "https://host/x:y?CANARY7@evil",
)


@pytest.mark.parametrize("url", _CROSS_ROWS)
def test_cross_component_userinfo_fails_closed_whole_token(url: str) -> None:
    """Kills mutant: userinfo shape checked only inside one component after splitting."""
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == "<unparseable-url>", (url, sink)
        assert redact_url(url, keep_fragment=True, sink=sink) == "<unparseable-url>", (url, sink)
    for door in _TEXT_DOORS:
        assert door(url, keep_fragment=True) == "[REDACTED]", (url, door)
        assert door(url, keep_fragment=False) == "[REDACTED]", (url, door)
    finding = credential_finding(url)
    assert finding is not None
    if isinstance(finding, UnparseableFinding):
        assert finding.reason is UnparseableReason.MALFORMED, url
    else:
        assert isinstance(finding, CredentialFinding)
        assert finding.shown() == "[REDACTED]", url


@pytest.mark.parametrize(
    "url",
    [
        "https://e.test/p?email=user@example.com",
        "https://e.test/@user",
        "https://e.test/p?q=hello",
        "https://e.test/p?u:a;b@evil=1",
    ],
)
def test_quiet_same_component_rows_stay_byte_identical(url: str) -> None:
    """Quiet controls: same-component quiet rows keep every byte; same-component secret masks."""
    if "u:a;b@evil=1" in url:
        for sink in _SINKS:
            assert redact_url(url, sink=sink) == "https://e.test/p?[REDACTED]"
        for door in _TEXT_DOORS:
            assert door(url, keep_fragment=True) == "[REDACTED]"
        return
    for sink in _SINKS:
        assert redact_url(url, sink=sink) == url, (url, sink)
    for door in _TEXT_DOORS:
        assert door(url, keep_fragment=True) == url, (url, door)
