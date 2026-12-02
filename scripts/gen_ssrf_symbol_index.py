"""Render and validate docs/architecture-ssrf.md's symbol index from its citations.

Every ``symbol`` the document attributes to a ``file.py`` must exist in that file;
the rendered table is the doc's provenance, and the gate reds when it drifts.
"""

from __future__ import annotations

import ast
import pathlib
import re
from functools import cache

from scripts.doc_blocks import fenced_body
from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT

DOC = REPO_ROOT / "docs" / "architecture-ssrf.md"
HEADER = "## Symbol index"
FENCE = "```"

#: ``symbol`` (``file.py:line``) -- the doc's attribution form.
_CITATION = re.compile(r"`([A-Za-z_][A-Za-z0-9_.]*)`\s*\(`?([A-Za-z0-9_./-]+\.py)(?::\d+(?:-\d+)?)?`?\)")
#: ``file.py:line`` ``symbol`` -- the same attribution written path-first.
_REVERSED = re.compile(r"`([A-Za-z0-9_./-]+\.py)(?::\d+(?:-\d+)?)?`\s*\(?`([A-Za-z_][A-Za-z0-9_.]*)`")


@cache
def _python_files() -> dict[str, pathlib.Path]:
    """Every tracked python file by basename (a basename must be unambiguous)."""
    by_name: dict[str, list[pathlib.Path]] = {}
    for root in ("packages", "apps", "scripts", "tests"):
        for path in discovered_files(REPO_ROOT / root, "*.py"):
            by_name.setdefault(path.name, []).append(path)
    return {name: paths[0] for name, paths in by_name.items() if len(paths) == 1}


def _defined(path: pathlib.Path) -> set[str]:
    """Every name defined anywhere in the file: module, class or function body."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(read_file_text(path))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            names.add(node.attr)
    return names


def citations(document: str) -> list[tuple[str, str]]:
    """``(symbol, repo-relative file)`` for each attribution the document makes."""
    files = _python_files()
    found: list[tuple[str, str]] = []
    for match, symbol_at, file_at in (
        (_CITATION, 1, 2),
        (_REVERSED, 2, 1),
    ):
        for hit in match.finditer(document):
            relative = _attribute(files, hit.group(file_at))
            if relative is not None:
                found.append((hit.group(symbol_at), relative))
    return found


def _attribute(files: dict[str, pathlib.Path], location: str) -> str | None:
    """Resolve one cited path to the repo-relative module that defines it."""
    path = files.get(pathlib.PurePosixPath(location).name)
    return None if path is None else path.relative_to(REPO_ROOT).as_posix()


def defects(document: str) -> list[str]:
    """Citations whose symbol no longer exists in the file they are attributed to."""
    offenders: list[str] = []
    for symbol, relative in citations(document):
        defined = _defined(REPO_ROOT / relative)
        if symbol not in defined:
            offenders.append(f"{relative} has no {symbol!r} (cited by {DOC.name})")
    return offenders


def render_index(document: str) -> str:
    """The rendered symbol-index table body for the citations the doc makes."""
    rows = ["| symbol | file |", "| --- | --- |"]
    rows.extend(f"| `{symbol}` | `{relative}` |" for symbol, relative in sorted(set(citations(document))))
    return "\n".join(rows)


def index_block(document: str) -> str:
    """The index block already present in the document (its fenced body)."""
    return fenced_body(document, HEADER, FENCE)


if __name__ == "__main__":
    text = read_file_text(DOC)
    for offender in defects(text):
        print(offender)
