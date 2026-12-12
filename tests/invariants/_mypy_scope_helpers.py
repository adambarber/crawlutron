"""Helper for loading JSONC (JSON with comments) documents, plus the untyped-import
census over mypy.ini."""

from __future__ import annotations

import configparser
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


def untyped_import_sections(source: str) -> list[tuple[str, str]]:
    """Every ``[mypy-<pattern>]`` section that sets ``ignore_missing_imports``, as
    (section, pattern) pairs -- the section names, never a guess at their spelling."""
    parser = configparser.ConfigParser()
    parser.read_string(source)
    rows: list[tuple[str, str]] = []
    for section in parser.sections():
        if not section.startswith("mypy-"):
            continue
        if parser[section].getboolean("ignore_missing_imports", fallback=False):
            rows.append((section, section.removeprefix("mypy-")))
    return rows


def pattern_module(pattern: str) -> str:
    """The top-level module a per-module pattern names (``safe_url.*`` -> ``safe_url``)."""
    return pattern.split(".")[0].split("/")[0]
