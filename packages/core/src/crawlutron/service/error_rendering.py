"""One typed refusal rendered for every door: status/code/message/details.

The renderer is the only place that reads a ``DomainError`` triplet, applies URL
redaction, and builds the wire envelope the REST/MCP/CLI/SDK doors all carry.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum, auto
from typing import cast

from crawlutron.console import redacted_text
from crawlutron.models.error_response import ErrorEnvelope
from crawlutron.models.json_value import JsonValue
from crawlutron.service.errors import DomainError
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import mask_urls_for_display as mask_urls_for_display
from safe_url.url_redaction import redact_urls_in_text


class ErrorDoor(StrEnum):
    """The four surfaces that render one typed refusal."""

    REST = auto()
    MCP = auto()
    CLI = auto()
    SDK = auto()


class MachineCode(StrEnum):
    """Non-reflecting codes for protocol-level refusals with no DomainError."""

    UNKNOWN_TOOL = "unknown_tool"
    UNKNOWN_METHOD = "unknown_method"
    HEADER_MISMATCH = "header_mismatch"
    INVALID_API_KEY = "invalid_api_key"
    THROTTLED = "throttled"


def error_envelope(code: str, message: str, details: JsonValue | None = None) -> ErrorEnvelope:
    """The single definition of the wire error shape; details is always present.

    Only ``None`` becomes ``{}``: a present falsy payload is the caller's own detail and is
    not rewritten here (#1962). A consuming door may still normalize a non-object payload.
    """
    return {"code": code, "message": message, "details": {} if details is None else details}


@dataclass(frozen=True)
class RenderedError:
    """One refusal's redacted triplet, its envelope, and its door-specific body."""

    status: int
    code: str
    message: str
    details: JsonValue
    envelope: ErrorEnvelope
    wire: JsonValue


def _masked_payload(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Every entry with its key and value masked, kept even when two keys mask alike.

    A ``#2``-style suffix separates the later entry and carries no secret.
    """
    merged: dict[str, JsonValue] = {}
    for key, item in value.items():
        base = str(_wire_value(key))
        masked = base
        ordinal = 1
        while masked in merged:
            ordinal += 1
            masked = f"{base}#{ordinal}"
        merged[masked] = _wire_value(item)
    return merged


def _wire_value(value: JsonValue) -> JsonValue:
    """Map every string in a payload, keys included, through the shared seam.

    The envelope is caller-visible text (#1995), so controls stay and secrets mask.
    """
    if isinstance(value, str):
        return redacted_text(value, sink=NameSink.CALLER_VISIBLE, keep_fragment=False)
    if isinstance(value, list):
        return [_wire_value(item) for item in value]
    if isinstance(value, dict):
        return _masked_payload(value)
    return value


def render_error(error: DomainError, door: ErrorDoor) -> RenderedError:
    """Read the triplet, redact it, and emit one door's wire shape."""
    message = str(_wire_value(error.message))
    details = _wire_value(error.details) if error.details is not None else {}
    envelope = error_envelope(error.code, message, details)
    # The TypedDict is the wire contract; JsonValue is its closed recursive form.
    wire: JsonValue = cast("JsonValue", envelope)
    if door is ErrorDoor.MCP:
        # #2238: an error carries no structuredContent; beside ``isError`` it would
        # contradict the success outputSchema. The envelope still serves other doors.
        wire = {
            "resultType": "complete",
            "content": [{"type": "text", "text": message}],
            "isError": True,
        }
    return RenderedError(error.status, error.code, message, details, envelope, wire)


__all__ = [
    "ErrorDoor",
    "MachineCode",
    "RenderedError",
    "error_envelope",
    "mask_urls_for_display",
    "redact_urls_in_text",
    "render_error",
]
