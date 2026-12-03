"""The browser-double protocol surface census: production members vs fake members.

Backs the harness-doubles browser extension (#844): both sides read from the
live AST, so a member dropped on either end is a finding, not a silent green.
"""

from __future__ import annotations

import ast
import pathlib

from tests._double_fidelity import class_members, standin_members
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import APP_ROOT, REPO_ROOT

_PROTOCOL_HOME = APP_ROOT / "transport" / "render_page.py"
_PAGE_DOUBLE_HOME = REPO_ROOT / "tests" / "_browser_page_doubles.py"


def _member_names(node: ast.ClassDef) -> frozenset[str]:
    """The members one class body declares: annotations, defs, and the ``self.X``
    attributes ``__init__`` establishes -- a fake's ``self.url = ...`` is the
    same declaration a Protocol's ``url: str`` annotation is."""
    return class_members(node)


def _protocol_members() -> dict[str, frozenset[str]]:
    """Every Protocol class in render_page.py, mapped to its member set."""
    out: dict[str, frozenset[str]] = {}
    for node in ast.parse(read_file_text(_PROTOCOL_HOME)).body:
        if isinstance(node, ast.ClassDef) and any(
            (isinstance(b, ast.Name) and b.id == "Protocol") for b in node.bases
        ):
            out[node.name] = _member_names(node)
    return out


def _page_double_classes(home: pathlib.Path = _PAGE_DOUBLE_HOME) -> dict[str, ast.ClassDef]:
    """The page-double module's classes, by name; `home` is injectable so the
    mutation probe can drive a mutated tree without touching the workspace."""
    tree = ast.parse(read_file_text(home))
    return {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}


def _standin_members(fake: str, home: pathlib.Path = _PAGE_DOUBLE_HOME) -> frozenset[str]:
    """The members `fake` carries, including everything it inherits from its base."""
    return standin_members(read_file_text(home), fake)
