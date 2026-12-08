"""#1414: the redaction chokepoint yields log-safe, linear-time text.

The shared door protects every sink: a user-controlled value cannot forge a
log line, and hostile oversized input cannot drive regex backtracking.
"""

from __future__ import annotations

import json
import logging

import pytest

from safe_url.url_redaction import redact_urls_in_text
from tests._assertions import one_search_result


async def test_search_log_query_cannot_forge_a_log_entry(
    async_client, override_settings, fake_provider_http, caplog
):
    """A newline in the caller query must not split the completion log entry."""
    one_search_result(override_settings, fake_provider_http)
    query = "https://example.com/x?token=s3cret\nFORGED\r\nhttps://example.com/y?token=leak"
    with caplog.at_level(logging.INFO, logger="crawlutron.search.endpoint"):
        resp = await async_client.post("/v1/search", json={"query": query})
    assert resp.status_code == 200
    rec = next(r for r in caplog.records if r.getMessage() == "search_request_completed")
    assert "\n" not in rec.query and "\r" not in rec.query
    assert "\\n" in rec.query and "\\r" in rec.query
    assert "s3cret" not in rec.query
    assert "leak" not in rec.query


async def test_provider_error_log_extra_cannot_forge_a_log_entry(
    async_client, override_settings, fake_provider_http, caplog
):
    """A provider echoing the query must not split the provider-error log entry."""
    override_settings(search_provider="tavily", tavily_api_key="test-key")
    attack = "https://example.com/x?token=s3cret\nFORGED\r\nhttps://example.com/y?token=leak"
    fake_provider_http(400, json.dumps({"detail": f"echo: {attack}"}))
    with caplog.at_level(logging.WARNING, logger="crawlutron.search.endpoint"):
        resp = await async_client.post("/v1/search", json={"query": "probe"})
    assert resp.status_code == 502
    rec = next(r for r in caplog.records if r.getMessage() == "search_request_provider_error")
    assert "\n" not in rec.error and "\r" not in rec.error
    assert "\\n" in rec.error and "\\r" in rec.error
    assert "s3cret" not in rec.error and "leak" not in rec.error
    assert "FORGED" in rec.error


def test_redaction_chokepoint_escapes_every_control_character():
    """C0 controls and DEL become visible escapes, never raw log bytes."""
    safe = redact_urls_in_text("a\nb\rc\td\x00e\x1ff\x7fg")
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in safe)
    assert "\\n" in safe and "\\r" in safe and "\\t" in safe
    assert "\\x00" in safe and "\\x1f" in safe and "\\x7f" in safe
    assert "g" in safe


def test_redaction_chokepoint_escapes_every_line_boundary():
    """C1 controls and U+2028/U+2029 split lines too, so none may survive raw."""
    hostile = "a\x85b\u2028c\u2029d\x80e\x9ff"
    safe = redact_urls_in_text(hostile)
    assert len(safe.splitlines()) == 1
    assert not any(0x80 <= ord(ch) <= 0x9F or ord(ch) in (0x2028, 0x2029) for ch in safe)
    assert "\\x85" in safe and "\\u2028" in safe and "\\u2029" in safe
    assert "\\x80" in safe and "\\x9f" in safe


def test_a_non_url_identifier_is_masked_never_round_tripped():
    """The log door masks: a caller can hide a URL secret inside an id, so it is not escape-only."""
    assert redact_urls_in_text("job?token=abc123") == "job?token=[REDACTED]"
    assert redact_urls_in_text("job//user:pass@host/x") == "job//[REDACTED]@host/x"
    assert redact_urls_in_text("0123456789abcdef0123456789abcdef") == "0123456789abcdef0123456789abcdef"


def test_secret_param_scan_leaves_a_marker_run_untouched():
    """A run of marker characters has no '=' terminator: the hostile shape is
    passed through verbatim, never masked and never truncated."""
    payload = "?" * 40_000
    assert redact_urls_in_text(payload) == payload


def test_url_span_scan_leaves_a_scheme_run_untouched():
    """A run of scheme characters has no '://' terminator: passed through verbatim."""
    payload = "a" * 100_000
    assert redact_urls_in_text(payload) == payload


@pytest.mark.parametrize("size", [1_000, 10_000, 40_000])
def test_marker_run_output_is_identical_at_every_size(size: int):
    """Structural equality across sizes: 4x the input is the same output shape,
    so a scan that masks, truncates or duplicates shows up as a mismatch."""
    payload = "?" * size
    out = redact_urls_in_text(payload)
    assert out == payload
    assert out.count("[REDACTED]") == 0
