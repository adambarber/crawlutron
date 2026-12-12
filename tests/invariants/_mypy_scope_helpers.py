"""Helper for loading JSONC (JSON with comments) documents, plus the untyped-import
census over mypy.ini."""

from __future__ import annotations

import configparser
import json
import pathlib
from collections.abc import Iterable

from scripts.walk_primitives import discovered_files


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


def _top_module(path: pathlib.Path) -> str:
    """The top-level module mypy gives a file: its highest ``__init__`` ancestor."""
    package = path.parent
    while (package.parent / "__init__.py").is_file():
        package = package.parent
    return package.name


def checked_module_tops(terms: Iterable[str], root: pathlib.Path) -> frozenset[str]:
    """Every top-level module name mypy checks: the tracked ``*.py`` under each
    ``files`` and ``mypy_path`` term, named by its highest ``__init__`` ancestor."""
    tracked = discovered_files(root, "**/*.py")
    tops: set[str] = set()
    for term in terms:
        base = root / term
        if base.is_file():
            tops.add(_top_module(base))
            continue
        prefix = f"{term.rstrip('/')}/"
        tops.update(
            _top_module(path) for path in tracked if path.relative_to(root).as_posix().startswith(prefix)
        )
    return frozenset(tops)
