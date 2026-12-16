"""#1543 Wave 3: the app's stdio loop, entry point, and discovery knobs behave as one app.

The loop is scripted through real ``sys.stdin``/``sys.stdout`` streams, so the wire
shape a client sees is asserted, not a helper's return value.
"""

from __future__ import annotations

import io
import json
import runpy
import sys
from functools import partial
from typing import cast

import httpx
import pytest

from crawlutron.console import resolve_api_key, resolve_base_url
from crawlutron.deployment import DEFAULT_BASE_URL
from crawlutron.models.json_value import JsonValue
from crawlutron_mcp.constants import INTERNAL_ERROR, INVALID_REQUEST, MCP_PROTOCOL_VERSION, METHOD_NOT_FOUND
from crawlutron_mcp.registry import TOOLS_BY_NAME
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_mcp_app import __main__ as entry
from crawlutron_mcp_app.http_transport import HttpServiceTransport
from crawlutron_mcp_app.server import dispatch, serve
from crawlutron_sdk.wire import Endpoint


class _EchoTransport:
    """A transport that answers one canned result, so the loop needs no service."""

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return {"content": [], "structuredContent": {"tool": name, "arguments": arguments}, "isError": False}


def _scripted(monkeypatch: pytest.MonkeyPatch, script: str) -> io.StringIO:
    """Point the loop's stdin at ``script`` and return the stdout capture."""
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(script))
    monkeypatch.setattr(sys, "stdout", out)
    return out


#: The per-request ``_meta`` every request after the handshake carries (MCP 2026-07-28).
_CEREMONY: dict[str, JsonValue] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


async def _serve_script(monkeypatch, script: str) -> list[str]:
    out = _scripted(monkeypatch, script)
    assert await serve(_EchoTransport()) == 0
    return out.getvalue().splitlines()


async def test_the_loop_answers_every_non_empty_line_and_skips_blanks(monkeypatch) -> None:
    """One response per non-empty line: a valid call, a broken body, and EOF."""
    script = (
        '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", '
        '"params": {"name": "list_jobs", "arguments": {}, "_meta": {'
        '"io.modelcontextprotocol/protocolVersion": "2026-07-28", '
        '"io.modelcontextprotocol/clientCapabilities": {}}}}\n'
        "\n"
        "   \n"
        '{"jsonrpc": "2.0", "id": 2, \n'
        "[1, 2, 3]\n"
    )
    lines = await _serve_script(monkeypatch, script)
    assert len(lines) == 3
    assert '"id": 1' in lines[0]
    assert str(INVALID_REQUEST) in lines[1]
    assert str(INVALID_REQUEST) in lines[2]


async def test_the_loop_refuses_an_unparseable_body(monkeypatch) -> None:
    """A refused parse never reaches the transport: the error names the request."""
    out = _scripted(monkeypatch, "not json at all\n")
    assert await serve(_EchoTransport()) == 0
    response = out.getvalue().strip()
    body = cast("dict[str, JsonValue]", json.loads(response))
    assert str(INVALID_REQUEST) in response
    assert "Invalid JSON-RPC request" in response
    assert "id" in body, f"an undetectable id is reported as null, never dropped: {body}"
    assert body["id"] is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"jsonrpc": "2.0", "id": True, "method": "tools/list"}, INVALID_REQUEST),
        ({"jsonrpc": "2.0", "id": 3.5, "method": "tools/list"}, INVALID_REQUEST),
        (
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list", "params": {"_meta": _CEREMONY}},
            METHOD_NOT_FOUND,
        ),
        ({"jsonrpc": "2.0", "id": None, "method": "tools/list"}, INVALID_REQUEST),
    ],
)
async def test_dispatch_refuses_an_invalid_id_or_unknown_method(body, code) -> None:
    """Both refusals are protocol-level: no transport call, the code names the class."""
    response = await dispatch(cast("dict[str, JsonValue]", body), _EchoTransport())
    assert response is not None, "an id-bearing body always gets an answer"
    error = response["error"]
    assert isinstance(error, dict)
    assert error["code"] == code


async def test_dispatch_never_answers_a_notification() -> None:
    """An id-less body is a notification: JSON-RPC 2.0 §4.1 forbids a response."""
    notification = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}
    assert await dispatch(cast("dict[str, JsonValue]", notification), _EchoTransport()) is None


