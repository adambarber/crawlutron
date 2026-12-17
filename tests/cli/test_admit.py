"""``crawlutron admit``: thin facade over the discovered admission door."""

from __future__ import annotations

import io
import json
import sys

import httpx
import pytest

from crawlutron_cli.__main__ import (
    EXIT_PROTOCOL,
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    EXIT_USAGE,
    main,
)
from crawlutron_cli.admit import run_admit
from tests.cli._contract_fixture import (
    LINKS,
    WELL_KNOWN,
    discovery,
)
from tests.cli._contract_fixture import client_for as _client
from tests.cli._contract_fixture import dialed as _dials
from tests.cli._contract_fixture import recording as _recording

GOLDEN_TEXT = (
    '{"admitted":true,"classification":null,"canonical_url":"https://example.com/","checks":'
    '{"url":null,"host_policy":null,"egress":null,"robots":null},"check_states":'
    '{"url":"pass","host_policy":"pass","egress":"pass","robots":"not_run"}}\n'
)
URL = "https://example.com/"
ADMITTED = json.loads(GOLDEN_TEXT)
REFUSED = {
    "admitted": False,
    "classification": "invalid_url",
    "canonical_url": None,
    "checks": {"url": "invalid_url", "host_policy": None, "egress": None, "robots": None},
    "check_states": {
        "url": "refused:invalid_url",
        "host_policy": "not_run",
        "egress": "not_run",
        "robots": "not_run",
    },
}
BAD_200_BODIES = (
    b"<html>not json</html>",
    b"[]",
    b'{"admitted": "yes", "checks": {}}',
    b'{"admitted": true}',
    b'{"admitted": true, "checks": {"url": 1}}',
    b'{"admitted": true, "checks": {}, "classification": 7}',
    b'{"admitted": true, "checks": {}, "check_states": 5}',
    b'{"admitted": true, "checks": {}, "check_states": {"url": "maybe"}}',
    b'{"admitted": true, "checks": {}, "check_states": {"url": "refused:HOST_DENIED"}}',
    b'{"admitted": true, "checks": {}, "check_states": {"url": "pass\\n"}}',
    b'{"admitted": true, "checks": {}, "check_states": []}',
)


def _answer(body: object = ADMITTED, status: int = 200, record: list[httpx.Request] | None = None):
    def handle(request: httpx.Request) -> httpx.Response:
        if record is not None:
            record.append(request)
        return httpx.Response(status, json=body)

    return handle


def _run(
    argv: list[str],
    *,
    body: object = ADMITTED,
    status: int = 200,
    record: list[httpx.Request] | None = None,
) -> int:
    with _client(discovery(_answer(body, status, record))) as client:
        return run_admit(argv, client=client)


def _payload(record: list[httpx.Request]) -> object:
    return json.loads(record[0].content or b"{}")


def _run_handler(handler, *, well_known: object | None = None) -> int:
    with _client(discovery(handler, well_known=well_known)) as client:
        return run_admit([URL], client=client)


def test_golden_admit_verdict_is_printed_byte_for_byte(capsys):
    """The service's admit JSON reaches stdout unchanged on the discovered admit door."""
    record: list[httpx.Request] = []
    code = _run([URL], record=record)
    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == GOLDEN_TEXT
    assert captured.err == ""
    assert _dials(record) == [("POST", "/v1/admit")]
    assert _payload(record) == {"url": URL}


def test_verdict_without_check_states_is_still_printed(capsys):
    """A pre-check_states service omits the field; the verdict is still forwarded unchanged."""
    legacy = {key: value for key, value in ADMITTED.items() if key != "check_states"}
    code = _run([URL], body=legacy)
    out = capsys.readouterr().out
    assert code == EXIT_SUCCESS
    assert json.loads(out)["admitted"] is True


def test_a_bufferless_stdout_reports_one_line_and_exits_five(monkeypatch, capsys):
    """A 200 verdict echo on a text-only stdout is one stderr line and code 5, not a traceback."""
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    code = _run([URL])
    captured = capsys.readouterr()
    assert code == 5
    assert captured.out == ""
    assert captured.err == "crawlutron: cannot write service bytes: stdout has no byte buffer\n"


def test_refused_verdict_still_exits_zero(capsys):
    """A refused URL is an answer, not a failure: exit 0 with the verdict on stdout."""
    code = _run([URL], body=REFUSED)
    out = capsys.readouterr().out
    assert code == EXIT_SUCCESS
    assert json.loads(out)["admitted"] is False
    assert json.loads(out)["classification"] == "invalid_url"


def test_check_robots_flag_sends_the_wire_field(capsys):
    """--check-robots is the opt-in wire flag; absent it the payload carries only the URL."""
    record: list[httpx.Request] = []
    code = _run([URL, "--check-robots"], body=REFUSED, record=record)
    assert code == EXIT_SUCCESS
    assert json.loads(record[0].content or b"{}") == {"url": URL, "check_robots": True}
    capsys.readouterr()


