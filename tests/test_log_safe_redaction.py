"""#1414: the redaction chokepoint yields log-safe, linear-time text.

The shared door protects every sink: a user-controlled value cannot forge a
log line, and hostile oversized input cannot drive regex backtracking.
"""

from __future__ import annotations

import json
import logging

import pytest

from safe_url.url_redaction import mask_urls_for_display, redact_url, redact_urls_in_text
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


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see https://e.test/p;token=abc ok", "see https://e.test/p;token=[REDACTED] ok"),
        ("see https://e.test/p;ke%2579=abc ok", "see https://e.test/p;ke%2579=[REDACTED] ok"),
        ("job?%2574oken=abc", "job?%2574oken=[REDACTED]"),
        ("job?ke%2579=abc", "job?ke%2579=[REDACTED]"),
        ("free ;token=abc ok", "free ;token=[REDACTED] ok"),
    ],
)
def test_a_matrix_or_double_encoded_name_pair_is_masked_in_log_text(text, expected):
    """Kills mutants: no ``;`` marker in text, no second name decode, and no path masking."""
    assert redact_urls_in_text(text) == expected


def test_a_nested_secret_inside_a_plain_text_pair_value_is_masked():
    """Kills mutant: scanning a free-text pair's name but never its encoded value."""
    redacted = redact_urls_in_text("job?q=%3Ftoken%3Dabc")
    assert redacted == "job?q=?token=[REDACTED]"
    assert redact_urls_in_text("job?q=%253Ftoken%253Dabc") == "job?q=?token=[REDACTED]"
    assert redact_urls_in_text("job?q=%25253Ftoken%25253Dabc") == "job?q=?token=[REDACTED]"
    assert redact_urls_in_text("job?q=a%3D1%23token%3Dabc") == "job?q=a=1%23token=[REDACTED]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("logged /p%3Btoken%3Dabc here", "logged [REDACTED] here"),
        ("logged /p%3Ftoken%3Dabc here", "logged [REDACTED] here"),
        ("logged /p%253Btoken%253Dabc here", "logged [REDACTED] here"),
        ("logged /p%3B%2574oken%3Dabc here", "logged [REDACTED] here"),
        ("logged /p;token%3Dabc here", "logged [REDACTED] here"),
    ],
)
def test_encoded_secret_pairs_in_free_text_are_masked(text, expected):
    """Kills mutant: a final free-text pair scan blind to encoded separators and names."""
    assert redact_urls_in_text(text) == expected


def test_an_over_cap_encoded_secret_pair_in_free_text_fails_closed():
    """Kills mutant: an over-cap nested encoding leaking through the final scan."""
    assert redact_urls_in_text("logged /p%2525253Btoken%2525253Dabc here") == "logged [REDACTED] here"


@pytest.mark.parametrize(
    "query",
    [
        "x%3Ftoken%3Dabc=1",
        "x%3F%2574oken%3Dabc=1",
        "x%3F%252574oken%3Dabc=1",
    ],
)
@pytest.mark.parametrize("door", [redact_urls_in_text, mask_urls_for_display], ids=["log", "display"])
def test_a_name_embedded_secret_pair_masks_in_text_and_display_doors(door, query):
    """Kills mutant: a URL span keeping a raw name that embeds its secret pair."""
    url = f"https://e.test/p?{query}"
    expected = "https://e.test/p?[REDACTED]"
    assert door(url) == expected
    assert door(f"see {url} ok") == f"see {expected} ok"
    assert "abc" not in door(f"see {url} ok")


@pytest.mark.parametrize("door", [redact_urls_in_text, mask_urls_for_display], ids=["log", "display"])
def test_ordinary_encoded_pairs_in_query_names_stay_quiet_in_text_doors(door):
    """Quiet row: encoded non-secret names are untouched by both text doors."""
    for query in ("x%3Fmode%3Dgrid=1", "x%253Ffoo%253Dbar=1"):
        url = f"https://e.test/p?{query}"
        assert door(url) == url, query


def test_caller_visible_encoded_secret_pair_in_free_text_is_masked():
    """Kills mutant: display text taking a path around the shared fail-closed pair scan."""
    assert mask_urls_for_display("logged /p%3Btoken%3Dabc here") == "logged [REDACTED] here"


def test_ordinary_semicolon_prose_and_double_encoded_non_secret_stay_byte_identical():
    """Quiet rows: kills over-masking of ordinary semicolons and a non-secret nested value."""
    assert redact_urls_in_text(";mode=grid;page=2") == ";mode=grid;page=2"
    for text in (
        "logged /p%3Bmode%3Dgrid here",
        "logged /p%253Ffoo%253Dbar here",
    ):
        assert redact_urls_in_text(text) == text, text
    url = "https://e.test/p?q=%253Ffoo%253Dbar"
    assert redact_url(url) == url
    assert redact_urls_in_text(url) == url


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("x%3Dtoken%3Dabc=1", "[REDACTED]"),
        ("%3Dtoken%3Dabc=1", "[REDACTED]"),
        ("x%2Ftoken%3Dabc=1", "[REDACTED]"),
        ("x%3Atoken%3Dabc=1", "[REDACTED]"),
        ("x%3Dtoken%3Dabc", "[REDACTED]"),
        ("q=%3Dtoken%3Dabc", "job?q==token=[REDACTED]"),
        ("q=a%3Dtoken%3Dabc", "job?q=a=token=[REDACTED]"),
        ("q=a%3Dtoken%3Dabc=1", "job?q=a=token=[REDACTED]"),
        ("q=a=token=abc", "job?q=a=token=[REDACTED]"),
        ("q==token=abc", "job?q==token=[REDACTED]"),
        ("q=x%3Dtoken%3Dabc", "job?q=x=token=[REDACTED]"),
    ],
)
@pytest.mark.parametrize("door", [redact_urls_in_text, mask_urls_for_display], ids=["log", "display"])
def test_nested_secret_pairs_in_free_text_mask_at_both_doors(door, query, expected):
    """Kills mutant: the free-text pair scan preserving a nested secret name or value."""
    redacted = door(f"job?{query}")
    assert redacted == expected
    assert "abc" not in redacted


@pytest.mark.parametrize("door", [redact_urls_in_text, mask_urls_for_display], ids=["log", "display"])
def test_ordinary_nested_values_in_free_text_stay_byte_identical(door):
    """Quiet rows: ordinary free-text nested values and prefixes are untouched."""
    for text in ("job?q=a=b", "job?q=x=y", "job?x%2Fmode%3Dgrid=1", "job?x%3Amode%3Dgrid=1"):
        assert door(text) == text, text


@pytest.mark.parametrize("door", [redact_urls_in_text, mask_urls_for_display])
def test_malformed_authority_secrets_mask_through_text_and_display_doors(door):
    """Kills mutant: text/display paths bypassing the malformed-authority pair scan."""
    assert door("see https://[bad?token=abc now") == "see https://[bad?token=[REDACTED] now"
    assert door("see https://[bad%3Ftoken%3Dabc/p now") == "see https://[REDACTED]/p now"
    assert door("see https://[bad;mode=grid/p now") == "see https://[bad;mode=grid/p now"
