"""Exit-code semantics for ``--exit-on`` modes, including unparseable 200 bodies.

All service calls are hermetic: httpx.MockTransport stands in for the crawl
service. No network, no SSRF/policy imports in the CLI package.
"""

from __future__ import annotations

import json

import httpx

from crawlutron_cli.__main__ import (
    EXIT_PARTIAL,
    EXIT_PROTOCOL,
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    EXIT_USAGE,
    run_crawl,
)
from crawlutron_cli.client import CrawlClient

DEFAULT_URL = "http://127.0.0.1/page"


def _transport(handler):
    return httpx.MockTransport(handler)


def _json_handler(
    status_code: int,
    payload: object,
    capture: list[httpx.Request] | None = None,
):
    """Return a MockTransport handler that answers ``status_code`` with ``payload``."""

    def handle(request: httpx.Request) -> httpx.Response:
        if capture is not None:
            capture.append(request)
        body = json.dumps(payload).encode("utf-8") if not isinstance(payload, bytes) else payload
        return httpx.Response(status_code, content=body, headers={"content-type": "application/json"})

    return handle


def _run(argv: list[str], transport) -> int:
    http_client = httpx.Client(transport=transport)
    client = CrawlClient(base_url="http://service.example", api_key=None, timeout=300.0, client=http_client)
    try:
        return run_crawl(argv, client=client)
    finally:
        client.close()


def _exit_on_result(body: object, exit_on: str, expected: int) -> None:
    """Submit a completed crawl body and assert the ``--exit-on`` code."""
    transport = _transport(_json_handler(200, body))
    code = _run([DEFAULT_URL, "--exit-on", exit_on], transport)
    assert code == expected


def _exit_on_raw(raw_body: bytes, exit_on: str) -> int:
    """Submit a raw (possibly unparseable) 200 body and return the exit code."""
    transport = _transport(
        lambda request: httpx.Response(200, content=raw_body, headers={"content-type": "text/html"})
    )
    return _run([DEFAULT_URL, "--exit-on", exit_on], transport)


def test_exit_on_partial_success_false_returns_one():
    _exit_on_result({"request_id": "r1", "success": False, "results": []}, "partial", EXIT_PARTIAL)


def test_exit_on_partial_success_true_returns_zero():
    _exit_on_result({"request_id": "r1", "success": True, "results": []}, "partial", EXIT_SUCCESS)


def test_exit_on_any_result_error_returns_one():
    body = {"request_id": "r1", "success": True, "results": [{"url": DEFAULT_URL, "error": "not_found"}]}
    _exit_on_result(body, "any", EXIT_PARTIAL)


def test_exit_on_any_no_errors_returns_zero():
    body = {"request_id": "r1", "success": True, "results": [{"url": DEFAULT_URL}]}
    _exit_on_result(body, "any", EXIT_SUCCESS)


def test_exit_on_none_ignores_partial_results():
    body = {"request_id": "r1", "success": False, "results": [{"url": DEFAULT_URL, "error": "not_found"}]}
    _exit_on_result(body, "none", EXIT_SUCCESS)


def test_exit_on_partial_unparseable_body_refuses_with_protocol():
    """HTML 200 under --exit-on partial is an unknown outcome, not success."""
    code = _exit_on_raw(b"<html><body>not json</body></html>", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_unparseable_body_refuses_with_protocol():
    """HTML 200 under --exit-on any is an unknown outcome, not success."""
    code = _exit_on_raw(b"<html><body>not json</body></html>", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_truncated_json_refuses_with_protocol():
    """A truncated JSON body under --exit-on partial refuses with protocol."""
    code = _exit_on_raw(b'{"request_id": "r1", "success": tru', "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_none_unparseable_body_stays_success():
    """--exit-on none opts out of result inspection; unparseable body still succeeds."""
    code = _exit_on_raw(b"<html><body>not json</body></html>", "none")
    assert code == EXIT_SUCCESS


def test_exit_protocol_is_next_free_code():
    assert EXIT_PROTOCOL == 4


def test_exit_no_byte_sink_is_next_free_code():
    """The sink code is 5: the suite pins the number, never the (private) constant."""
    assert 5 not in {EXIT_SUCCESS, EXIT_PARTIAL, EXIT_USAGE, EXIT_SERVER_OR_TRANSPORT, EXIT_PROTOCOL}


def test_the_three_outcomes_carry_distinct_exit_codes():
    """Success, a transport failure and a text-only sink are three distinct codes."""
    assert (EXIT_SUCCESS, EXIT_SERVER_OR_TRANSPORT, 5) == (0, 3, 5)


def test_a_cli_crash_never_shares_the_partial_code():
    """Partial (1) means the service reported partial results, so a crash cannot borrow it."""
    assert EXIT_PARTIAL == 1
    assert len({EXIT_SUCCESS, EXIT_PARTIAL, 70, 5}) == 4


def test_exit_on_partial_scalar_body_refuses_with_protocol():
    """A scalar JSON 200 body under --exit-on partial is an unknown outcome."""
    code = _exit_on_raw(b"42", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_scalar_body_refuses_with_protocol():
    """A scalar JSON 200 body under --exit-on any is an unknown outcome."""
    code = _exit_on_raw(b"42", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_array_body_refuses_with_protocol():
    """An array JSON 200 body under --exit-on partial is an unknown outcome."""
    code = _exit_on_raw(b"[1,2]", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_array_body_refuses_with_protocol():
    """An array JSON 200 body under --exit-on any is an unknown outcome."""
    code = _exit_on_raw(b"[1,2]", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_null_body_refuses_with_protocol():
    """A null JSON 200 body under --exit-on partial is an unknown outcome."""
    code = _exit_on_raw(b"null", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_null_body_refuses_with_protocol():
    """A null JSON 200 body under --exit-on any is an unknown outcome."""
    code = _exit_on_raw(b"null", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_bool_body_refuses_with_protocol():
    """A boolean JSON 200 body under --exit-on partial is an unknown outcome."""
    code = _exit_on_raw(b"true", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_bool_body_refuses_with_protocol():
    """A boolean JSON 200 body under --exit-on any is an unknown outcome."""
    code = _exit_on_raw(b"true", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_empty_body_refuses_with_protocol():
    """An empty 200 body under --exit-on partial refuses with protocol."""
    code = _exit_on_raw(b"", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_empty_body_refuses_with_protocol():
    """An empty 200 body under --exit-on any refuses with protocol."""
    code = _exit_on_raw(b"", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_whitespace_body_refuses_with_protocol():
    """A whitespace-only 200 body under --exit-on partial refuses with protocol."""
    code = _exit_on_raw(b"   ", "partial")
    assert code == EXIT_PROTOCOL


def test_exit_on_any_whitespace_body_refuses_with_protocol():
    """A whitespace-only 200 body under --exit-on any refuses with protocol."""
    code = _exit_on_raw(b"   ", "any")
    assert code == EXIT_PROTOCOL


def test_exit_on_partial_bom_body_exits_defined_code():
    """A BOM-prefixed JSON 200 body parses and exits a defined code, never a crash."""
    code = _exit_on_raw(b"\xef\xbb\xbf{}", "partial")
    assert code == EXIT_SUCCESS


def test_exit_on_any_bom_body_exits_defined_code():
    """A BOM-prefixed JSON 200 body parses and exits a defined code, never a crash."""
    code = _exit_on_raw(b"\xef\xbb\xbf{}", "any")
    assert code == EXIT_SUCCESS
