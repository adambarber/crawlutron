"""Frame sources take the caller-visible redaction door: keys survive, secret values mask (#1951)."""

from __future__ import annotations

import json

from crawlutron_extract import extract
from tests._html_form_probe import carriers


def test_a_frame_src_query_credential_never_reaches_a_carrier():
    """An iframe src carrying a credential is masked at collection time (#1951)."""
    result = extract(b'<iframe src="https://example.com/embed?token=TOK"></iframe>', "text/html")
    assert result.frames[0]["src"] == "https://example.com/embed?token=[REDACTED]"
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
    """A kept fragment is a query too: its own secret pairs mask, the rest survives (#1951)."""
    html = b'<iframe src="https://e.test/x#access_token=TOK&view=map"></iframe>'
    src = extract(html, "text/html").frames[0]["src"]
    assert "TOK" not in src
    assert src == "https://e.test/x#access_token=[REDACTED]&view=map"


def test_a_benign_fragment_survives_the_redaction_door():
    """Quiet row: a fragment with no secret name or pair keeps its exact bytes (#1951)."""
    html = b'<iframe src="https://e.test/x#section_admin"></iframe>'
    assert extract(html, "text/html").frames[0]["src"] == "https://e.test/x#section_admin"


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


def test_frame_and_form_free_text_pair_src_masks_relative_paths():
    """Kills mutant: extraction iframe/form URLs carrying literal pairs or relative paths leak."""
    html = (
        b'<iframe src="token=SECRETVAL"></iframe>'
        b'<iframe src="/p/token=SECRETVAL"></iframe>'
        b'<form action="/p/token=SECRETVAL"><input name="q"></form>'
        b'<iframe src="/p/q=hello"></iframe>'
    )
    result = extract(html, "text/html", url="https://e.test/page")
    assert [frame["src"] for frame in result.frames] == [
        "token=[REDACTED]",
        "/p/token=[REDACTED]",
        "/p/q=hello",
    ]
    assert result.forms[0]["action"] == "/p/token=[REDACTED]"
    assert "SECRETVAL" not in json.dumps(result.frames + result.forms)


def test_a_frame_src_fragment_survives_the_redaction_door():
    """Masking the query must not truncate the fragment: it names a sub-document (#1948)."""
    html = b'<iframe src="https://example.com/e?token=TOK#section"></iframe>'
    assert extract(html, "text/html").frames[0]["src"] == "https://example.com/e?token=[REDACTED]#section"
