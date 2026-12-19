"""The MCP relay re-emits refusals through the shared redaction seam (#2435).

Both the structured error response and the exact stdio line are pinned whole,
including the colon separator after the URL and quiet+secret query pairs.
"""

from __future__ import annotations

import io
import sys

import pytest

from crawlutron.models.json_value import JsonValue
from crawlutron.service.error_rendering import ErrorDoor, render_error
from crawlutron.service.errors import DomainError
from crawlutron_mcp.tool_results import validation_message
from crawlutron_mcp.transport import ServiceRefusal
from crawlutron_mcp_app.server import dispatch, serve
from tests._malformed_matrix import (
    MALFORMED_FORMS,
    QUIET_NAMES,
    REPEATED_KINDS,
    ROSTER_NAMES,
    RepeatedKind,
    all_malformed_forms,
    repeated_name,
)

_HANDSHAKE_META: dict[str, JsonValue] = {
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
}


def _request(request_id: int) -> dict[str, JsonValue]:
    """One tools/call request after the handshake, as the stdio loop decodes it."""
    return {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": request_id,
        "params": {"arguments": {}, "name": "list_jobs", "_meta": _HANDSHAKE_META},
    }


class _RaisingTransport:
    """The network seam: one refusal, no service."""

    def __init__(self, refusal: ServiceRefusal) -> None:
        self._refusal = refusal

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        raise self._refusal


async def test_the_relay_exact_line_masks_malformed_query_secret_and_userinfo(monkeypatch) -> None:
    """Kills mutant: relaying ServiceRefusal with unnormalized malformed names leaks."""
    refusal = ServiceRefusal("http://h?token%zz=CANARY", "detail user:secret@host?code=CANARY")
    response = await dispatch(_request(7), _RaisingTransport(refusal))
    assert response == {
        "jsonrpc": "2.0",
        "error": {
            "code": -32603,
            "message": (
                "crawlutron service unreachable at http://h?token%zz=[REDACTED]: "
                "detail [REDACTED]@host?code=CANARY"
            ),
        },
        "id": 7,
    }
    script = (
        '{"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "list_jobs", '
        '"arguments": {}, "_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28", '
        '"io.modelcontextprotocol/clientCapabilities": {}}}}\n'
    )
    captured = io.StringIO()
    monkeypatch.setattr(sys, "stdout", captured)
    monkeypatch.setattr(sys, "stdin", io.StringIO(script))
    assert await serve(_RaisingTransport(refusal)) == 0
    assert captured.getvalue() == (
        '{"jsonrpc": "2.0", "error": {"code": -32603, "message": '
        '"crawlutron service unreachable at http://h?token%zz=[REDACTED]: '
        'detail [REDACTED]@host?code=CANARY"}, "id": 7}\n'
    )


def _assert_mcp_malformed(raw: str) -> None:
    """One malformed spelling through all three MCP refusal doors, exact whole lines."""
    url = f"https://h/p?{raw}=CANARY"
    masked_url = f"https://h/p?{raw}=[REDACTED]"
    assert str(ServiceRefusal(f"http://h?{raw}=CANARY", "detail")) == (
        f"crawlutron service unreachable at http://h?{raw}=[REDACTED]: detail"
    )
    rendered = render_error(DomainError(400, "bad_request", url), ErrorDoor.MCP)
    assert rendered.message == masked_url
    assert validation_message(ValueError(f"see {url}")) == f"see {masked_url}"


@pytest.mark.parametrize("name", ROSTER_NAMES)
@pytest.mark.parametrize("form", MALFORMED_FORMS)
def test_mcp_doors_mask_every_malformed_percent_form(name: str, form: str) -> None:
    """Every roster name and malformed form masks through all three MCP doors."""
    _assert_mcp_malformed(form.format(name=name))


@pytest.mark.parametrize("name", ROSTER_NAMES)
@pytest.mark.parametrize("kind", REPEATED_KINDS)
def test_mcp_doors_mask_repeated_percent_artifacts(name: str, kind: RepeatedKind) -> None:
    """Every roster name and repeated kind masks at k=1..12 through all MCP doors."""
    for k in range(1, 13):
        _assert_mcp_malformed(repeated_name(name, kind, k))


@pytest.mark.parametrize("name", QUIET_NAMES)
def test_mcp_doors_keep_quiet_names_exact_under_malformed_and_repeated_artifacts(name: str) -> None:
    """Quiet names stay exact through all MCP doors for every malformed and repeated form."""
    for raw in all_malformed_forms(name):
        url = f"https://h/p?{raw}=CANARY"
        assert str(ServiceRefusal(f"http://h?{raw}=CANARY", "detail")) == (
            f"crawlutron service unreachable at http://h?{raw}=CANARY: detail"
        )
        rendered = render_error(DomainError(400, "bad_request", url), ErrorDoor.MCP)
        assert rendered.message == url
        assert validation_message(ValueError(f"see {url}")) == f"see {url}"


async def test_the_relay_rpc_refusal_masks_message_data_and_retry_after_exactly() -> None:
    """The rpc_code branch relays masked message/data/retry_after; quiet data leaves stay."""
    refusal = ServiceRefusal(
        "http://service",
        "detail",
        status=429,
        rpc_code=-31002,
        code="throttled",
        message="retry at http://h/?session%zz=CANARY&zipcode=90210",
        data={"hint": "notaurl?token%zz=CANARY", "zipcode": "90210"},
        retry_after="http://h/?token%zz=CANARY",
    )
    response = await dispatch(_request(8), _RaisingTransport(refusal))
    assert response == {
        "jsonrpc": "2.0",
        "error": {
            "code": -31002,
            "message": "retry at http://h/?session%zz=[REDACTED]&zipcode=90210",
            "data": {
                "hint": "notaurl?token%zz=[REDACTED]",
                "zipcode": "90210",
                "retry_after": "http://h/?token%zz=[REDACTED]",
            },
        },
        "id": 8,
    }
