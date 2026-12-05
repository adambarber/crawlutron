"""Output rendering: print service bodies faithfully per output mode."""

from __future__ import annotations

import json
import sys

__all__ = ["write_body"]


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
    sys.stdout.flush()
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()