def test_robots_spelling_is_refused_as_unknown(capsys):
    """The crawl policy's --robots is never silently reused for the admit opt-in."""
    with _client(discovery(_answer())) as client:
        code = run_admit([URL, "--robots"], client=client)
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert captured.out == ""
    assert "--robots" in captured.err


@pytest.mark.parametrize("token", ["ftp://example.com/file", "http://user:secret@example.com/x"])
def test_plain_string_urls_reach_the_service_unchanged(capsys, token):
    """Scheme and userinfo shapes are the service's verdicts, never local refusals."""
    record: list[httpx.Request] = []
    code = _run([token], body=REFUSED, record=record)
    assert code == EXIT_SUCCESS
    assert _payload(record) == {"url": token}
    assert capsys.readouterr().out


def test_service_4xx_maps_to_usage_exit(capsys):
    """A service 4xx envelope is echoed on stderr and exits 2."""
    envelope = {"code": "validation_error", "message": "bad", "details": {}}
    code = _run([URL], body=envelope, status=422)
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert "validation_error" in captured.err
    assert captured.out == ""


def test_service_5xx_maps_to_transport_exit(capsys):
    """A service 5xx envelope is echoed and exits 3."""
    envelope = {"code": "internal_error", "message": "boom", "details": {}}
    code = _run([URL], body=envelope, status=500)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "internal_error" in capsys.readouterr().err


def test_connect_refused_is_a_transport_exit(capsys):
    """An unreachable admit door exits 3 naming the service."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with _client(discovery(refuse)) as client:
        code = run_admit([URL], client=client)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "cannot reach crawl service" in capsys.readouterr().err


@pytest.mark.parametrize("raw", BAD_200_BODIES)
def test_malformed_200_exits_protocol(capsys, raw):
    """A 200 that is no admit verdict is a protocol error (4), never a verdict or a crash."""
    code = _run_handler(lambda _request: httpx.Response(200, content=raw))
    assert code == EXIT_PROTOCOL
    captured = capsys.readouterr()
    assert "malformed admit response" in captured.err
    assert captured.out == ""


def test_moved_advertised_admit_path_is_the_one_dialed(capsys):
    """The admit route is discovered, never a hardcoded /v1/admit literal."""
    moved = dict(WELL_KNOWN, links=dict(LINKS, admit="/v2/admit"))
    record: list[httpx.Request] = []
    code = _run_handler(_recording(record, _answer()), well_known=moved)
    assert code == EXIT_SUCCESS
    assert _dials(record) == [("POST", "/v2/admit")]
    capsys.readouterr()


def test_missing_advertised_admit_link_refuses_by_name(capsys):
    """A discovery record without the admit link is refused by name before any admit dial."""
    well_known = dict(WELL_KNOWN, links={key: value for key, value in LINKS.items() if key != "admit"})
    record: list[httpx.Request] = []
    code = _run_handler(_recording(record, _answer()), well_known=well_known)
    captured = capsys.readouterr()
    assert code == EXIT_PROTOCOL
    assert "does not advertise a rooted 'admit' link" in captured.err
    assert record == []


def test_invalid_base_url_is_a_usage_refusal(capsys):
    """A non-http(s) base URL is refused at the usage door before any dial."""
    code = _run([URL, "--base-url", "ftp://example.com"])
    captured = capsys.readouterr()
    assert code == EXIT_USAGE
    assert "invalid base URL" in captured.err


def test_admit_help_exits_zero(capsys):
    """--help prints the admit usage and exits 0."""
    assert run_admit(["--help"]) == EXIT_SUCCESS
    assert "usage:" in capsys.readouterr().out


def test_missing_url_is_a_usage_exit(capsys):
    """`crawlutron admit` with no URL is a usage error (2)."""
    assert run_admit([]) == EXIT_USAGE
    assert "usage:" in capsys.readouterr().err


def test_an_interrupt_is_130(capsys):
    """An interrupt maps to the documented 130, never a traceback."""

    def interrupted(_request: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt

    with _client(discovery(interrupted)) as client:
        assert run_admit([URL], client=client) == 130
    capsys.readouterr()


def test_an_unexpected_failure_reports_70_and_redacts(capsys):
    """An unexpected failure is one redacted line and code 70."""

    def crash(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom at http://alice:hunter2@127.0.0.1:9/?token=s3cret")

    with _client(discovery(crash)) as client:
        code = run_admit([URL], client=client)
    stderr = capsys.readouterr().err
    assert code == 70
    assert "crawlutron: internal error:" in stderr
    assert "hunter2" not in stderr and "s3cret" not in stderr
    assert stderr.count("\n") == 1, stderr


def test_main_admit_owns_its_client_from_flags(monkeypatch, capsys):
    """`main(["admit", ...])` builds and closes its own client with the resolved key."""
    import crawlutron_cli.client as client_module

    record: list[httpx.Request] = []
    handler = discovery(_recording(record, _answer()))
    real = client_module.httpx.Client

    def patched(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(client_module.httpx, "Client", patched)
    code = main(["admit", URL, "--key", "secret-key", "--base-url", "http://service.example"])
    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS, captured.err
    assert captured.out == GOLDEN_TEXT
    assert record[0].headers["x-api-key"] == "secret-key"
