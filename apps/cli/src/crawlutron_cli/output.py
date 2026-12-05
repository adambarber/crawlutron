"""Output rendering: print service bodies faithfully per output mode."""

from __future__ import annotations

import json
import sys
from typing import TextIO

__all__ = ["write_body"]


def _write_verbatim(stream: TextIO, payload: bytes) -> None:
    """Write ``payload`` to ``stream``'s byte buffer, or as text when it has none."""
    stream.flush()
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        stream.write(payload.decode("utf-8", errors="replace"))
        stream.flush()
        return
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
    if not payload.endswith(b"\n"):
        payload += b"\n"
    _write_verbatim(sys.stdout, payload)
