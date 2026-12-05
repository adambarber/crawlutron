"""Error-envelope bytes reach stderr unchanged, exactly as stdout does.

A text-mode write re-encodes through the locale, so an invalid-UTF-8 body is
mangled to U+FFFD; the byte path is what must hold on the error stream too.
"""

from __future__ import annotations

import io
import sys

import httpx
import pytest

from crawlutron_cli.__main__ import (
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    EXIT_USAGE,
    run_crawl,
)
from crawlutron_cli.client import CrawlClient, CrawlClientError

DEFAULT_URL = "http://127.0.0.1/page"


def _ascii_stream(monkeypatch, name: str) -> io.BytesIO:
    """Replace ``sys.<name>`` with an ASCII-locale stream; return its raw buffer."""
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii", errors="backslashreplace", newline=None)
    monkeypatch.setattr(sys, name, stream)
    return raw


def _strict_ascii_stream(monkeypatch, name: str) -> io.BytesIO:
    """Replace ``sys.<name>`` with a strict ASCII-locale stream; return its raw buffer."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, name, io.TextIOWrapper(raw, encoding="ascii", newline=None))
    return raw


def _unreachable(request: httpx.Request) -> httpx.Response:
    """A transport that always refuses, as an unreachable service does."""
    raise httpx.ConnectError("unreachable", request=request)


def _raise_client_error(request: httpx.Request) -> httpx.Response:
    """A transport that fails with an error message carrying a lone surrogate."""
    raise CrawlClientError("bad \ud800 name")


def _run(argv: list[str], code: int, body: bytes) -> int:
    """Run the crawl command against one hermetic service response."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(code, content=body, headers={"content-type": "application/json"})
    )
    http_client = httpx.Client(transport=transport)
    client = CrawlClient(base_url="http://service.example", api_key=None, timeout=300.0, client=http_client)
    try:
        return run_crawl(argv, client=client)
    finally:
        client.close()


def _error_exit_bytes(monkeypatch, code: int, body: bytes) -> tuple[int, bytes]:
    """Drive the error path for one response; return its exit code and stderr bytes."""
    raw = _ascii_stream(monkeypatch, "stderr")
    exit_code = _run([DEFAULT_URL], code, body)
    sys.stderr.flush()
    return exit_code, raw.getvalue()


def test_non_utf8_client_error_body_is_written_verbatim(monkeypatch):
    """A 4xx body carrying invalid UTF-8 is echoed byte-for-byte, not mangled."""
    body = b'{"error":"\xff\xfe"}'
    code, written = _error_exit_bytes(monkeypatch, 400, body)
    assert code == EXIT_USAGE
    assert written == body + b"\n"


def test_non_utf8_server_error_body_is_written_verbatim(monkeypatch):
    """A 5xx body carrying invalid UTF-8 is echoed byte-for-byte, not mangled."""
    body = b'{"error":"\xff\xfe"}'
    code, written = _error_exit_bytes(monkeypatch, 500, body)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert written == body + b"\n"


def test_ascii_error_body_prints_once_with_one_newline(monkeypatch):
    """A plain ASCII envelope prints exactly once with a single trailing newline."""
    body = b'{"error":"bad input"}'
    _, written = _error_exit_bytes(monkeypatch, 422, body)
    assert written == body + b"\n"


def test_an_error_body_already_ending_in_a_newline_gains_none(monkeypatch):
    """A service envelope that already ends in a newline is not given a second one."""
    body = b'{"error":"bad input"}\n'
    _, written = _error_exit_bytes(monkeypatch, 422, body)
    assert written == body


def test_a_bufferless_stderr_is_refused_rather_than_mangled(monkeypatch):
    """A text-only stderr cannot carry service bytes, so it is refused, never lossily decoded."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    with pytest.raises(AttributeError, match="byte buffer"):
        _run([DEFAULT_URL], 500, b'{"error":"\xff\xfe"}')
    assert sink.getvalue() == ""


def test_a_transport_error_naming_a_non_ascii_url_never_raises(monkeypatch):
    """An unreachable non-ASCII service URL exits, naming it, with no encode raise."""
    raw = _strict_ascii_stream(monkeypatch, "stderr")
    base_url = "http://ex\u00e4mple.test"
    http_client = httpx.Client(transport=httpx.MockTransport(_unreachable))
    client = CrawlClient(base_url=base_url, api_key=None, timeout=5.0, client=http_client)
    try:
        code = run_crawl([DEFAULT_URL], client=client)
    finally:
        client.close()
    sys.stderr.flush()
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert raw.getvalue().decode("utf-8") == f"cannot reach crawl service at {base_url}: unreachable\n"


def test_a_client_error_naming_a_lone_surrogate_is_escaped_not_raised(monkeypatch):
    """An error string that cannot encode to UTF-8 is escaped, never allowed to raise."""
    raw = _ascii_stream(monkeypatch, "stderr")
    http_client = httpx.Client(transport=httpx.MockTransport(_raise_client_error))
    client = CrawlClient(base_url="http://service.example", api_key=None, timeout=5.0, client=http_client)
    try:
        code = run_crawl([DEFAULT_URL], client=client)
    finally:
        client.close()
    sys.stderr.flush()
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert raw.getvalue() == b"bad \\ud800 name\n"


def test_a_200_response_writes_nothing_to_stderr(monkeypatch):
    """A successful response has no error surface: stderr stays empty."""
    stderr_raw = _ascii_stream(monkeypatch, "stderr")
    _ascii_stream(monkeypatch, "stdout")
    assert _run([DEFAULT_URL], 200, b'{"request_id":"r1"}') == EXIT_SUCCESS
    sys.stderr.flush()
    assert stderr_raw.getvalue() == b""