async def test_the_loop_writes_nothing_for_a_notification(monkeypatch) -> None:
    """A notification line followed by a request is exactly one response line."""
    script = (
        '{"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}\n'
        '{"jsonrpc": "2.0", "id": 7, "method": "tools/list"}\n'
    )
    lines = await _serve_script(monkeypatch, script)
    assert len(lines) == 1, f"a notification was answered: {lines}"
    assert '"id": 7' in lines[0]


def test_the_console_script_exits_three_on_an_unreachable_service(capsys) -> None:
    """The real entry point proves the service first: a dead address is exit 3."""
    assert entry.main(["--base-url", "http://127.0.0.1:1"]) == 3
    assert "http://127.0.0.1:1" in capsys.readouterr().err


def test_the_entry_point_serves_when_the_service_proves_reachable(monkeypatch) -> None:
    """A reachable, protocol-correct service reaches the loop, and EOF is a clean exit 0."""
    monkeypatch.setattr(entry, "HttpServiceTransport", _ReachableTransport)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert entry.main(["--base-url", "http://service"]) == 0


@pytest.mark.parametrize(
    ("versions", "tools", "needle"),
    [
        ((), (), "supportedVersions"),
        (("1999-01-01",), (), "1999-01-01"),
        ([MCP_PROTOCOL_VERSION], "admit", "control_job"),
    ],
)
def test_the_entry_point_refuses_a_service_that_skews_the_contract(
    monkeypatch, capsys, versions, tools, needle
) -> None:
    """A service speaking another protocol version or roster is a named startup refusal."""
    skewed = partial(_ReachableTransport, versions=versions, tools=tools)
    monkeypatch.setattr(entry, "HttpServiceTransport", skewed)
    assert entry.main(["--base-url", "http://service"]) == 3
    reported = capsys.readouterr().err
    assert "http://service" in reported
    assert needle in reported


def test_a_credential_bearing_base_url_is_masked_on_stderr(capsys) -> None:
    """The startup refusal masks userinfo in the address it names."""
    assert entry.main(["--base-url", "http://user:supersecret@127.0.0.1:1"]) == 3
    reported = capsys.readouterr().err
    assert "supersecret" not in reported
    assert "[REDACTED]" in reported


def test_a_credential_bearing_env_base_url_is_masked_on_stderr(monkeypatch, capsys) -> None:
    """The environment knob reaches the same masked refusal as the flag."""
    monkeypatch.setenv("CRAWLUTRON_BASE_URL", "http://user:supersecret@127.0.0.1:1")
    assert entry.main([]) == 3
    reported = capsys.readouterr().err
    assert "supersecret" not in reported
    assert "[REDACTED]" in reported


async def test_a_credential_bearing_service_address_is_masked_in_the_error_response() -> None:
    """An unreachable refusal's JSON-RPC text masks userinfo in the address it names."""
    transport = HttpServiceTransport(
        Endpoint("http://user:supersecret@service", transport=httpx.ASGITransport(app=_BrokenApp()))
    )
    try:
        response = await dispatch(_tool_call_body(7), transport)
    finally:
        await transport.aclose()
    assert response is not None
    error = response["error"]
    assert isinstance(error, dict)
    assert error["code"] == INTERNAL_ERROR
    assert "supersecret" not in str(error)
    assert "[REDACTED]" in str(error)


def test_the_module_entry_point_exits_three_without_a_service(monkeypatch, capsys) -> None:
    """``python -m crawlutron_mcp_app`` is the same verdict the console script gives."""
    monkeypatch.setattr(sys, "argv", ["crawlutron-mcp", "--base-url", "http://127.0.0.1:1"])
    sys.modules.pop("crawlutron_mcp_app.__main__", None)
    try:
        with pytest.raises(SystemExit) as exit_code:
            runpy.run_module("crawlutron_mcp_app.__main__", run_name="__main__")
    finally:
        sys.modules.pop("crawlutron_mcp_app.__main__", None)
    assert exit_code.value.code == 3
    assert "127.0.0.1:1" in capsys.readouterr().err


