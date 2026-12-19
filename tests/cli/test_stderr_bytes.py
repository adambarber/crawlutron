"""Error-envelope bytes reach stderr unchanged, exactly as stdout does.

A text-mode write re-encodes through the locale, so an invalid-UTF-8 body is
mangled to U+FFFD; the byte path is what must hold on the error stream too.
"""

from __future__ import annotations

import io
import sys

import httpx
import pytest

import crawlutron_cli.__main__ as cli
from crawlutron_cli.__main__ import (
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    EXIT_USAGE,
    main,
    run_crawl,
)
from crawlutron_cli.client import CrawlClient, CrawlClientError
from crawlutron_cli.output import write_bytes
from crawlutron_cli.preflight import unusable_accepted_report
from tests.cli._contract_fixture import CONTRACT

DEFAULT_URL = "http://127.0.0.1/page"

#: The documented exit-code table, pinned here as the CLI's contract: the numbers
#: the app actually exits with are pinned by the tests that observe each outcome.
DOCUMENTED_EXIT_CODES = frozenset({0, 1, 2, 3, 4, 5, 6, 70, 130})

EXIT_NO_BYTE_SINK = 5
EXIT_INTERNAL = 70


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


def _crash(request: httpx.Request) -> httpx.Response:
    """A transport that fails the way nothing in the CLI anticipated."""
    raise RuntimeError("boom at http://alice:hunter2@127.0.0.1:9/?token=s3cret")


def _crash_with_newlines(request: httpx.Request) -> httpx.Response:
    """A transport whose failure text tries to forge a second report line."""
    raise RuntimeError("first\nforged: crawl exited 0")


def _raise_client_error(request: httpx.Request) -> httpx.Response:
    """A transport that fails with an error message carrying a lone surrogate."""
    raise CrawlClientError("bad \ud800 name")


def _run_transport(
    transport: httpx.BaseTransport,
    argv: list[str] | None = None,
    base_url: str = "http://service.example",
) -> int:
    """Run the crawl command against a transport double (a mock, or one that raises)."""
    http_client = httpx.Client(transport=transport)
    client = CrawlClient(base_url=base_url, api_key=None, timeout=5.0, client=http_client, contract=CONTRACT)
    try:
        return run_crawl(list(argv or (DEFAULT_URL,)), client=client)
    finally:
        client.close()


