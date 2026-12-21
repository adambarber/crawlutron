"""The two URL doors' discipline: a log line escapes controls, a caller echo keeps bytes.

#1995 made the escape unconditional on the log door and gave the caller-visible sink its own
name; these tests pin the difference and the idempotence the JSON formatter depends on.
"""

from __future__ import annotations

import pytest

from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text


def test_a_caller_visible_field_keeps_its_bytes_while_a_log_sink_escapes_them():
    """One walk, two doors: escaping belongs to logs, never to a caller-visible field (#1951)."""
    raw = "https://example.com/s?token=TOK\tend"
    assert mask_urls_for_display(raw) == "[REDACTED]\tend"
    assert redact_urls_in_text(raw) == "[REDACTED]\\tend"


def test_the_escaping_is_the_only_difference_between_a_log_line_and_a_caller_echo():
    """A log line flattens a newline; a caller-visible echo keeps it and masks the token."""
    plain = "line one\nhttp://alice:hunter2@h/\nline two"
    assert redact_urls_in_text(plain) == "line one\\n[REDACTED]\\nline two"
    assert mask_urls_for_display(plain) == "line one\n[REDACTED]\nline two"


def test_a_log_door_can_never_emit_a_raw_newline_that_forges_a_record():
    """#1995: the escape is not a caller's choice, so a forged INFO line cannot ride a log."""
    forged = "x\nINFO forged"
    masked = redact_urls_in_text(forged)
    assert "\n" not in masked
    assert masked == "x\\nINFO forged"


def test_masking_a_masked_url_again_changes_nothing():
    """#1995: the JSON formatter redacts each line again, so the door must be idempotent."""
    once = redact_urls_in_text("see https://user:hunter2@host/x?token=s3cret here")
    assert once == "see [REDACTED] here"
    assert redact_urls_in_text(once) == once


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:hunter2@[::1/x?token=s3cret", "<unparseable-url>"),
        ("https://user:hunter2@[::1]:9/x?token=s3cret", "https://[REDACTED]@[::1]:9/x?[REDACTED]"),
        ("https://user:hunter2@host/x?token=s3cret", "https://[REDACTED]@host/x?[REDACTED]"),
    ],
)
def test_a_bracketed_netloc_value_error_fails_closed_while_a_valid_authority_masks(url, expected):
    """Rejecting ValueError as unparseable never leaks; a valid authority still masks both parts."""
    masked = redact_url(url)
    assert masked == expected
    assert "hunter2" not in masked and "s3cret" not in masked
