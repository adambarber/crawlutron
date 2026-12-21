"""The MCP tool-result seam: one typed refusal becomes one structured tool error."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import cast

from pydantic import BaseModel, ValidationError

from crawlutron.models.caller_identity import CallerIdentity
from crawlutron.models.crawl_pending import CrawlPendingError
from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import dump_json
from crawlutron.service.error_rendering import ErrorDoor, mask_urls_for_display, render_error
from crawlutron.service.errors import DomainError, ValidationRefusal
from crawlutron_mcp.constants import SUPPORTED_PROTOCOL_VERSIONS
from crawlutron_mcp.running_state import RunningCrawlState

#: An echoed header is never longer than the longest version the server speaks.
_MAX_ECHO_CHARS = max(len(version) for version in SUPPORTED_PROTOCOL_VERSIONS)


@dataclass(frozen=True)
class ToolResult:
    """A ``tools/call`` outcome: text content plus optional structured data.

    An error carries its coded envelope for the other doors, never on the wire: a client
    validates ``structuredContent`` against the success ``outputSchema``.
    """

    text: str
    structured: JsonValue | None = None
    is_error: bool = False

    def wire_structured(self) -> JsonValue | None:
        """The ``structuredContent`` this result may publish: none for an error."""
        if self.is_error:
            return None
        return self.structured


def bounded_echo(value: str) -> str:
    """A caller-supplied header echoed on the wire: display-masked, then bounded."""
    return mask_urls_for_display(value)[:_MAX_ECHO_CHARS]


def validation_message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        text = "; ".join(
            f"{'.'.join(str(part) for part in err.get('loc', []))}: {err.get('msg', '')}"
            for err in error.errors()
        )
    else:
        text = str(error)
    return mask_urls_for_display(text)


def tool_error_result(error: DomainError) -> ToolResult:
    """Render one typed refusal into the tool-error body."""
    rendered = render_error(error, ErrorDoor.MCP)
    return ToolResult(
        text=str(rendered.message), structured=cast("JsonValue", rendered.envelope), is_error=True
    )


def _tool_error(error: ValueError | DomainError) -> ToolResult:
    if isinstance(error, DomainError):
        return tool_error_result(error)
    refusal = ValidationRefusal("validation_error", validation_message(error))
    return tool_error_result(refusal)


def tool_success_result(value: BaseModel | Mapping[str, object]) -> ToolResult:
    # Validated boundary: a model dump is JSON by construction; a caller's mapping
    # crossing the wire is the JSON values it carries.
    dump = value.model_dump() if isinstance(value, BaseModel) else cast("JsonValue", dict(value))
    return ToolResult(text=dump_json(dump), structured=dump)


async def tool_result(coro: Awaitable[BaseModel | Mapping[str, object]]) -> ToolResult:
    """Cross the MCP boundary for one tool call: run it, or turn the endpoint's
    ``DomainError``/``ValueError`` into a tool error rather than a traceback.
    """
    try:
        result = await coro
    except (DomainError, ValueError) as error:
        return _tool_error(error)
    return tool_success_result(result)


async def running_read_answer(payload, job_store, result_store, caller, read) -> ToolResult:
    """Shape a stored-record read's three outcomes: record, running state, and miss."""
    caller_id = (caller if caller is not None else CallerIdentity()).caller_id
    try:
        return tool_success_result(
            await read(payload.request_id, job_store, result_store, caller_id=caller_id)
        )
    except CrawlPendingError as pending:
        return ToolResult(
            text=f"crawl {pending.request_id} is still {pending.job_status}; poll again with this tool",
            structured=RunningCrawlState(
                request_id=pending.request_id, crawl_status=pending.job_status
            ).model_dump(),
        )
    except DomainError as error:
        return tool_error_result(error)


__all__ = [
    "ToolResult",
    "bounded_echo",
    "running_read_answer",
    "tool_error_result",
    "tool_result",
    "tool_success_result",
    "validation_message",
]
