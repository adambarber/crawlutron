"""Core diagnostics: frame URLs and name-keyed controls take the same redaction doors (#1951)."""

from __future__ import annotations

import json

from crawlutron.extraction.trees import FrameCollector, frames_from, html_diagnostics, walkable
from safe_url import HostPolicy, NormalizedUrl

_SOURCE = NormalizedUrl("https://example.test/", policy=HostPolicy.unrestricted())


def test_frame_query_credential_is_redacted_from_diagnostics():
    """A frame's src credential never reaches diagnostics; the key stays (#1951)."""
    diagnostics = html_diagnostics('<iframe src="https://example.com/embed?token=TOK"></iframe>', _SOURCE)
    frame = diagnostics["frames"][0]
    assert frame["url"] == "https://example.com/embed?token=[REDACTED]"
    assert frame["normalized_url"] == frame["url"]
    assert frame["source_url"] == "https://example.test/"
    assert "TOK" not in json.dumps(diagnostics)


def test_a_benign_frame_query_survives_verbatim_in_diagnostics():
    """Quiet row: an ordinary frame query is unchanged."""
    diagnostics = html_diagnostics('<iframe src="https://example.com/e?a=1&a=2"></iframe>', _SOURCE)
    assert diagnostics["frames"][0]["url"] == "https://example.com/e?a=1&a=2"


def test_frame_collector_redacts_its_url():
    """The back-compat collector takes the same door, not a second copy of it (#1951)."""
    collector = FrameCollector(_SOURCE)
    collector.feed('<iframe src="https://example.com/embed?token=TOK"></iframe>')
    assert collector.frames[0]["url"] == "https://example.com/embed?token=[REDACTED]"


def test_frame_collector_redacts_the_source_url_too():
    """The source URL is the same carrier, so it takes the same door (#1951)."""
    source = NormalizedUrl("https://example.test/?token=TOK", policy=HostPolicy.unrestricted())
    walk = walkable('<iframe src="https://example.com/embed"></iframe>', source)
    assert walk is not None
    assert frames_from(walk, source)[0]["source_url"] == "https://example.test/?token=[REDACTED]"


def test_an_untyped_control_named_password_is_dropped_from_diagnostics():
    """Secrecy is keyed on the name too, so an untyped password field is caught (#1940)."""
    diagnostics = html_diagnostics('<form><textarea name="password">hunter2</textarea></form>', _SOURCE)
    control = diagnostics["forms"][0]["controls"][0]
    assert control["name"] == "password"
    assert "value" not in control
    assert "hunter2" not in json.dumps(diagnostics)
