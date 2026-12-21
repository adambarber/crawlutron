"""Frame sources take the caller-visible redaction door: keys survive, secret values mask (#1951)."""

from __future__ import annotations

import json

from crawlutron_extract import extract
from tests._html_form_probe import carriers


def test_a_frame_src_query_credential_never_reaches_a_carrier():
    """An iframe src carrying a credential masks whole at collection time (#1951)."""
    result = extract(b'<iframe src="https://example.com/embed?token=TOK"></iframe>', "text/html")
    assert result.frames[0]["src"] == "https://example.com/embed?[REDACTED]"
    for carrier in carriers(result):
        assert "TOK" not in carrier, carrier


def test_a_benign_frame_src_query_survives_verbatim():
    """Quiet row: an ordinary frame query keeps its exact string, duplicates included."""
    result = extract(b'<iframe src="https://example.com/e?a=1&a=2"></iframe>', "text/html")
    assert result.frames[0]["src"] == "https://example.com/e?a=1&a=2"
    assert "REDACTED" not in json.dumps(result.frames)


def test_a_frame_src_name_containing_a_vocabulary_word_survives():
    """ "zipcode" contains "code": a caller-visible field is judged by segment, not substring (#1951)."""
    result = extract(b'<iframe src="https://e.test/e?zipcode=90210"></iframe>', "text/html")
    assert result.frames[0]["src"] == "https://e.test/e?zipcode=90210"
    assert "REDACTED" not in json.dumps(result.frames)


def test_a_form_action_name_containing_a_vocabulary_word_survives():
    """The form action takes the same caller-visible opinion as the frame source (#1951)."""
    result = extract(b'<form action="https://e.test/go?zipcode=90210"><input name="q"></form>', "text/html")
    assert result.forms[0]["action"] == "https://e.test/go?zipcode=90210"


def test_a_fragment_carrying_a_secret_pair_is_masked():
    """A kept fragment is a query too: a secret fragment token masks whole (#1951)."""
    html = b'<iframe src="https://e.test/x#access_token=TOK&view=map"></iframe>'
    src = extract(html, "text/html").frames[0]["src"]
    assert "TOK" not in src
    assert src == "https://e.test/x#[REDACTED]"


def test_a_benign_fragment_survives_the_redaction_door():
    """Quiet row: a fragment with no secret name keeps its exact bytes (#1951)."""
    html = b'<iframe src="https://e.test/x#section_admin"></iframe>'
    assert extract(html, "text/html").frames[0]["src"] == "https://e.test/x#section_admin"


def test_a_secret_named_fragment_masks_whole():
    """A fragment whose own text is secret-named fails closed whole."""
    html = b'<iframe src="https://e.test/x#access_token_admin"></iframe>'
    assert extract(html, "text/html").frames[0]["src"] == "https://e.test/x#[REDACTED]"


def test_a_form_action_is_caller_visible_and_not_log_escaped():
    """The action takes the same door without log escaping, so whitespace survives (#1951)."""
    html = b'<form action="https://example.com/go?csrf=TOK\tx"><input name="q"></form>'
    assert extract(html, "text/html").forms[0]["action"] == "https://example.com/go?[REDACTED]"


def test_a_secret_frame_src_masks_whole():
    """The whole attribute value is the token, so the mask is the marker (#2435)."""
    html = b'<iframe src="https://example.com/e?token=TOK&a=1"></iframe>'
    src = extract(html, "text/html").frames[0]["src"]
    assert src == "https://example.com/e?[REDACTED]"
    assert "TOK" not in src and "token" not in src


def test_a_frame_src_fragment_secret_masks_whole():
    """A secret fragment masks the token whole rather than keeping a trailing tail (#1948)."""
    html = b'<iframe src="https://example.com/e?token=TOK#section"></iframe>'
    assert extract(html, "text/html").frames[0]["src"] == "https://example.com/e?[REDACTED]#section"