def _run(argv: list[str], code: int, body: bytes) -> int:
    """Run the crawl command against one hermetic service response."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(code, content=body, headers={"content-type": "application/json"})
    )
    return _run_transport(transport, argv)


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


def test_a_service_error_body_naming_a_credential_url_is_redacted(monkeypatch):
    """A service body quoting an operator URL must not print its credential."""
    body = b'{"error":"cannot reach http://alice:hunter2@127.0.0.1:9/?token=s3cret"}'
    code, written = _error_exit_bytes(monkeypatch, 400, body)
    assert code == EXIT_USAGE
    assert b"hunter2" not in written
    assert b"s3cret" not in written
    assert b"[REDACTED]@127.0.0.1:9" in written


def test_a_service_error_body_naming_schemeless_userinfo_is_masked(monkeypatch):
    """A body quoting a bare authority (no scheme, no URL span) must mask it too."""
    body = b'{"error":"cannot reach user:hunter2@host:9"}'
    _, written = _error_exit_bytes(monkeypatch, 400, body)
    assert b"hunter2" not in written
    assert b"[REDACTED]@host:9" in written


def test_a_service_error_body_keeps_every_non_url_byte(monkeypatch):
    """Redacting a URL span leaves a non-ASCII and an invalid byte untouched."""
    body = b'{"error":"caf\xc3\xa9 \xff http://alice:hunter2@h/?q=1"}'
    _, written = _error_exit_bytes(monkeypatch, 400, body)
    assert b"caf\xc3\xa9 \xff " in written
    assert b"hunter2" not in written


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            b'{"error":"notaurl?token%zz=CANARY"}',
            b'{"error":"notaurl?token%zz=[REDACTED]"}\n',
        ),
        (
            b'{"error":"notaurl?session%zz=CANARY"}',
            b'{"error":"notaurl?session%zz=[REDACTED]"}\n',
        ),
        (b'{"error":"notaurl?code=CANARY"}', b'{"error":"notaurl?code=[REDACTED]"}\n'),
        (b'{"error":"token=SECRETVAL"}', b'{"error":"token=[REDACTED]"}\n'),
        (
            b'{"error":"notaurl?token=ab\'cd"}',
            b'{"error":"notaurl?token=[REDACTED]"}\n',
        ),
        (
            b'{"error":"https://ok.example/p?q=hello&page=2&zipcode=90210#frag"}',
            b'{"error":"https://ok.example/p?q=hello&page=2&zipcode=[REDACTED]"}\n',
        ),
        (
            b'{"error":"https://ok.example/p?q=hello&page=2#frag"}',
            b'{"error":"https://ok.example/p?q=hello&page=2"}\n',
        ),
        (
            b'{"error":"cannot reach user:hunter2@host"}',
            b'{"error":"cannot reach [REDACTED]@host"}\n',
        ),
    ],
)
def test_echo_status_masks_query_secrets_and_pins_exact_bytes(monkeypatch, body, expected):
    """Kills mutants: unnormalized malformed names, code vocabulary, tails, fragment loss."""
    code, written = _error_exit_bytes(monkeypatch, 400, body)
    assert code == EXIT_USAGE
    assert written == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            b'{"url":"notaurl?token%zz=CANARY"}',
            b'{"url":"notaurl?token%zz=[REDACTED]"}',
        ),
        (b'{"url":"notaurl?code=CANARY"}', b'{"url":"notaurl?code=[REDACTED]"}'),
        (
            b'{"url":"notaurl?session%zz=CANARY"}',
            b'{"url":"notaurl?session%zz=[REDACTED]"}',
        ),
        (
            b'{"url":"notaurl?q=hello&page=2&zipcode=90210#frag"}',
            b'{"url":"notaurl?q=hello&page=2&zipcode=[REDACTED]#frag"}',
        ),
        (b'{"url":"notaurl?q=hello&page=2#frag"}', b'{"url":"notaurl?q=hello&page=2#frag"}'),
    ],
)
def test_unusable_accepted_report_masks_and_pins_exact_bytes(body, expected):
    """Kills mutant: the accepted-body report has its own display composition."""
    assert unusable_accepted_report(body) == expected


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


def test_an_empty_error_body_writes_no_bytes_to_stderr(monkeypatch):
    """An empty 4xx body is zero bytes on stderr, exactly as an empty 200 body is on stdout."""
    raw = _ascii_stream(monkeypatch, "stderr")
    exit_code = _run([DEFAULT_URL], 400, b"")
    sys.stderr.flush()
    assert exit_code == EXIT_USAGE
    assert raw.getvalue() == b""


def test_the_bufferless_diagnostic_sink_masks_query_secrets_exactly():
    """Kills mutant: the sink line must keep a visible shared sanitizer before writing."""
    sink = io.StringIO()
    write_bytes(sink, b"notaurl?token=CANARY&q=hello", diagnostic=True)
    assert sink.getvalue() == "notaurl?token=[REDACTED]&q=hello\n"


def test_a_bufferless_stderr_receives_the_envelope_as_escaped_text(monkeypatch):
    """A text-only stderr still carries the envelope -- escaped, never a traceback."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    code = _run([DEFAULT_URL], 500, b'{"error":"\xff\xfe"}')
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert sink.getvalue() == '{"error":"\\xff\\xfe"}\n'


def test_a_bufferless_stdout_reports_one_line_and_exits_five(monkeypatch):
    """A 200 body echo on a text-only stdout is one stderr line and code 5, not a traceback."""
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    raw = _ascii_stream(monkeypatch, "stderr")
    code = _run([DEFAULT_URL], 200, b'{"request_id":"r1"}')
    sys.stderr.flush()
    assert code == EXIT_NO_BYTE_SINK == 5
    assert raw.getvalue() == b"crawlutron: cannot write service bytes: stdout has no byte buffer\n"


