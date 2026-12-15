"""Usage-door and flag-honesty fixes for the CLI audit (#2322).

Every refusal names its remedy; unsupported flags never ride along silently.
"""

from __future__ import annotations

import httpx
import pytest

from crawlutron_cli.__main__ import EXIT_PROTOCOL, EXIT_SUCCESS, EXIT_USAGE, run_crawl
from tests.cli._contract_fixture import CONTRACT
from tests.cli._contract_fixture import client_for as _client

DEFAULT_URL = "http://127.0.0.1/page"


def _ok_handler(seen: list[httpx.Request]):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"request_id": "r1", "success": True, "results": []})

    return handle


def _ok_crawl(argv: list[str], seen: list[httpx.Request]) -> int:
    """Run the crawl door with a client that answers 200 and records requests."""
    with _client(_ok_handler(seen), CONTRACT) as client:
        return run_crawl(argv, client=client)


def _refusal_stderr(argv: list[str], capsys) -> str:
    """Run a usage refusal that never dials and return its stderr."""
    seen: list[httpx.Request] = []
    code = _ok_crawl(argv, seen)
    stderr = capsys.readouterr().err
    assert code == EXIT_USAGE, stderr
    assert seen == [], "the refusal happens before dialing"
    return stderr


def test_wait_with_trace_prints_trace_after_polled_result(capsys):
    """Mutant killed: honouring --trace only on the synchronous 200 arm."""
    seen: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(202, json={"request_id": "r1", "status": "accepted"})
        if request.url.path.endswith("/trace"):
            return httpx.Response(
                200, content=b'{"trace": true}', headers={"content-type": "application/json"}
            )
        return httpx.Response(200, json={"request_id": "r1", "success": True, "results": []})

    with _client(handle, CONTRACT) as client:
        code = run_crawl([DEFAULT_URL, "--wait", "--trace"], client=client)
    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS, captured.err
    assert captured.out.rstrip().endswith('{"trace": true}'), captured.out
    assert ("GET", "/v1/crawl/r1/trace") in seen, seen


@pytest.mark.parametrize("extra", [["--async"], ["--webhook", "https://hook.example"]])
def test_immediate_async_with_trace_refuses_by_name(capsys, extra):
    """Mutant killed: silently dropping --trace on the arm that returns before a result."""
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json={"request_id": "r1", "status": "accepted"})

    with _client(handle, CONTRACT) as client:
        code = run_crawl([DEFAULT_URL, *extra, "--trace"], client=client)
    stderr = capsys.readouterr().err
    assert code == EXIT_USAGE, stderr
    assert "--trace" in stderr and "--wait" in stderr, stderr
    assert seen == [], "the refusal happens before dialing"


@pytest.mark.parametrize("value", ["-1", "0", "nan", "inf"])
def test_a_non_positive_or_non_finite_poll_interval_is_a_usage_error(capsys, value):
    """Mutant killed: a non-positive poll interval reaching time.sleep or a busy loop."""
    seen: list[httpx.Request] = []
    code = _ok_crawl([DEFAULT_URL, "--wait", "--poll-interval", value], seen)
    stderr = capsys.readouterr().err
    assert code == EXIT_USAGE, stderr
    assert "--poll-interval" in stderr and "0.5" in stderr, stderr
    assert seen == []


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_a_non_finite_changed_since_is_a_usage_error(capsys, value):
    """Mutant killed: a non-finite epoch serialized into the crawl request."""
    seen: list[httpx.Request] = []
    code = _ok_crawl([DEFAULT_URL, f"--changed-since={value}"], seen)
    stderr = capsys.readouterr().err
    assert code == EXIT_USAGE, stderr
    assert "--changed-since" in stderr and "finite" in stderr, stderr
    assert seen == []


@pytest.mark.parametrize("base_url", ["notaurl", "http://", "ftp://example.com", "user:s3cret@host:bad"])
def test_a_malformed_base_url_is_refused_at_the_usage_door(capsys, base_url):
    """Mutant killed: httpx.URL accepting a hostless or non-http base URL past the usage door."""
    stderr = _refusal_stderr([DEFAULT_URL, "--base-url", base_url], capsys)
    assert "invalid base URL" in stderr and "http://127.0.0.1:8765" in stderr, stderr
    assert "s3cret" not in stderr, stderr


def test_a_valid_loopback_base_url_stays_quiet(capsys):
    """The stricter base URL door admits an ordinary loopback URL."""
    seen: list[httpx.Request] = []
    code = _ok_crawl([DEFAULT_URL, "--base-url", "http://127.0.0.1:8000"], seen)
    assert code == EXIT_SUCCESS, capsys.readouterr().err
    assert len(seen) == 1


@pytest.mark.parametrize("webhook", ["", "   "])
def test_a_blank_webhook_is_refused_by_name(capsys, webhook):
    """Mutant killed: an empty webhook silently dropped instead of refused."""
    stderr = _refusal_stderr([DEFAULT_URL, "--webhook", webhook], capsys)
    assert "--webhook" in stderr and "non-empty" in stderr, stderr


def test_a_unusable_accepted_body_on_stderr_is_masked(capsys):
    """Mutant killed: writing a 202 body carrying a credential to stderr unmasked."""
    raw = b'{"status":"accepted","note":"http://user:s3cret@example.com/x"}'
    with _client(lambda _request: httpx.Response(202, content=raw), CONTRACT) as client:
        code = run_crawl([DEFAULT_URL, "--wait"], client=client)
    stderr = capsys.readouterr().err
    assert code == EXIT_PROTOCOL, stderr
    assert "s3cret" not in stderr, stderr
    assert "[REDACTED]" in stderr, stderr


@pytest.mark.parametrize("base_url", ["\udcff", "http://\udcff"])
def test_a_surrogate_base_url_is_refused_at_the_usage_door(capsys, base_url):
    """Mutant killed: letting httpx.URL's UnicodeEncodeError escape main as a crash."""
    stderr = _refusal_stderr([DEFAULT_URL, "--base-url", base_url], capsys)
    assert "invalid base URL" in stderr and "http://127.0.0.1:8765" in stderr, stderr
    assert "internal error" not in stderr, stderr


@pytest.mark.parametrize("webhook", ["\udcff", "https://hook.example/\udcff"])
def test_a_non_utf8_webhook_is_refused_at_the_usage_door(capsys, webhook):
    """Mutant killed: a non-UTF-8 webhook becoming an exit-70 internal error."""
    stderr = _refusal_stderr([DEFAULT_URL, "--webhook", webhook], capsys)
    assert "--webhook" in stderr and "UTF-8" in stderr, stderr
    assert "internal error" not in stderr, stderr
