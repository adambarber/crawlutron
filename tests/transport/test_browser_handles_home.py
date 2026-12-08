"""The handle contracts and launch helpers have one home: their own module.

The driver consumes them; it does not define them (#2064).
"""

from __future__ import annotations

import ast
import pathlib
import types

from crawlutron.transport import browser_driver, browser_handles
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

_ROOT = REPO_ROOT.resolve()

_MOVED = ("BrowserHandle", "BrowserContextManager", "launch_key", "browser_closed")


def _source(module: types.ModuleType) -> str:
    """The module's source text, read through the tracked-file door."""
    origin = getattr(module, "__file__", None)
    assert isinstance(origin, str), f"{module.__name__} has no source file"
    path = pathlib.Path(origin).resolve()
    contents = discovered_files(_ROOT, path.relative_to(_ROOT).as_posix(), include_content=True)
    assert path in contents, f"{module.__name__} ({path}) is not a tracked file"
    return contents[path]


def _own_definitions(tree: ast.Module) -> set[str]:
    """Every function and class the module's own body defines."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def test_the_moved_names_resolve_to_the_one_home():
    """The driver's names are the handle module's objects, not copies under the old import."""
    for name in _MOVED:
        assert getattr(browser_driver, name) is getattr(browser_handles, name), (
            f"browser_driver.{name} is not browser_handles.{name}: a second home survives the split"
        )


def test_the_driver_body_defines_none_of_the_moved_names():
    """Derived from both modules: the driver must not keep a second home."""
    moved = _own_definitions(ast.parse(_source(browser_handles)))
    assert set(_MOVED) <= moved, f"the handle module no longer defines {sorted(set(_MOVED) - moved)}"
    still_there = moved & _own_definitions(ast.parse(_source(browser_driver)))
    assert not still_there, (
        f"the driver still defines {sorted(still_there)}: a definition left beside the "
        "moved helpers is the second home the split exists to delete"
    )
