"""The MCP crawl delivery-refusal is keyed on the effective VALUE, not field presence.

An explicit no-op (async_mode=false, webhook_url=null, output_format=null) is accepted;
only a meaningful value is refused, including the REST-only silent no-op output_format (#238).
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from tests._browser_doubles import FakeBrowserPool, owned_browser_pool
from tests._clocks import stalled_loop_clock

_PROTOCOL_VERSION = "2026-07-28"

_META: dict[str, object] = {
    "io.modelcontextprotocol/protocolVersion": _PROTOCOL_VERSION,
    "io.modelcontextprotocol/clientInfo": {"name": "test-client", "version": "1.0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


@pytest.fixture()
def browser_pool_stub():
    """A real browser pool so the crawl chain runs instead of refusing with a 503."""
    with owned_browser_pool(FakeBrowserPool()):
        yield


async def _tool_post(client, name: str, arguments: dict[str, object]):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments, "_meta": _META},
    }
    headers = {
        "MCP-Protocol-Version": _PROTOCOL_VERSION,
        "Mcp-Method": "tools/call",
        "Mcp-Name": name,
        "Accept": "application/json, text/event-stream",
    }
    return await client.post("/mcp", json=body, headers=headers)


async def _tool_call(client, name: str, arguments: dict[str, object]) -> dict[str, object]:
    resp = await _tool_post(client, name, arguments)
    result = resp.json()["result"]
    assert isinstance(result, dict)
    return result


async def _crawl_call(client, arguments: dict[str, object]) -> dict[str, object]:
    return await _tool_call(client, "crawl", arguments)


def _install_crawl_raise(monkeypatch, error: Exception) -> None:
    """Make the MCP crawl seam raise through the real EffectContainer."""
    from crawlutron_mcp import handlers

    async def _execute(
        payload, *, shutdown_event, settings, url_pairs=None, spill_store=None, policy_file_sha256=None
    ):
        del payload, shutdown_event, settings, url_pairs, spill_store, policy_file_sha256
        raise error

    monkeypatch.setattr(handlers, "execute_crawl", _execute)


class TestCrawlDeliveryRefusal:
    @pytest.mark.usefixtures("browser_pool_stub")
    async def test_accepted_explicit_async_mode_false(self, async_client, base_url):
        """An explicit async_mode=false is the no-op default, not a delivery request;
        it must not be refused on field presence."""
        result = await _crawl_call(async_client, {"url": f"{base_url}/", "async_mode": False})
        assert result["isError"] is False, result

    @pytest.mark.usefixtures("browser_pool_stub")
    async def test_accepted_explicit_webhook_url_null(self, async_client, base_url):
        """An explicit webhook_url=null is the no-op default, not a delivery request;
        it must not be refused on field presence."""
        result = await _crawl_call(async_client, {"url": f"{base_url}/", "webhook_url": None})
        assert result["isError"] is False, result

    async def test_refused_output_format_csv(self, async_client, base_url):
        """output_format is a silent no-op over MCP (REST-only); an explicit non-null
        value must be refused like async_mode/webhook_url, never silently dropped."""
        result = await _crawl_call(async_client, {"url": f"{base_url}/", "output_format": "csv"})
        _assert_refused_error(result, "output_format")

    async def test_refused_async_mode_true(self, async_client, base_url):
        """A meaningful async_mode=true is still refused; the value-keyed check must
        not admit the value that actually requests unsupported delivery."""
        result = await _crawl_call(async_client, {"url": f"{base_url}/", "async_mode": True})
        _assert_refused_error(result, "async_mode")


def _assert_refused_error(result, key):
    """Assert the result is an error mentioning the refused key."""
    assert result["isError"] is True
    content = result["content"]
    assert isinstance(content, list)
    first = content[0]
    assert isinstance(first, dict)
    assert key in first["text"]


def _assert_tool_error_text(result, expected_text: str) -> None:
    assert result["isError"] is True, result
    assert "structuredContent" not in result
    content = result["content"]
    assert isinstance(content, list) and content
    assert content[0]["text"] == expected_text


async def test_mcp_crawl_timeout_refuses_504_not_empty(async_client, base_url, monkeypatch):
    """An MCP crawl exceeding the policy timeout is a typed tool error (504/effect_timeout),
    never an empty successful result."""
    stalled_loop_clock(monkeypatch, jump=50.0, arm_below=26.0)

    async def _hang(
        payload, *, settings, shutdown_event, url_pairs=None, spill_store=None, policy_file_sha256=None
    ):
        _ = payload, settings, shutdown_event, url_pairs, spill_store, policy_file_sha256
        await asyncio.Event().wait()

    monkeypatch.setattr("crawlutron_mcp.handlers.execute_crawl", _hang)
    result = await _crawl_call(
        async_client, {"url": f"{base_url}/", "policy": {"limits": {"timeout_seconds": 25}}}
    )
    _assert_tool_error_text(result, "fetch effect timed out")


@pytest.mark.usefixtures("browser_pool_stub")
async def test_mcp_crawl_effect_failure_is_the_exact_tool_error(async_client, base_url, monkeypatch):
    """Mutant: dropping container_effect's helper turns the refusal into a 500."""
    from crawlutron.service.errors import DomainError

    refusal = DomainError(409, "crawl_conflict", "crawl already finished", {"state": "done"})
    _install_crawl_raise(monkeypatch, refusal)
    result = await _crawl_call(async_client, {"url": f"{base_url}/"})
    _assert_tool_error_text(result, "crawl already finished")


@pytest.mark.usefixtures("browser_pool_stub")
async def test_mcp_crawl_effect_crash_is_jsonrpc_internal_error_500(
    async_client, base_url, monkeypatch, caplog
):
    """Mutant: dropping container_effect's helper logs IndexError instead of the crash text."""
    with caplog.at_level(logging.ERROR, logger="crawlutron_mcp.server"):
        _install_crawl_raise(monkeypatch, RuntimeError("boom"))
        response = await _tool_post(async_client, "crawl", {"url": f"{base_url}/"})
    assert response.status_code == 500, response.text
    assert response.json() == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {"code": -32603, "message": "Internal error"},
    }
    records = [r for r in caplog.records if r.getMessage() == "mcp_request_failed"]
    assert len(records) == 1
    assert records[0].__dict__["error_detail"] == "boom"


@pytest.mark.usefixtures("browser_pool_stub")
@pytest.mark.parametrize(
    ("tool", "arguments", "expected_text"),
    [
        ("crawl", {"url": "ftp://example.test/"}, "Request validation failed"),
        ("map", {"url": "ftp://example.test/"}, "Request validation failed"),
        ("render", {"url": "ftp://example.test/"}, "Request validation failed"),
    ],
)
async def test_mcp_invalid_url_is_tool_error_not_internal_error(async_client, tool, arguments, expected_text):
    """Mutant: classifying a pass-through ValueError as CRASHED turns 200 isError into 500."""
    response = await _tool_post(async_client, tool, arguments)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert "error" not in payload
    _assert_tool_error_text(payload["result"], expected_text)
