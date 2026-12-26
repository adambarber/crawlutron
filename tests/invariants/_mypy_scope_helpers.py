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


#: Switches that turn a strictness check off wholesale, wherever they are set; one on
#: ``[mypy]`` lifts it over the WHOLE scope. Residual: ``disable_error_code`` by code.
WAIVER_KEYS = ("ignore_missing_imports", "ignore_errors", "follow_imports")

#: The keys whose waiving value is the boolean ``True``, derived so the two lists
#: cannot drift: a new key lands on the string side only by naming its own predicate.
_BOOL_WAIVERS = frozenset(WAIVER_KEYS) - {"follow_imports"}


def _waives(section: configparser.SectionProxy, key: str) -> bool:
    """Whether one key is set to its waiving value in one section.

    ``follow_imports`` waives only at ``skip``: ``normal``, ``silent`` and ``error``
    all still analyze the import.
    """
    if key == "follow_imports":
        return section.get(key, fallback="").strip().lower() == "skip"
    return key in _BOOL_WAIVERS and section.getboolean(key, fallback=False)


def waiver_sections(source: str) -> list[tuple[str, str]]:
    """Every ``[mypy-<pattern>]`` section that sets one of :data:`WAIVER_KEYS`, as
    (section, pattern) pairs. ``[mypy]`` itself is skipped: it carries no pattern,
    and :func:`global_waivers` reports its keys by name.
    """
    parser = configparser.ConfigParser()
    parser.read_string(source)
    rows: list[tuple[str, str]] = []
    for section in parser.sections():
        if not section.startswith("mypy-"):
            continue
        if any(_waives(parser[section], waiver) for waiver in WAIVER_KEYS):
            rows.append((section, section.removeprefix("mypy-")))
    return rows


def global_waivers(source: str) -> tuple[str, ...]:
    """The waiver keys set on ``[mypy]`` itself: each one lifts the check for every
    module in mypy's ``files`` and ``mypy_path`` scope at once."""
    parser = configparser.ConfigParser()
    parser.read_string(source)
    if not parser.has_section("mypy"):
        return ()
    return tuple(waiver for waiver in WAIVER_KEYS if _waives(parser["mypy"], waiver))


def pattern_module(pattern: str) -> str:
    """The top-level module a per-module pattern names (``safe_url.*`` -> ``safe_url``)."""
    return pattern.split(".")[0].split("/")[0]


def _top_module(path: pathlib.Path) -> str:
    """The top-level module mypy gives a file: its highest ``__init__`` ancestor.

    A file in a non-package directory is its own top-level module (``conftest.py`` ->
    ``conftest``), never the directory's name: a checkout directory is not a module.
    """
    package = path.parent
    if not (package / "__init__.py").is_file():
        return path.stem
    while (package.parent / "__init__.py").is_file():
        package = package.parent
    return package.name


def checked_module_tops(terms: Iterable[str], root: pathlib.Path) -> frozenset[str]:
    """Every top-level module name mypy checks or can reach: the tracked ``*.py`` under
    each ``files`` and ``mypy_path`` term, named by its highest ``__init__`` ancestor.
    A term that names no tracked file is refused: a vacuous term narrows the guard."""
    tracked = discovered_files(root, "**/*.py")
    tops: set[str] = set()
    for term in terms:
        if not term:
            raise ValueError(
                f"mypy scope term {term!r} is empty: an empty term contributes no checked "
                f"module and silently narrows the guard"
            )
        if any(char in term for char in "*?[") or term.startswith("/"):
            raise ValueError(
                f"mypy scope term {term!r} is not a repo-relative directory or file: a glob or "
                f"absolute term would contribute no checked module and silently narrow the guard"
            )
        base = root / term
        if base.is_file():
            tops.add(_top_module(base))
            continue
        prefix = f"{term.rstrip('/')}/"
        hits = [path for path in tracked if path.relative_to(root).as_posix().startswith(prefix)]
        if not hits:
            raise ValueError(
                f"mypy scope term {term!r} names no tracked python file, so it declares a scope "
                f"mypy cannot check and the census would read an empty set as agreement"
            )
        tops.update(_top_module(path) for path in hits)
    return frozenset(tops)
