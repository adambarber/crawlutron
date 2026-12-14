"""The cached-fetch envelope and retry tally the strategy context carries."""

from __future__ import annotations

import string
from typing import Final, TypedDict, TypeGuard

from crawlutron.models.json_value import JsonValue


class SerializedResponse(TypedDict):
    """The JSON envelope a fetch result is cached under.

    ``final_url`` is serialized text and re-admitted to the value type on
    rebuild, exactly as a redirect hop re-admits its target."""

    status_code: int
    headers: dict[str, str]
    body_b64: str
    final_url: str
    elapsed_ms: int


#: Deletion table: ``str.translate`` is C-level, so the check is one pass, no loop.
_B64_DELETE: Final[dict[int, int | None]] = str.maketrans("", "", string.ascii_letters + string.digits + "+/")


def _is_count(value: JsonValue) -> TypeGuard[int]:
    """A JSON integer, never a bool: ``True`` is not a status code."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_base64_shaped(encoded: str) -> bool:
    """Alphabet, length and at most two pads -- shape, never trailing-bit canonicality.

    That last property needs a decode and changes the body, never the length read here.
    One C-level ``translate`` pass: this runs on every cache read of a ~13 MiB text.
    """
    if len(encoded) % 4:
        return False
    core = encoded.rstrip("=")
    if len(encoded) - len(core) > 2:
        return False
    if not core:
        return not encoded
    return not core.translate(_B64_DELETE)


def as_serialized_response(value: JsonValue) -> SerializedResponse | None:
    """Admit a stored JSON value as a cache envelope, or refuse it.

    The cache stores ``JsonValue``; this door is where the untyped bag becomes the typed
    envelope, so a corrupt entry is refused here instead of raising at the replay.
    """
    if not isinstance(value, dict):
        return None
    status_code = value.get("status_code")
    body_b64 = value.get("body_b64")
    final_url = value.get("final_url")
    raw_headers = value.get("headers")
    if not (isinstance(body_b64, str) and isinstance(final_url, str) and _is_count(status_code)):
        return None
    if not _is_base64_shaped(body_b64):
        return None
    if not isinstance(raw_headers, dict):
        return None
    headers = {key: item for key, item in raw_headers.items() if isinstance(item, str)}
    if len(headers) != len(raw_headers):
        return None
    elapsed_ms = value.get("elapsed_ms")
    if "elapsed_ms" not in value:
        # An entry written before the field existed replays as 0; an explicit null or a
        # wrong-typed value is corruption, not an older build, and refuses the entry.
        elapsed_ms = 0
    if not _is_count(elapsed_ms):
        return None
    return {
        "status_code": status_code,
        "headers": headers,
        "body_b64": body_b64,
        "final_url": final_url,
        "elapsed_ms": elapsed_ms,
    }


class RetryDiagnostics(TypedDict):
    """The per-request retry tally fed into the crawl diagnostics block."""

    attempts: int
    transient_errors: list[str]
    content_cache: str
