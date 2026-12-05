"""Output rendering: print service bodies faithfully per output mode."""

from __future__ import annotations

import json
import sys
from typing import TextIO

__all__ = ["write_body"]


def _ensure_trailing_newline(payload: bytes) -> bytes:
    """Return ``payload`` ending in exactly one newline."""
    if payload.endswith(b"\n"):
        return payload
    return payload + b"\n"


def _write_verbatim(stream: TextIO, payload: bytes) -> None:
    """Write ``payload`` to ``stream``'s byte buffer, bypassing the locale encoder.

    A sink with no byte buffer cannot carry arbitrary service bytes, so it is
    refused; a text fallback would have to mangle them.
    """
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        raise AttributeError("stream has no byte buffer; cannot write service bytes verbatim")
    stream.flush()
    buffer.write(payload)
    buffer.flush()


def write_body(body: bytes, output: str = "json", pretty: bool = False) -> None:
    """Write the service body to stdout as bytes, faithfully per ``output`` mode.

    Only ``json --pretty`` decodes, to re-indent; every other mode is an echo of
    the received bytes, so no locale encoder and no text-mode newline touches it.
    """
    payload = body
    if output == "json" and pretty:
        try:
            payload = json.dumps(json.loads(body.decode("utf-8")), ensure_ascii=False, indent=2).encode(
                "utf-8"
            )
        except (UnicodeDecodeError, ValueError):
            payload = body
    _write_verbatim(sys.stdout, _ensure_trailing_newline(payload))
