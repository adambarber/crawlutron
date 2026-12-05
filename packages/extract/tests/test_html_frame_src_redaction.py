"""Frame sources take the caller-visible redaction door: keys survive, secret values mask (#1951)."""

from __future__ import annotations

import json

from crawlutron_extract import extract


def test_a_frame_src_query_credential_never_reaches_a_carrier():
    """An iframe src carrying a credential is masked at collection time (#1951)."""
    result = extract(b'<iframe src="https://example.com/embed?token=TOK"></iframe>', "text/html")
    assert result.frames[0]["src"] == "https://example.com/embed?token=[REDACTED]"
    carriers = (
        result.text,
        result.markdown,
        json.dumps(result.forms),
        json.dumps(result.frames),
        json.dumps(result.flags),
    )
    for carrier in carriers:
        assert "TOK" not in carrier, carrier


def test_a_benign_frame_src_query_survives_verbatim():
    """Quiet row: an ordinary frame query keeps its exact string, duplicates included."""
    result = extract(b'<iframe src="https://example.com/e?a=1&a=2"></iframe>', "text/html")
    assert result.frames[0]["src"] == "https://example.com/e?a=1&a=2"
    assert "REDACTED" not in json.dumps(result.frames)


def test_a_form_action_is_caller_visible_and_not_log_escaped():
    """The action takes the same door without log escaping, so its bytes survive (#1951)."""
    html = b'<form action="https://example.com/go?csrf=TOK\tx"><input name="q"></form>'
    assert extract(html, "text/html").forms[0]["action"] == "https://example.com/go?csrf=[REDACTED]\tx"


def test_a_masked_frame_key_is_present_and_only_its_value_changes():
    """Distinguish redacted from dropped: the key survives, the value is the marker."""
    html = b'<iframe src="https://example.com/e?token=TOK&a=1"></iframe>'
    src = extract(html, "text/html").frames[0]["src"]
    assert src.count("token=") == 1
    assert "token=[REDACTED]" in src
    assert "a=1" in src


def test_a_frame_src_fragment_survives_the_redaction_door():
    """Masking the query must not truncate the fragment: it names a sub-document (#1948)."""
    html = b'<iframe src="https://example.com/e?token=TOK#section"></iframe>'
    assert extract(html, "text/html").frames[0]["src"] == "https://example.com/e?token=[REDACTED]#section"
