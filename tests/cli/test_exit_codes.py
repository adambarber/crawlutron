"""Exit-code semantics for ``--exit-on`` modes, including unparseable 200 bodies.

All service calls are hermetic: httpx.MockTransport stands in for the crawl
service. No network, no SSRF/policy imports in the CLI package.
"""

from __future__ import annotations

import json

import httpx
import pytest

from crawlutron_cli.__main__ import (
    EXIT_PARTIAL,
    EXIT_PROTOCOL,
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    main,
    run_crawl,
)
from crawlutron_cli.client import CrawlClient
from tests.cli._contract_fixture import CONTRACT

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
    client = CrawlClient(
        base_url="http://service.example", api_key=None, timeout=300.0, client=http_client, contract=CONTRACT
    )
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


def _traced_run(raw_body: bytes) -> tuple[int, list[str]]:
    """Submit a raw 200 body with ``--trace``; return the exit code and every trace URL asked for."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=raw_body, headers={"content-type": "application/json"})

    code = _run([DEFAULT_URL, "--trace"], _transport(handle))
    return code, [url for url in seen if "/trace" in url]


TRACE_BODIES_WITHOUT_A_USABLE_ID = (
    b'[{"a": 1}, 2]',
    b"42",
    b"null",
    b'"text"',
    b"true",
    b'{"request_id": null}',
    b'{"request_id": true}',
    b'{"request_id": []}',
    b'{"request_id": ""}',
)


@pytest.mark.parametrize("raw_body", TRACE_BODIES_WITHOUT_A_USABLE_ID)
def test_trace_on_a_completed_body_without_a_usable_id_never_crashes(raw_body, capsys):
    """A 200 body that is no envelope, or names no usable id, is a success with no trace.

    Killer mutant: ``_request_id`` taking the id off whatever parsed, so a list body
    raises AttributeError inside the trace door and the boundary reports exit 70.
    """
    code, traces = _traced_run(raw_body)
    stderr = capsys.readouterr().err
    assert (code, traces) == (EXIT_SUCCESS, [])
    assert "internal error" not in stderr
    assert "AttributeError" not in stderr


def test_trace_on_a_completed_body_with_an_id_prints_the_trace(capsys):
    """A usable request_id still fetches and prints the trace, so the guard is not a skip.

    Killer mutant: dropping the trace call, or releasing the parsed body before it is
    read, leaves the trace unfetched while the exit code still looks green.
    """
    crawl_body = b'{"request_id": "r7", "success": true, "results": []}'
    trace_body = b'{"strategies": []}'
    requested: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        body = trace_body if "/trace" in request.url.path else crawl_body
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    code = _run([DEFAULT_URL, "--trace"], _transport(handle))
    assert code == EXIT_SUCCESS
    assert requested[1] == "http://service.example/v1/crawl/r7/trace"
    assert trace_body.decode() in capsys.readouterr().out


def test_a_failed_trace_fetch_reports_its_own_exit_code(capsys):
    """A trace that refuses is reported as that refusal, not as the completed crawl's.

    Killer mutant: swallowing a non-200 trace response (returning the crawl's exit code)
    hides a service failure behind a success.
    """
    crawl_body = b'{"request_id": "r7", "success": true, "results": []}'

    def handle(request: httpx.Request) -> httpx.Response:
        if "/trace" in request.url.path:
            return httpx.Response(500, content=b'{"success": false}')
        return httpx.Response(200, content=crawl_body, headers={"content-type": "application/json"})

    code = _run([DEFAULT_URL, "--trace"], _transport(handle))
    captured = capsys.readouterr()
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert '"success": false' in captured.err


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


def test_exit_on_any_scalar_results_field_refuses_with_protocol():
    """A results field that is not a list is an unknown outcome, never a reported crash.

    Killer mutant: iterating ``results`` with no list guard raises TypeError on 42.
    """
    assert _exit_on_raw(b'{"success": true, "results": 42}', "any") == EXIT_PROTOCOL


def test_exit_on_any_absent_results_field_is_success():
    """An envelope with no results field has no failing result, so any-mode succeeds.

    Killer mutant: treating an absent results field as a protocol mismatch.
    """
    _exit_on_result({"request_id": "r1", "success": True}, "any", EXIT_SUCCESS)


def test_exit_protocol_is_next_free_code():
    assert EXIT_PROTOCOL == 4


def test_the_three_outcomes_carry_distinct_exit_codes():
    """Success, a transport failure and a text-only sink are three distinct codes.

    The literals are the contract: the help table documents them, and the sink code
    stays private so no caller grows a dependency on it.
    """
    assert (EXIT_SUCCESS, EXIT_SERVER_OR_TRANSPORT, 5) == (0, 3, 5)


def test_a_crash_never_borrows_the_partial_code():
    """A crash exits 70; EXIT_PARTIAL (1) means the SERVICE reported partial results."""

    def _boom(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("crash")

    code = _run([DEFAULT_URL], _transport(_boom))
    assert (EXIT_PARTIAL, code) == (1, 70)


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


def _accepted_then_polled(raw_body: bytes):
    """A 202 carrying ``raw_body`` at submit, then a completed 200 for any poll."""
    state = {"first": True}
    completed = json.dumps({"request_id": "r1", "success": True, "results": []}).encode()

    def handle(request: httpx.Request) -> httpx.Response:
        if state["first"]:
            state["first"] = False
            return httpx.Response(202, content=raw_body, headers={"content-type": "application/json"})
        return httpx.Response(200, content=completed, headers={"content-type": "application/json"})

    return _transport(handle)


UNUSABLE_ACCEPTED_BODIES = (
    b"not json",
    b"[]",
    b"null",
    b'{"status": "accepted"}',
    b'{"request_id": null, "status": "accepted"}',
    b'{"request_id": true}',
    b'{"request_id": []}',
)


@pytest.mark.parametrize("raw_body", UNUSABLE_ACCEPTED_BODIES)
def test_wait_refuses_an_unusable_accepted_body(raw_body, capsys):
    """A 202 with no usable request_id is a protocol refusal, never success."""
    code = _run([DEFAULT_URL, "--wait"], _accepted_then_polled(raw_body))
    assert code == EXIT_PROTOCOL
    assert raw_body.decode() in capsys.readouterr().err


def test_wait_polls_a_usable_accepted_body_and_returns_the_result(monkeypatch):
    """A 202 carrying a request_id still polls through to the completed 200."""
    monkeypatch.setattr("crawlutron_cli.__main__.time.sleep", lambda _seconds: None)
    accepted = json.dumps({"request_id": "r9"}).encode()
    code = _run([DEFAULT_URL, "--wait", "--poll-interval", "0.5"], _accepted_then_polled(accepted))
    assert code == EXIT_SUCCESS


def test_a_non_ascii_api_key_is_one_reported_line_not_a_crash(capsys):
    """A key no header can carry is exit 70 with one reported line, never a traceback."""
    code = run_crawl([DEFAULT_URL, "--key", "bäd-key"])
    assert code == 70
    stderr = capsys.readouterr().err
    assert len(stderr.splitlines()) == 1, stderr
    assert stderr.startswith("crawlutron: internal error:"), stderr


@pytest.mark.parametrize("argv", [["up", "--tag", "1.2.3"], ["service", "up", "--tag", "1.2.3"]])
def test_an_interrupt_at_the_up_door_is_130(monkeypatch, argv):
    """The up door reports an interrupt as the documented 130, never a traceback."""

    def interrupted(_argv: list[str]) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr("crawlutron_cli.__main__.run_up", interrupted)
    assert main(argv) == 130
