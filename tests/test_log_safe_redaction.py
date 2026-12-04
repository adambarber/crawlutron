"""#1414: the redaction chokepoint yields log-safe, linear-time text.

The shared door protects every sink: a user-controlled value cannot forge a
log line, and hostile oversized input cannot drive regex backtracking.
"""

from __future__ import annotations

import json

import pytest

from safe_url.url_redaction import redact_urls_in_text
from tests._assertions import one_search_result
from tests._log_sink import records_for


async def test_search_log_query_cannot_forge_a_log_entry(
    async_client, override_settings, fake_provider_http, service_sink
):
    """A newline in the caller query must not split the completion log entry."""
    one_search_result(override_settings, fake_provider_http)
    query = "https://example.com/x?token=s3cret\nFORGED\r\nhttps://example.com/y?token=leak"
    resp = await async_client.post("/v1/search", json={"query": query})
    assert resp.status_code == 200
    rec = records_for(service_sink, "search_request_completed")[-1]
    logged = str(rec["query"])
    assert "\n" not in logged and "\r" not in logged
    assert "\\n" in logged and "\\r" in logged
    assert "s3cret" not in logged
    assert "leak" not in logged


async def test_provider_error_log_extra_cannot_forge_a_log_entry(
    async_client, override_settings, fake_provider_http, service_sink
):
    """A provider echoing the query must not split the provider-error log entry."""
    override_settings(search_provider="tavily", tavily_api_key="test-key")
    attack = "https://example.com/x?token=s3cret\nFORGED\r\nhttps://example.com/y?token=leak"
    fake_provider_http(400, json.dumps({"detail": f"echo: {attack}"}))
    resp = await async_client.post("/v1/search", json={"query": "probe"})
    assert resp.status_code == 502
    rec = records_for(service_sink, "search_request_provider_error")[-1]
    logged = str(rec["error"])
    assert "\n" not in logged and "\r" not in logged
    assert "\\n" in logged and "\\r" in logged
    assert "s3cret" not in logged and "leak" not in logged
    assert "FORGED" in logged


def test_redaction_chokepoint_escapes_every_control_character():
    """C0 controls and DEL become visible escapes, never raw log bytes."""
    safe = redact_urls_in_text("a\nb\rc\td\x00e\x1ff\x7fg")
    assert not any(ord(ch) < 32 or ord(ch) == 127 for ch in safe)
    assert "\\n" in safe and "\\r" in safe and "\\t" in safe
    assert "\\x00" in safe and "\\x1f" in safe and "\\x7f" in safe
    assert "g" in safe


def test_secret_param_scan_leaves_a_marker_run_untouched():
    """A run of marker characters has no '=' terminator: the hostile shape is
    passed through verbatim, never masked and never truncated."""
    payload = "?" * 40_000
    assert redact_urls_in_text(payload) == payload


def test_url_span_scan_leaves_a_scheme_run_untouched():
    """A run of scheme characters has no '://' terminator: passed through verbatim."""
    payload = "a" * 100_000
    assert redact_urls_in_text(payload) == payload


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("a://alice:hunter2@example.test/p", "hunter2"),
        ("?token=SEKRET", "SEKRET"),
        ("&token=SEKRET", "SEKRET"),
    ],
    ids=["scheme-opener", "query-opener", "query-joiner"],
)
def test_every_marker_a_match_needs_still_masks(text: str, secret: str):
    """Each marker is the ONLY marker in its row: the fast path may never skip it."""
    assert secret not in redact_urls_in_text(text)


def test_marker_free_text_is_returned_without_a_rebuild():
    """No scheme/query marker means nothing can match: byte-identical, same object."""
    payload = ("processed page " + "x" * 40 + " ") * 40
    assert redact_urls_in_text(payload) is payload


def test_a_control_character_is_still_escaped_without_a_url_marker():
    """Escape work is not marker work: a newline must still become visible text."""
    assert redact_urls_in_text("a\nb") == "a\\nb"


def test_a_bare_assignment_with_no_query_opener_is_not_url_shaped():
    """The masked class is URL-shaped, not 'secrets': ``k=v`` outside a query passes."""
    assert redact_urls_in_text("token=SWORD") == "token=SWORD"


@pytest.mark.parametrize("size", [1_000, 10_000, 40_000])
def test_marker_run_output_is_identical_at_every_size(size: int):
    """Structural equality across sizes: 4x the input is the same output shape,
    so a scan that masks, truncates or duplicates shows up as a mismatch."""
    payload = "?" * size
    out = redact_urls_in_text(payload)
    assert out == payload
    assert out.count("[REDACTED]") == 0
