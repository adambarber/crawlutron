"""The library's ONE transport port: how the handler layer reaches a running service.

``crawlutron_mcp`` never owns an HTTP client: it declares the protocol a transport
satisfies and the typed refusal; the HTTP implementation is the app's.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from crawlutron.models.json_value import JsonValue

__all__ = ["ServiceRefusal", "ServiceTransport"]


class ServiceRefusal(Exception):
    """The transport could not reach the service: a typed startup/health failure.

    It is deliberately *not* a ``DomainError``: no HTTP status applies, and the
    protocol layer renders it through the one error door as a tool error.
    """

    code = "service_unreachable"

    def __init__(self, base_url: str, detail: str) -> None:
        super().__init__(f"crawlutron service unreachable at {base_url}: {detail}")
        self.base_url = base_url
        self.detail = detail


@runtime_checkable
class ServiceTransport(Protocol):
    """One declared door to a running service: a ``tools/call`` and nothing else.

    The RESULT it returns is the service's own result object, so the library's
    response shaping never gets a second implementation.
    """

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Invoke one declared tool; return the service's own result object."""
        ...
