"""The two URL doors' discipline: a log line escapes controls, a caller echo keeps bytes.

#1995 made the escape unconditional on the log door and gave the caller-visible sink its own
name; these tests pin the difference and the idempotence the JSON formatter depends on.
"""

from __future__ import annotations

from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text


def test_a_caller_visible_field_keeps_its_bytes_while_a_log_sink_escapes_them():
    """One scan, two doors: escaping belongs to logs, never to a caller-visible field (#1951)."""
    raw = "https://example.com/s?token=TOK\tend"
    assert mask_urls_for_display(raw) == "https://example.com/s?token=[REDACTED]\tend"
    assert redact_urls_in_text(raw) == "https://example.com/s?token=[REDACTED]\\tend"


def test_the_escaping_is_the_only_difference_between_a_log_line_and_a_caller_echo():
    """A log line flattens a newline; a caller-visible echo keeps it and masks the URL."""
    plain = "line one\nhttp://alice:hunter2@h/\nline two"
    assert redact_urls_in_text(plain) == "line one\\nhttp://[REDACTED]@h/\\nline two"
    assert mask_urls_for_display(plain) == "line one\nhttp://[REDACTED]@h/\nline two"


def test_a_log_door_can_never_emit_a_raw_newline_that_forges_a_record():
    """#1995: the escape is not a caller's choice, so a forged INFO line cannot ride a log."""
    forged = "x\nINFO forged"
    masked = redact_urls_in_text(forged)
    assert "\n" not in masked
    assert masked == "x\\nINFO forged"


def test_masking_a_masked_url_again_changes_nothing():
    """#1995: the JSON formatter redacts each line again, so the door must be idempotent.

    A second pass used to hit ``urlsplit``'s bracketed-netloc refusal and degrade the whole
    span to ``<unparseable-url>``, losing the host from every logged traceback.
    """
    once = redact_urls_in_text("see https://user:hunter2@host/x?token=s3cret here")
    assert once == "see https://[REDACTED]@host/x?token=[REDACTED] here"
    assert redact_urls_in_text(once) == once


def test_a_bracketed_netloc_is_masked_lexically_rather_than_refused_whole():
    """``urlsplit`` refuses an IPv6-literal netloc, and the credential still must not survive."""
    masked = redact_url("https://user:hunter2@[::1]:9/x?token=s3cret")
    assert masked == "https://[REDACTED]@[::1]:9/x?token=[REDACTED]"
    assert "hunter2" not in masked and "s3cret" not in masked
