"""``write_bytes`` echoes service bytes unchanged: stdout is written as bytes.
A text-mode write re-encodes through the locale, so invalid UTF-8 is mangled,
an ASCII locale raises, and Windows translates newlines -- each is pinned here.
"""

from __future__ import annotations

import io
import json
import os
import sys

import pytest

from crawlutron_cli.output import write_bytes


def _ascii_stdout(monkeypatch):
    """Replace stdout with an ASCII-locale text stream; return its raw buffer."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii", newline=None)
    monkeypatch.setattr(sys, "stdout", stream)
    return raw


def _written(monkeypatch, body: bytes, output: str = "json", pretty: bool = False) -> bytes:
    """Run ``write_bytes`` against an ASCII-locale stream and return the raw bytes."""
    raw = _ascii_stdout(monkeypatch)
    write_bytes(sys.stdout, body, output=output, pretty=pretty)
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


def test_pretty_keeps_non_ascii_characters_as_utf8_bytes(monkeypatch):
    """``--pretty`` re-indents without escaping: ``café`` stays UTF-8, never ``caf\\\\u00e9``."""
    body = json.dumps({"name": "café"}, ensure_ascii=False).encode("utf-8")
    assert b"\xc3\xa9" in body, "the fixture must carry a non-ASCII byte or the escape rule is never reached"
    assert _written(monkeypatch, body, output="json", pretty=True) == b'{\n  "name": "caf\xc3\xa9"\n}\n'


def test_invalid_json_with_pretty_falls_back_to_raw_bytes(monkeypatch):
    """A body that is not JSON is echoed raw under ``--pretty``, never replaced."""
    body = b"<html>not json \xff</html>"
    assert _written(monkeypatch, body, output="json", pretty=True) == body + b"\n"


@pytest.mark.parametrize("output", ["json", "jsonl", "ndjson", "markdown", "csv"])
def test_every_non_pretty_mode_echoes_the_same_bytes(monkeypatch, output):
    """Only ``json --pretty`` transforms; every other mode is a byte-identical echo."""
    body = b'{"k":"v\xc3\xa9"}'
    assert _written(monkeypatch, body, output=output) == body + b"\n"


def test_an_existing_trailing_newline_is_not_doubled(monkeypatch):
    """A body already ending in ``\\n`` gains no second one."""
    body = b'{"a":1}\n'
    assert _written(monkeypatch, body) == body


def test_a_doubled_newline_from_the_service_is_preserved(monkeypatch):
    """The door appends at most one newline and never strips, so ``a\\n\\n`` round-trips."""
    body = b"a\n\n"
    assert _written(monkeypatch, body) == body


def test_an_empty_body_writes_no_bytes_at_all(monkeypatch):
    """An empty service body is zero bytes out: no invented newline for an empty response."""
    assert _written(monkeypatch, b"") == b""


def test_a_bufferless_stdout_is_refused_by_name_rather_than_mangled(monkeypatch):
    """A text-only sink cannot carry service bytes: refused by name, never decoded lossily."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stdout", sink)
    with pytest.raises(RuntimeError, match="byte buffer"):
        write_bytes(sys.stdout, b'{"raw":"\xff\xfe"}')
    assert sink.getvalue() == ""


def test_a_bufferless_stdout_still_carries_a_diagnostic_as_escaped_text(monkeypatch):
    """A report on a text-only sink is escaped UTF-8, never a refused write or ``ascii``."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stdout", sink)
    write_bytes(sys.stdout, "café".encode(), diagnostic=True)
    assert sink.getvalue() == "café\n"


def test_a_bufferless_stdout_escapes_bytes_it_cannot_decode(monkeypatch):
    """Invalid UTF-8 on a text-only report sink is escaped byte-by-byte, not replaced."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stdout", sink)
    write_bytes(sys.stdout, b"\xff\xfe", diagnostic=True)
    assert sink.getvalue() == "\\xff\\xfe\n"


class _FdOnlySink(io.TextIOBase):
    """A stream that has a file descriptor but no byte buffer, as some wrappers are."""

    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor
        self.text_writes: list[str] = []

    def fileno(self) -> int:
        return self._descriptor

    def write(self, text: str, /) -> int:
        self.text_writes.append(text)
        return len(text)


def _pipe_sink() -> tuple[int, _FdOnlySink]:
    """A descriptor-only sink writing to a pipe, plus that pipe's read end."""
    read_fd, write_fd = os.pipe()
    return read_fd, _FdOnlySink(write_fd)


def test_a_descriptor_only_sink_receives_the_bytes_through_os_write():
    """A sink with a descriptor but no buffer still gets verbatim bytes, never text."""
    read_fd, sink = _pipe_sink()
    try:
        write_bytes(sink, b'{"a":1}')
        assert os.read(read_fd, 64) == b'{"a":1}\n'
        assert sink.text_writes == []
    finally:
        os.close(read_fd)
        os.close(sink.fileno())


def test_a_descriptor_only_sink_keeps_a_diagnostic_as_bytes():
    """The descriptor path is the same for a report: bytes, not an escaped re-encode."""
    read_fd, sink = _pipe_sink()
    try:
        write_bytes(sink, "café \u00ff".encode(), diagnostic=True)
        assert os.read(read_fd, 64) == "café \u00ff".encode() + b"\n"
        assert sink.text_writes == []
    finally:
        os.close(read_fd)
        os.close(sink.fileno())


def test_a_crlf_body_round_trips_byte_exact(monkeypatch):
    """A body ending in ``\\r\\n`` already ends in a newline: ``_framed`` adds none."""
    body = b'{"a":1}\r\n'
    assert _written(monkeypatch, body) == body


def test_a_bare_cr_payload_gains_a_newline(monkeypatch):
    """``_framed`` tests only for ``\\n``, so a bare ``\\r`` tail becomes ``\\r\\n``.

    This pins today's behavior (a lone carriage return is not a line ending to
    ``_framed``); a change to treat ``\\r`` as one must red here on purpose.
    """
    assert _written(monkeypatch, b"line\r") == b"line\r\n"
