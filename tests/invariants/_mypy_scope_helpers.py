"""Helper for loading JSONC (JSON with comments) documents."""

from __future__ import annotations

import json


def _jsonc_load_source(source: str) -> dict[str, object]:
    """Parse a JSONC document (stripping ``//`` line comments outside strings)."""
    out: list[str] = []
    in_string = False
    i = 0
    while i < len(source):
        ch = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""
        if ch == '"' and not in_string:
            in_string = True
            out.append(ch)
        elif ch == '"' and in_string:
            in_string = False
            out.append(ch)
        elif in_string and ch == "\\":
            out.append(ch)
            if nxt:
                out.append(nxt)
                i += 1
        elif not in_string and ch == "/" and nxt == "/":
            while i < len(source) and source[i] != "\n":
                i += 1
            continue
        else:
            out.append(ch)
        i += 1
    return json.loads("".join(out))
