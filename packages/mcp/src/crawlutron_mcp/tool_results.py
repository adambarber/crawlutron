"""The MCP tool-result seam: one typed refusal becomes one structured tool error."""

from __future__ import annotations

from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import cast

from pydantic import BaseModel, ValidationError

from crawlutron.console import redacted_text
from crawlutron.models.json_value import JsonValue
from crawlutron.safety.json_safe import dump_json
from crawlutron.service.error_rendering import ErrorDoor, render_error
from crawlutron.service.errors import DomainError, ValidationRefusal
from crawlutron_mcp.constants import SUPPORTED_PROTOCOL_VERSIONS
from safe_url.secret_name_opinion import NameSink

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
    """A caller-supplied header echoed on the wire: masked, then bounded."""
    return redacted_text(value, sink=NameSink.CALLER_VISIBLE, keep_fragment=False)[:_MAX_ECHO_CHARS]


def validation_message(error: Exception) -> str:
    if isinstance(error, ValidationError):
        text = "; ".join(
            f"{'.'.join(str(part) for part in err.get('loc', []))}: {err.get('msg', '')}"
            for err in error.errors()
        )
    else:
        text = str(error)
    return redacted_text(text, sink=NameSink.CALLER_VISIBLE, keep_fragment=False)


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


__all__ = [
    "ToolResult",
    "bounded_echo",
    "tool_error_result",
    "tool_result",
    "tool_success_result",
    "validation_message",
]