def test_the_knobs_resolve_flag_then_env_then_default(monkeypatch) -> None:
    """Resolution is total: the flag wins, env fills the gap, absence falls back."""
    monkeypatch.setenv("CRAWLUTRON_BASE_URL", "  http://env-service  ")
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "  env-key  ")
    assert resolve_base_url(DEFAULT_BASE_URL, "http://flag-service") == "http://flag-service"
    assert resolve_base_url(DEFAULT_BASE_URL) == "http://env-service"
    assert resolve_base_url(DEFAULT_BASE_URL, "   ") == "http://env-service"
    assert resolve_api_key() == "env-key"
    assert resolve_api_key(" flag-key ") == " flag-key "


def test_the_knobs_treat_an_empty_env_as_unset(monkeypatch) -> None:
    """An empty or whitespace-only knob is the shell's ``:-``: it falls back."""
    monkeypatch.setenv("CRAWLUTRON_BASE_URL", "   ")
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "")
    assert resolve_base_url(DEFAULT_BASE_URL) == resolve_base_url(DEFAULT_BASE_URL, None)
    assert resolve_api_key() is None


async def test_a_service_error_status_is_a_typed_refusal() -> None:
    """A 500 is unreachable-by-contract: the refusal names the address."""
    transport = HttpServiceTransport(
        Endpoint("http://service", transport=httpx.ASGITransport(app=_BrokenApp()))
    )
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            await transport.call_tool("list_jobs", {})
    finally:
        await transport.aclose()
    assert "http://service" in str(refusal.value)


async def test_an_answer_without_a_result_is_a_typed_refusal() -> None:
    """A body that is not a JSON-RPC result cannot be relayed: it is refused, not reshaped."""
    transport = HttpServiceTransport(
        Endpoint("http://service", transport=httpx.ASGITransport(app=_BrokenApp(body=True)))
    )
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            await transport.call_tool("list_jobs", {})
    finally:
        await transport.aclose()
    assert "no result" in str(refusal.value)


async def test_health_passes_on_200_and_refuses_anything_else() -> None:
    """Health is the same door the relay uses: 200 passes silently, else the refusal."""
    healthy = HttpServiceTransport(
        Endpoint("http://service", transport=httpx.ASGITransport(app=_BrokenApp(health=True)))
    )
    try:
        await healthy.health()
    finally:
        await healthy.aclose()
    broken = HttpServiceTransport(Endpoint("http://service", transport=httpx.ASGITransport(app=_BrokenApp())))
    try:
        with pytest.raises(ServiceRefusal) as refusal:
            await broken.health()
    finally:
        await broken.aclose()
    assert "GET /health answered 500" in str(refusal.value)


class _ReachableTransport:
    """The entry point's transport seam: healthy, and answering the startup contract."""

    def __init__(
        self,
        endpoint: Endpoint,
        *,
        versions: object = None,
        tools: object = None,
    ) -> None:
        self.base_url = endpoint.base_url
        self._versions = [MCP_PROTOCOL_VERSION] if versions is None else versions
        self._tools = [{"name": name} for name in sorted(TOOLS_BY_NAME)] if tools is None else tools

    async def health(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def discover(self) -> dict[str, JsonValue]:
        return {"supportedVersions": cast(JsonValue, self._versions)}

    async def list_tools(self) -> dict[str, JsonValue]:
        return {"tools": cast(JsonValue, self._tools)}

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return {"content": [], "structuredContent": {}, "isError": False}


class _BrokenApp:
    """A two-route ASGI stub: a 200 ``/health``, a 200 body, or a 500 for everything else."""

    def __init__(self, *, health: bool = False, body: bool = False) -> None:
        self._health = health
        self._body = body

    async def __call__(self, scope, receive, send) -> None:
        """Answer by path and mode; the payloads are the two refusal shapes."""
        if scope["path"] == "/health" and self._health:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"{}"})
            return
        if self._body:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b'{"jsonrpc": "2.0", "id": 1}'})
            return
        await send({"type": "http.response.start", "status": 500, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


def _tool_call_body(request_id: int) -> dict[str, JsonValue]:
    """One tools/call body, as the loop would decode it."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": "list_jobs", "arguments": {}, "_meta": _CEREMONY},
    }
