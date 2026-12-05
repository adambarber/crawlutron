"""``write_body`` echoes service bytes unchanged: stdout is written as bytes.
A text-mode write re-encodes through the locale, so invalid UTF-8 is mangled,
an ASCII locale raises, and Windows translates newlines -- each is pinned here.
"""

from __future__ import annotations

import io
import json
import sys

import pytest

from crawlutron_cli.output import write_body


def _ascii_stdout(monkeypatch):
    """Replace stdout with an ASCII-locale text stream; return its raw buffer."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii", newline=None)
    monkeypatch.setattr(sys, "stdout", stream)
    return raw


def _written(monkeypatch, body: bytes, output: str = "json", pretty: bool = False) -> bytes:
    """Run ``write_body`` against an ASCII-locale stream and return the raw bytes."""
    raw = _ascii_stdout(monkeypatch)
    write_body(body, output=output, pretty=pretty)
    sys.stdout.flush()
    return raw.getvalue()


def test_non_utf8_bytes_round_trip_identical(monkeypatch):
    """A body carrying invalid UTF-8 is echoed byte-for-byte, not mangled to U+FFFD."""
    body = b'{"raw":"\xff\xfe\x00raw bytes"}'
    assert _written(monkeypatch, body, output="jsonl") == body + b"\n"


def test_non_ascii_body_under_ascii_locale_does_not_raise(monkeypatch):
    """``LANG=C`` is an ASCII stream; writing bytes bypasses the text encoder."""
    body = json.dumps({"name": "café"}, ensure_ascii=False).encode("utf-8")
    assert b"\xc3\xa9" in body, "the fixture must carry a non-ASCII byte or the encoder is never reached"
    assert _written(monkeypatch, body) == body + b"\n"


def test_valid_json_pretty_prints(monkeypatch):
    """``--output json --pretty`` re-indents a valid JSON body."""
    body = b'{"a":1,"b":[2,3]}'
    written = _written(monkeypatch, body, output="json", pretty=True)
    assert json.loads(written) == {"a": 1, "b": [2, 3]}
    assert b"\n  " in written, "the pretty body is not indented"


def test_invalid_json_with_pretty_falls_back_to_raw_bytes(monkeypatch):
    """A body that is not JSON is echoed raw under ``--pretty``, never replaced."""
    body = b"<html>not json \xff</html>"
    assert _written(monkeypatch, body, output="json", pretty=True) == body + b"\n"


def test_no_carriage_return_is_introduced(monkeypatch):
    """A ``\\n`` in the body stays one byte: no text-mode CRLF translation."""
    body = b'{"line":"a\nb"}'
    written = _written(monkeypatch, body)
    assert written == body + b"\n"
    assert b"\r" not in written


@pytest.mark.parametrize("output", ["json", "jsonl", "ndjson", "markdown", "csv"])
def test_every_non_pretty_mode_echoes_the_same_bytes(monkeypatch, output):
    """Only ``json --pretty`` transforms; every other mode is a byte-identical echo."""
    body = b'{"k":"v\xc3\xa9"}'
    assert _written(monkeypatch, body, output=output) == body + b"\n"


def test_an_existing_trailing_newline_is_not_doubled(monkeypatch):
    """A body already ending in ``\\n`` gains no second one."""
    body = b'{"a":1}\n'
    assert _written(monkeypatch, body) == body


def test_a_bufferless_stdout_is_refused_rather_than_mangled(monkeypatch):
    """A text-only sink cannot carry service bytes, so it is refused, never lossily decoded."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stdout", sink)
    with pytest.raises(AttributeError):
        write_body(b'{"raw":"\xff\xfe"}')
    assert sink.getvalue() == ""
