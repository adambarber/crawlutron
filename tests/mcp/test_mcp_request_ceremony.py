"""The MCP request ceremony: per-request ``_meta``, the list cursor, and the tool result shape.

The stdio app must enforce the same ``_meta`` contract as the HTTP door, and an error
result must never carry structured content that contradicts the tool's output schema.
"""

from __future__ import annotations

from crawlutron.config.settings import CrawlerSettings
from crawlutron.models.json_value import JsonValue
from tests._mcp_wire_helpers import (
    _META,
    _PROTOCOL_VERSION,
    _body,
    _error_code,
    _library_door,
    _meta,
    _result_of,
    _stdio_exchange,
)


def _settings() -> CrawlerSettings:
    """The library's settings for a tool that needs no store: ``admit``."""
    return CrawlerSettings.from_mapping({})


async def _call_admit(arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """One ``admit`` call at the library door, returned as its result object."""
    status, payload = await _library_door(
        "tools/call",
        {**{"name": "admit", "arguments": arguments}, "_meta": {**_META}},
        name="admit",
        settings=_settings(),
    )
    assert status == 200, payload
    return _result_of(payload)


async def test_the_library_error_result_carries_no_structured_content() -> None:
    """Kills a shared shaping block: an ``isError`` result must not carry structured content.

    Mutant: adding ``structuredContent`` for every result makes the error envelope
    claim a success schema, and this row reds by its presence alone.
    """
    refused = await _call_admit({})
    assert refused["isError"] is True, "admit without a url answers its own validation error"
    assert "structuredContent" not in refused, f"an error result must not carry structured content: {refused}"


async def test_the_library_success_result_still_carries_structured_content() -> None:
    """Kills dropping structured content everywhere: a success keeps it.

    Mutant: returning ``structured=None`` for every result leaves ``admit`` success
    with no ``structuredContent``, and this row reds on the missing member.
    """
    admitted = await _call_admit({"url": "https://example.com/"})
    assert admitted["isError"] is False, admitted
    structured = admitted["structuredContent"]
    assert isinstance(structured, dict), structured
    assert structured["admitted"] is True, structured


async def test_the_stdio_app_refuses_a_request_without_the_per_request_meta(monkeypatch) -> None:
    """Kills an app that skips the ceremony: a missing ``_meta`` is a -32602, not a result.

    Mutant: deleting the app's meta check answers ping with ``{}`` here instead of
    refusing the request, and this row reds on the missing error envelope.
    """
    responses, _ = await _stdio_exchange(monkeypatch, [_body("ping", params={})])
    assert len(responses) == 1
    assert _error_code(responses[0]) == -32602, responses[0]


async def test_the_stdio_app_refuses_a_request_naming_an_unsupported_meta_version(monkeypatch) -> None:
    """Kills a version-agnostic app: a ``_meta`` version we do not speak is a -32022.

    Mutant: checking only that ``_meta`` is present answers ping normally for a
    1999 version, and this row reds on the missing -32022 refusal.
    """
    params: dict[str, JsonValue] = {"_meta": _meta("1999-01-01")}
    responses, _ = await _stdio_exchange(monkeypatch, [_body("ping", params=params)])
    assert len(responses) == 1
    assert _error_code(responses[0]) == -32022, responses[0]


async def test_the_stdio_app_answers_initialize_without_the_meta_ceremony(monkeypatch) -> None:
    """Kills applying the ceremony to the first request: initialize has no ``_meta`` yet.

    Mutant: checking ``_meta`` before the initialize branch refuses the handshake every
    real client opens with, and this row reds on the refusal.
    """
    first_request: dict[str, JsonValue] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": _PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {}},
    }
    responses, _ = await _stdio_exchange(monkeypatch, [first_request])
    assert len(responses) == 1
    result = _result_of(responses[0])
    assert result["protocolVersion"] == _PROTOCOL_VERSION, result


async def test_both_doors_refuse_an_unknown_tools_list_cursor(monkeypatch) -> None:
    """Kills a silently dropped cursor: one page is served, so an unknown token is -32602.

    Mutant: reading the cursor and ignoring it answers a full page for a token the
    server never issued, and this row reds on the absent refusal.
    """
    params: dict[str, JsonValue] = {"cursor": "page-2", "_meta": {**_META}}
    status, payload = await _library_door("tools/list", params)
    assert status == 400, payload
    assert isinstance(payload, dict)
    assert _error_code(payload) == -32602, payload
    responses, _ = await _stdio_exchange(monkeypatch, [_body("tools/list", params=params)])
    assert _error_code(responses[0]) == -32602, responses[0]


async def test_both_doors_still_answer_tools_list_without_a_cursor(monkeypatch) -> None:
    """Kills a cursor check that refuses the cursorless request too: the page still serves.

    Mutant: refusing whenever ``cursor`` is absent turns the only listing request a
    client makes into a -32602, and this row reds on the missing tool roster.
    """
    status, payload = await _library_door("tools/list", {"_meta": {**_META}})
    assert status == 200, payload
    listed = _result_of(payload)["tools"]
    assert isinstance(listed, list) and listed, listed
    responses, _ = await _stdio_exchange(monkeypatch, [_body("tools/list")])
    app_listed = _result_of(responses[0])["tools"]
    assert isinstance(app_listed, list) and app_listed, app_listed
