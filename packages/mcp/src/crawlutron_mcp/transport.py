"""The library's ONE transport port: how the handler layer reaches a running service.

``crawlutron_mcp`` never owns an HTTP client: it declares the protocol a transport
satisfies and the typed refusal; the HTTP implementation is the app's.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from crawlutron.console import redacted_text
from crawlutron.models.json_value import JsonValue
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import redact_url

__all__ = ["ServiceRefusal", "ServiceTransport"]


def _shown(value: str) -> str:
    """A caller-visible field through the shared seam's caller-visible sink."""
    return redacted_text(value, sink=NameSink.CALLER_VISIBLE, keep_fragment=False)


def _mask_json(value: JsonValue) -> JsonValue:
    """``value`` with every string leaf passed through the display mask."""
    if isinstance(value, str):
        return _shown(value)
    if isinstance(value, dict):
        return {_shown(key): _mask_json(item) for key, item in value.items()}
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
        shown_base = redact_url(base_url, sink=NameSink.CALLER_VISIBLE)
        shown_detail = _shown(detail)
        shown_message = _shown(message) if message is not None else None
        shown_retry_after = _shown(retry_after) if isinstance(retry_after, str) else retry_after
        if shown_message is not None:
            text = f"crawlutron service answered {status} at {shown_base}: {shown_message}"
        else:
            text = f"crawlutron service unreachable at {shown_base}: {shown_detail}"
        if shown_retry_after is not None:
            text += f" (Retry-After: {shown_retry_after})"
        super().__init__(text)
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
