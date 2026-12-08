"""The one capped reader for every HTTP body the CLI buffers.

A hostile or broken service can answer an endless body; a declared length is
refused before the first byte, and a stream is refused the moment it overruns.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

__all__ = ["BODY_CAP", "DISCOVERY_MAX_DEPTH", "BodyTooLarge", "ServiceBody", "read_body"]

#: Bytes the CLI will ever buffer from one service body.
BODY_CAP = 16 * 1024 * 1024

#: Deepest JSON nesting a discovery document may use before the parse door refuses.
DISCOVERY_MAX_DEPTH = 32


class BodyTooLarge(Exception):
    """A body declares or delivers more bytes than the CLI will buffer."""


@dataclass(frozen=True)
class ServiceBody:
    """One service answer: its status code and its already-capped body bytes."""

    status_code: int
    body: bytes


def _declared_length(header_value: str | None) -> int | None:
    """The declared byte length, or ``None`` when absent, negative, or not a number."""
    if header_value is None:
        return None
    try:
        declared = int(header_value)
    except ValueError:
        return None
    return declared if declared >= 0 else None


def read_body(response: httpx.Response, cap: int | None = None, *, label: str = "service body") -> bytes:
    """Read one body under ``cap``, refusing a declared or delivered overrun."""
    limit = BODY_CAP if cap is None else cap
    declared = _declared_length(response.headers.get("content-length"))
    if declared is not None and declared > limit:
        raise BodyTooLarge(f"{label} declares {declared} bytes, over the {limit}-byte cap")
    raw = bytearray()
    for chunk in response.iter_bytes():
        raw.extend(chunk)
        if len(raw) > limit:
            raise BodyTooLarge(f"{label} exceeds the {limit}-byte cap")
    return bytes(raw)
