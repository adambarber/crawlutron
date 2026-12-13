"""The cached-fetch envelope and retry tally the strategy context carries."""

from __future__ import annotations

from typing import TypedDict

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
    if not (isinstance(status_code, int) and isinstance(body_b64, str) and isinstance(final_url, str)):
        return None
    if not isinstance(raw_headers, dict):
        return None
    headers = {key: item for key, item in raw_headers.items() if isinstance(item, str)}
    if len(headers) != len(raw_headers):
        return None
    elapsed_ms = value.get("elapsed_ms")
    return {
        "status_code": status_code,
        "headers": headers,
        "body_b64": body_b64,
        "final_url": final_url,
        "elapsed_ms": elapsed_ms if isinstance(elapsed_ms, int) else 0,
    }


class RetryDiagnostics(TypedDict):
    """The per-request retry tally fed into the crawl diagnostics block."""

    attempts: int
    transient_errors: list[str]
    content_cache: str
