"""Subprocess call sites are a down-only ratchet: new process bombs cannot land."""

from __future__ import annotations

import ast

from tests._walk_primitives import canonical_tree, python_bearing_roots, python_files_under
from utils.paths import REPO_ROOT

_CALL_NAMES = frozenset({"run", "Popen", "call", "check_output", "check_call"})
_ROOTS = python_bearing_roots()


def _modules_with_trees():
    """Yield (path, canonical_tree) for every derived python-bearing module."""
    for root in _ROOTS:
        for path in python_files_under(root):
            try:
                yield path, canonical_tree(path)
            except OSError:
                continue


def _sites(tree: ast.Module) -> list[ast.Call]:
    """Return subprocess call nodes in one module AST."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
        and node.func.attr in _CALL_NAMES
    ]


def _sites_from_source(source: str) -> list[ast.Call]:
    """Return subprocess call nodes from source text (for bite tests)."""
    tree = ast.parse(source)
    return _sites(tree)


#: The one file admitted to start a process beyond the pinned census: `crawlutron up`
#: detaches the real service natively, so that site is named rather than counted.
_NAMED_ADMITTED = {"packages/core/src/crawlutron/deployment.py": 1}


def _unadmitted(relative: str, tree: ast.Module) -> list[ast.Call]:
    """A file's subprocess sites minus the named admission that covers it."""
    return _sites(tree)[_NAMED_ADMITTED.get(relative, 0) :]


def test_call_site_counts_never_grow() -> None:
    """A new subprocess call site must be paid for by deleting an old one."""
    total = 0
    for path, tree in _modules_with_trees():
        total += len(_unadmitted(path.relative_to(REPO_ROOT).as_posix(), tree))
    assert total <= 41


def test_the_admission_covers_one_named_file_only() -> None:
    """The admission is path-exact and one site deep; a sibling copy still counts."""
    one = ast.parse("import subprocess\ndef f(): subprocess.Popen(['x'])\n")
    two = ast.parse("import subprocess\ndef f(): subprocess.run(['x'])\ndef g(): subprocess.Popen(['y'])\n")
    admitted = "packages/core/src/crawlutron/deployment.py"
    assert len(_unadmitted(admitted, one)) == 0
    assert len(_unadmitted(admitted, two)) == 1
    assert len(_unadmitted("apps/cli/src/crawlutron_cli/deployment.py", one)) == 1
    assert len(_unadmitted("packages/core/src/crawlutron/deployment_extra.py", one)) == 1


def test_call_sites_inside_loops_never_grow() -> None:
    """A per-iteration process spawn is the bomb shape; its count is pinned."""
    total = 0
    for _, tree in _modules_with_trees():
        calls = {node.lineno for node in _sites(tree)}
        in_loops: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                for child in ast.walk(node):
                    if isinstance(child, ast.Call):
                        in_loops.add(child.lineno)
        total += len(calls & in_loops)
    assert total <= 3


def test_ratchet_bites_an_injected_call_site() -> None:
    """An injected subprocess call is detected by the same AST predicate."""
    assert _sites_from_source("def f(): pass\n") == []
    assert len(_sites_from_source("import subprocess\ndef f(): subprocess.run(['x'])\n")) == 1