def test_a_bufferless_stderr_reports_a_transport_failure_in_one_line(monkeypatch):
    """An unreachable service on a text-only stderr is one line, same exit code."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    assert _run_transport(httpx.MockTransport(_unreachable)) == EXIT_SERVER_OR_TRANSPORT
    assert sink.getvalue() == "cannot reach crawl service at http://service.example: unreachable\n"


def test_a_transport_error_naming_a_credential_url_is_redacted(monkeypatch):
    """The service URL is operator input, so its userinfo and secret query values are masked."""
    raw = _strict_ascii_stream(monkeypatch, "stderr")
    base_url = "http://alice:hunter2@127.0.0.1:9/?token=s3cret"
    code = _run_transport(httpx.MockTransport(_unreachable), base_url=base_url)
    sys.stderr.flush()
    written = raw.getvalue().decode("ascii")
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "hunter2" not in written and "s3cret" not in written, written
    assert written == (
        "cannot reach crawl service at http://[REDACTED]@127.0.0.1:9/?token=[REDACTED]: unreachable\n"
    )


def test_a_transport_error_naming_a_non_ascii_url_never_raises(monkeypatch):
    """An unreachable non-ASCII service URL exits, naming it, with no encode raise."""
    raw = _strict_ascii_stream(monkeypatch, "stderr")
    base_url = "http://ex\u00e4mple.test"
    assert _run_transport(httpx.MockTransport(_unreachable), base_url=base_url) == EXIT_SERVER_OR_TRANSPORT
    sys.stderr.flush()
    assert raw.getvalue().decode("utf-8") == f"cannot reach crawl service at {base_url}: unreachable\n"


def test_a_client_error_naming_a_lone_surrogate_is_escaped_not_raised(monkeypatch):
    """An error string that cannot encode to UTF-8 is escaped, never allowed to raise."""
    raw = _ascii_stream(monkeypatch, "stderr")
    assert _run_transport(httpx.MockTransport(_raise_client_error)) == EXIT_SERVER_OR_TRANSPORT
    sys.stderr.flush()
    assert raw.getvalue() == b"bad \\ud800 name\n"


def test_a_200_response_writes_nothing_to_stderr(monkeypatch):
    """A successful response has no error surface: stderr stays empty."""
    stderr_raw = _ascii_stream(monkeypatch, "stderr")
    _ascii_stream(monkeypatch, "stdout")
    assert _run([DEFAULT_URL], 200, b'{"request_id":"r1"}') == EXIT_SUCCESS
    sys.stderr.flush()
    assert stderr_raw.getvalue() == b""


def test_a_closed_error_stream_still_returns_the_service_refusal_code(monkeypatch):
    """A closed stderr cannot carry the envelope, but a 4xx must still exit usage, never 1."""
    sink = io.StringIO()
    sink.close()
    monkeypatch.setattr(sys, "stderr", sink)
    assert _run([DEFAULT_URL], 403, b'{"error":"forbidden"}') == EXIT_USAGE


def test_a_closed_error_stream_still_reports_an_internal_failure(monkeypatch):
    """A closed stderr must not turn the one-line crash report into a crash that exits 1."""
    sink = io.StringIO()
    sink.close()
    monkeypatch.setattr(sys, "stderr", sink)
    assert _run_transport(httpx.MockTransport(_crash)) == EXIT_INTERNAL


def test_a_closed_error_stream_still_returns_usage_when_no_arguments_are_given(monkeypatch):
    """The help table is a report too: a closed stderr keeps the usage code, never a raise."""
    sink = io.StringIO()
    sink.close()
    monkeypatch.setattr(sys, "stderr", sink)
    assert main([]) == EXIT_USAGE


def test_an_unexpected_failure_exits_internal_and_never_borrows_partial(monkeypatch):
    """A crash is one redacted line and code 70; partial (1) means the SERVICE was partial."""
    raw = _strict_ascii_stream(monkeypatch, "stderr")
    assert _run_transport(httpx.MockTransport(_crash)) == EXIT_INTERNAL == 70
    sys.stderr.flush()
    written = raw.getvalue().decode("ascii")
    assert written.startswith("crawlutron: internal error: RuntimeError: "), written
    assert "[REDACTED]" in written, written
    assert "hunter2" not in written and "s3cret" not in written, written
    assert "Traceback" not in written
    assert written.count("\n") == 1, written


def test_a_crash_message_with_newlines_still_reports_one_line(monkeypatch):
    """A how-to-fix hint smuggled through a failure message cannot forge a second line."""
    raw = _ascii_stream(monkeypatch, "stderr")
    assert _run_transport(httpx.MockTransport(_crash_with_newlines)) == EXIT_INTERNAL
    sys.stderr.flush()
    written = raw.getvalue().decode("utf-8")
    assert written.count("\n") == 1, written
    assert "\\nforged" in written, written


def test_the_help_text_is_pinned_word_for_word_on_the_error_stream(monkeypatch):
    """No-argv prints the usage and the exit table to stderr; a wording change reds here."""
    raw = _strict_ascii_stream(monkeypatch, "stderr")
    assert main([]) == EXIT_USAGE
    sys.stderr.flush()
    assert raw.getvalue() == (
        b"usage: crawlutron <url> [options]\n"
        b"       crawlutron crawl <url> [options]\n"
        b"       crawlutron admit <url> [--check-robots] [--key KEY] [--base-url URL]\n"
        b"       crawlutron up --image IMAGE --tag TAG [--no-docker] [--build]\n"
        b"       crawlutron service up --image IMAGE --tag TAG\n"
        b"       crawlutron mcp [--base-url URL] [--api-key KEY]\n"
        b"       crawlutron audit --json\n"
        b"A bare first token that parses as a URL (scheme or host.tld shape) crawls;\n"
        b"anything else is a usage error.\n"
        b"exit codes: 0 success, 1 partial results, 2 bad flags or a request the\n"
        b"       service rejected (4xx), 3 service refused or unreachable, 4 protocol,\n"
        b"       5 stdout cannot\n"
        b"       carry service bytes, 6 audit configuration FAIL, 70 internal error,\n"
        b"       130 interrupted\n"
    )


def test_the_help_text_survives_a_text_only_error_sink(monkeypatch):
    """A text-only error sink still receives the help: the door escapes, never refuses."""
    sink = io.StringIO()
    monkeypatch.setattr(sys, "stderr", sink)
    assert main([]) == EXIT_USAGE
    assert sink.getvalue().startswith("usage: crawlutron <url> [options]\n")


def _digit_tokens(raw: bytes) -> set[int]:
    """Whole-number tokens bounded by non-word bytes, without regex matching."""
    printed: set[int] = set()
    digits = bytearray()
    valid = False
    previous_is_word = False
    for byte in raw + b" ":
        is_digit = 48 <= byte <= 57
        is_word = is_digit or 65 <= byte <= 90 or 97 <= byte <= 122 or byte == 95
        if is_digit:
            if not digits:
                valid = not previous_is_word
            digits.append(byte)
        else:
            if digits:
                if valid and not is_word:
                    printed.add(int(digits))
                digits.clear()
                valid = False
        previous_is_word = is_word
    return printed


def test_the_help_table_names_every_documented_exit_code(monkeypatch):
    """The printed table must name every code in the contract, and no code outside it."""
    raw = _strict_ascii_stream(monkeypatch, "stderr")
    assert main([]) == EXIT_USAGE
    sys.stderr.flush()
    printed = _digit_tokens(raw.getvalue())
    assert printed == DOCUMENTED_EXIT_CODES, printed


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"a1", set()),
        (b"x12 y", set()),
        (b"1_2", set()),
        (b"a1 x12 y 1_2 42 007", {42, 7}),
        (b"12-a 0", {12, 0}),
    ],
)
def test_digit_tokens_require_word_boundaries(raw, expected):
    """Kills mutant: accepting a digit run after a word char or inside 1_2."""
    assert _digit_tokens(raw) == expected


def test_the_public_surface_keeps_these_two_names_private():
    """Ratchet row: a public sink code or error class here raises the walked surface."""
    leaked = sorted(vars(cli).keys() & {"EXIT_NO_BYTE_SINK", "BufferlessSinkError"})
    assert leaked == [], f"public surface names appeared: {leaked}"
