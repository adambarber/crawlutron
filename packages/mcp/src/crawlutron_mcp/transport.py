"""The library's ONE transport port: how the handler layer reaches a running service.

``crawlutron_mcp`` never owns an HTTP client: it declares the protocol a transport
satisfies and the typed refusal; the HTTP implementation is the app's.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from crawlutron.models.json_value import JsonValue
from safe_url.url_redaction import mask_urls_for_display

__all__ = ["ServiceRefusal", "ServiceTransport"]


def _mask_json(value: JsonValue) -> JsonValue:
    """``value`` with every string leaf passed through the display mask."""
    if isinstance(value, str):
        return mask_urls_for_display(value)
    if isinstance(value, dict):
        return {mask_urls_for_display(key): _mask_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask_json(item) for item in value]
    return value


class ServiceRefusal(Exception):
    """The transport could not complete the call: a typed startup or relay refusal.

    It is deliberately not a ``DomainError``; the app renders it as exit 3 or a JSON-RPC error.
    """

    code = "service_unreachable"

    def __init__(
        self,
        base_url: str,
        detail: str,
        *,
        status: int | None = None,
        rpc_code: int | None = None,
        code: str | None = None,
        message: str | None = None,
        data: JsonValue = None,
        retry_after: int | str | None = None,
    ) -> None:
        shown_base = mask_urls_for_display(base_url)
        shown_detail = mask_urls_for_display(detail)
        shown_message = mask_urls_for_display(message) if message is not None else None
        shown_retry_after = (
            mask_urls_for_display(retry_after) if isinstance(retry_after, str) else retry_after
        )
        if shown_message is not None:
            text = f"crawlutron service answered {status} at {shown_base}: {shown_message}"
        else:
            text = f"crawlutron service unreachable at {shown_base}: {shown_detail}"
        if retry_after is not None:
            text += f" (Retry-After: {retry_after})"
        super().__init__(mask_urls_for_display(text))
        self.base_url = shown_base
        self.detail = shown_detail
        self.http_status = status
        self.rpc_code = rpc_code
        self.code = code if code is not None else type(self).code
        self.message = shown_message
        self.data = _mask_json(data)
        self.retry_after = shown_retry_after

    @property
    def status(self) -> int | None:
        """The HTTP status of the refused answer, when the refusal carries one."""
        return self.http_status


@runtime_checkable
class ServiceTransport(Protocol):
    """One declared door to a running service: a ``tools/call`` and nothing else.

    The RESULT it returns is the service's own result object, so the library's
    response shaping never gets a second implementation.
    """

    async def call_tool(self, name: str, arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """Invoke one declared tool; return the service's own result object."""
        ...
