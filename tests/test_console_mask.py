"""The console redaction seam: one chokepoint, whole-token masks, both sinks.

Every row reads behaviour of ``crawlutron.console`` on text a hostile service or
argv can choose, so the module stays apart from the parser/connection door beside it.
"""

from __future__ import annotations

import pytest

from crawlutron.console import redacted_text, without_userinfo
from safe_url.secret_name_opinion import NameSink


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("http://user:secret@host:bad", "http://host:bad"),
        ("//user:secret@host:abc", "//host:abc"),
        ("user:secret@host:abc", "host:abc"),
        ("http://host:abc#frag@user:secret", "http://host:abc#frag@user:secret"),
        ("//host:abc#frag@user:secret", "//host:abc#frag@user:secret"),
        ("http://host:8765", "http://host:8765"),
    ],
)
def test_without_userinfo_strips_only_the_authority(text: str, expected: str) -> None:
    """The authority ends at /?#: a credential-looking fragment is not userinfo."""
    assert without_userinfo(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://user:secret@host/path", "[REDACTED]"),
        ("//user:secret@host/path", "[REDACTED]"),
        ("https://host/p?token=SECRET", "[REDACTED]"),
        ("token=SECRET", "[REDACTED]"),
        ("logged /p;token=SECRET here", "logged [REDACTED] here"),
        ("page=2", "page=2"),
        ("visit https://e.test/p?q=hello now", "visit https://e.test/p?q=hello now"),
        ("user@example.com", "user@example.com"),
        ("100%", "100%"),
    ],
)
def test_redacted_text_masks_the_whole_secret_token_and_keeps_quiet_prose(text: str, expected: str) -> None:
    """Kills mutant: a console mask that drops query or pair bytes the chokepoint caught."""
    assert redacted_text(text) == expected


@pytest.mark.parametrize("sink", [NameSink.LOG, NameSink.CALLER_VISIBLE])
def test_redacted_text_shares_the_chokepoint_for_both_sinks(sink: NameSink) -> None:
    """Kills mutant: a console wrapper that bypasses one sink's vocabulary."""
    assert redacted_text("https://e.test/e?zipcode=90210", sink=sink) == (
        "[REDACTED]" if sink is NameSink.LOG else "https://e.test/e?zipcode=90210"
    )


def test_redacted_text_escapes_controls_for_logs_and_preserves_them_on_request() -> None:
    """Kills mutant: preserve_controls leaking a newline into a log line."""
    text = "a\nb\ttoken=SECRET"
    assert redacted_text(text) == "a\\nb\\t[REDACTED]"
    assert redacted_text(text, preserve_controls=True) == "a\nb\t[REDACTED]"
    assert redacted_text(text, sink=NameSink.CALLER_VISIBLE) == "a\nb\t[REDACTED]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://e.test/p#page=2", "https://e.test/p#page=2"),
        ("https://e.test/p#token=SECRET", "[REDACTED]"),
    ],
)
def test_redacted_text_threads_keep_fragment(text: str, expected: str) -> None:
    """Kills mutant: console forgetting the fragment setting when delegating."""
    assert redacted_text(text, keep_fragment=True) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("user:secret @host", "[REDACTED]@host"),
        ("user:sec ret @host", "[REDACTED]@host"),
        ("user:secret  @host", "[REDACTED]@host"),
        ("user:secret: @host.com", "[REDACTED]@host.com"),
        ("user:secret:\t@host", "[REDACTED]@host"),
        ("user:secret:\u00a0@host", "[REDACTED]@host"),
        ("user:hunter2 word @host", "[REDACTED]@host"),
        ("https://user:hunter2 word@host/x", "https://[REDACTED]@host/x"),
        ("?token= SECRET", "[REDACTED]"),
        ("?token=\u00a0SECRET", "[REDACTED]"),
    ],
)
def test_redacted_text_restores_base_whitespace_credential_spans(text: str, expected: str) -> None:
    """Kills M15 text userinfo span + M16 split-pair: whitespace-split credentials mask."""
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        once = redacted_text(text, sink=sink)
        assert once == expected, (text, sink, once)
        assert redacted_text(once, sink=sink) == once, (text, sink)
